"""Building the IPO history for training, on the server: past mainboard issues from NSE's past-issues list, their closing category bids (the NSE issue page, else the
Basis of Allotment notice), their offer document read by code, and the listing outcome from Dhan. Every download is kept, so a stopped run carries on where it left off."""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ipo import IpoDocument, IpoIssue
from app.research.ipo import parse as P, service as SV, sources as S, store
from app.services.nse_data import NseBlocked, NseDocumentUnavailable, PoliteNse

logger = logging.getLogger(__name__)
_SKIP_TYPES = ("debt", "invit", "reit", "ncd", "bond")


def equity_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        t = str(r.get("securityType") or r.get("security_type") or "").lower()
        if any(s in t for s in _SKIP_TYPES):
            continue
        out.append(r)
    return out


def refresh_drafts(db: Session, c: PoliteNse, *, now: datetime | None = None) -> dict[str, int]:
    """Companies with a draft offer document on NSE's offer-document list that have no issue yet become 'drhp_filed' issues, with the draft attached."""
    now = now or datetime.now(timezone.utc)
    out = {"drafts": 0, "new": 0}
    data = S.offer_documents(c)
    for row in SV._rows(data):
        label = " ".join(str(v) for v in row.values() if isinstance(v, str))
        if S.document_kind(label) != "drhp":
            continue
        name = next((v for k, v in row.items() if isinstance(v, str) and ("company" in k.lower() or k.lower() in {"name", "issuer"})), None)
        links = S.pdf_links(row)
        if not name or not links:
            continue
        out["drafts"] += 1
        issue = store.find_issue(db, symbol=None, company_name=name)
        if issue is None:
            issue = store.upsert_issue(db, {"company_name": name.strip()[:255], "issue_key": P.slug(name), "status": "drhp_filed", "board": "mainboard"},
                                       source="nse_offer_docs", raw=row, now=now)
            out["new"] += 1
        for url in links:
            if not db.scalar(select(IpoDocument.id).where(IpoDocument.issue_id == issue.id, IpoDocument.kind == "drhp", IpoDocument.url == url)):
                db.add(IpoDocument(issue_id=issue.id, kind="drhp", url=url, status="pending", filed_on=P.parse_date(row.get("date") or row.get("filingDate"))))
    db.commit()
    return out


def build(db: Session, c: PoliteNse, user_id: UUID | None, *, start_year: int, end_year: int | None = None, read_documents: bool = True, outcomes_too: bool = True,
          log: Callable[[str], None] = print, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    end_year = end_year or now.year
    stats = {"issues": 0, "sme_skipped": 0, "bids_found": 0, "bids_missing": 0, "documents_read": 0, "outcomes": 0, "stopped": None}
    try:
        for year in range(start_year, end_year + 1):
            rows = equity_rows(S.past(c, date(year, 1, 1), min(date(year, 12, 31), now.date())))
            log(f"{year}: {len(rows)} issues in NSE's past-issues list")
            for row in rows:
                try:
                    fields = P.issue_fields(row, "listed")
                except P.FormatUnrecognised:
                    continue
                if fields["board"] != "mainboard":
                    stats["sme_skipped"] += 1
                    continue
                fields["status"] = store.status_for(fields, "past", now.date())
                issue = store.upsert_issue(db, fields, source="nse_past", raw=row, now=now)
                db.commit()
                stats["issues"] += 1
                _one(db, c, issue, stats, read_documents=read_documents, log=log, now=now)
                if outcomes_too and user_id is not None and issue.symbol:
                    from app.research.ipo import outcomes
                    try:
                        if outcomes.record(db, user_id, issue, now=now, nse=c) is not None:
                            stats["outcomes"] += 1
                        db.commit()
                    except Exception as exc:  # noqa: BLE001 - a missing Dhan history for one stock never stops the build
                        db.rollback()
                        log(f"  {issue.symbol}: no listing outcome ({type(exc).__name__})")
    except NseBlocked as exc:
        stats["stopped"] = str(exc)
        log(f"stopped: {exc}. Run again later; everything fetched so far is kept.")
    return stats


def _one(db: Session, c: PoliteNse, issue: IpoIssue, stats: dict[str, Any], *, read_documents: bool, log: Callable[[str], None], now: datetime) -> None:
    have_final = store.latest_snapshot(db, issue.id, final_only=True) is not None
    detail_data = None
    if issue.symbol:
        try:
            detail_data = S.detail(c, issue.symbol, issue.series, ttl_hours=24 * 365)
        except NseDocumentUnavailable:
            detail_data = None
    if not have_final and detail_data is not None:
        cats = SV._categories_from(detail_data)
        if cats and "total" in cats:
            store.record_snapshot(db, issue, cats, source="nse_detail", taken_at=datetime.combine(issue.close_date or now.date(), datetime.max.time(), tzinfo=store.IST),
                                  is_final=True, raw=detail_data, now=now)
            have_final = True
    SV.find_documents(db, c, issue, detail_data=detail_data)
    db.commit()
    docs = list(db.scalars(select(IpoDocument).where(IpoDocument.issue_id == issue.id, IpoDocument.status == "pending")))
    for doc in sorted(docs, key=lambda d: {"allotment_notice": 0, "rhp": 1, "prospectus": 2, "drhp": 3}.get(d.kind, 9)):
        if doc.kind == "allotment_notice" and have_final:
            continue
        if doc.kind != "allotment_notice" and not read_documents:
            continue
        status = SV.read_document(db, c, doc, now=now, use_ai=False)
        if status == "read":
            stats["documents_read"] += 1
            if doc.kind == "allotment_notice":
                have_final = True
        if doc.kind in {"rhp", "prospectus"} and status == "read":
            break                                   # one offer document per past issue is enough for training
    stats["bids_found" if have_final else "bids_missing"] += 1
    log(f"  {issue.symbol or issue.company_name}: bids {'found' if have_final else 'missing'}")
