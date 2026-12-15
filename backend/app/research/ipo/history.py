"""Building the IPO history for training, on the server: past mainboard issues from NSE's past-issues list, their closing category bids (the NSE issue page, else the
Basis of Allotment notice), their offer document read by code, and the listing outcome from Dhan. Every download is kept, so a stopped run carries on where it left off."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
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


OFFER_DOC_COLUMNS = (("drhpAttach", "drhpDate", "drhp"), ("rhpAttach", "rhpDate", "rhp"), ("fpAttach", "fpDate", "prospectus"))   # NSE's offer-document list


def offer_doc_entries(row: dict[str, Any]) -> list[tuple[str, str, date | None]]:
    """(kind, address, filed on) for each offer document a row of NSE's offer-document list names in its own column: the draft, the red herring and the final
    prospectus, as PDF or zip. The advertisement column is not an offer document and is left out. A row in an older shape (no such columns) falls back to its
    labels."""
    out: list[tuple[str, str, date | None]] = []
    if any(k in row for k, _, _ in OFFER_DOC_COLUMNS):
        for attach, dated, kind in OFFER_DOC_COLUMNS:
            url = S.document_url(row.get(attach))
            if url:
                out.append((kind, url, P.parse_date(row.get(dated))))
        return out
    label = " ".join(str(v) for v in row.values() if isinstance(v, str))
    if S.document_kind(label) == "drhp":
        out.extend(("drhp", u, P.parse_date(row.get("date") or row.get("filingDate"))) for u in S.pdf_links(row))
    return out


def refresh_drafts(db: Session, c: PoliteNse, *, now: datetime | None = None) -> dict[str, int]:
    """Companies on NSE's offer-document list. One with a draft and no final prospectus, and no issue stored yet, becomes a 'drhp_filed' issue with its draft attached
    (zipped drafts too). A company whose final prospectus is out has already held its issue: no draft issue is made for it, its documents are attached only to the
    issue already stored (matched by ISIN, then by name), and a pending draft entry that is really its final prospectus or advertisement is removed."""
    now = now or datetime.now(timezone.utc)
    out = {"drafts": 0, "new": 0, "offered_already": 0, "relabelled": 0}
    data = S.offer_documents(c)
    for row in SV._rows(data):
        entries = offer_doc_entries(row)
        name = row.get("company") if isinstance(row.get("company"), str) else None
        name = name or next((v for k, v in row.items() if isinstance(v, str) and ("company" in k.lower() or k.lower() in {"name", "issuer"})), None)
        if not name or not entries:
            continue
        isin = row.get("isin") if isinstance(row.get("isin"), str) and len(row["isin"]) == 12 else None
        issue = db.scalar(select(IpoIssue).where(IpoIssue.isin == isin).limit(1)) if isin else None
        issue = issue or store.find_issue(db, symbol=None, company_name=name)
        offered = any(kind == "prospectus" for kind, _, _ in entries)
        if offered:
            out["offered_already"] += 1
        if issue is None:
            if offered or not any(kind == "drhp" for kind, _, _ in entries):
                continue                            # the issue has happened (or there is no draft): NSE's past and current lists bring it in with its dates
            issue = store.upsert_issue(db, {"company_name": name.strip()[:255], "issue_key": P.slug(name), "status": "drhp_filed", "board": "mainboard"},
                                       source="nse_offer_docs", raw=row, now=now)
            out["new"] += 1
        if isin and issue.isin is None:
            issue.isin = isin
        other = {S.document_url(row.get(k)) for k in ("fpAttach", "advAttach")} - {None}
        for wrong in db.scalars(select(IpoDocument).where(IpoDocument.issue_id == issue.id, IpoDocument.kind == "drhp", IpoDocument.status == "pending",
                                                          IpoDocument.url.in_(other))):
            db.delete(wrong)
            out["relabelled"] += 1
        db.flush()
        for kind, url, filed in entries:
            if kind == "drhp":
                out["drafts"] += 1
            if not db.scalar(select(IpoDocument.id).where(IpoDocument.issue_id == issue.id, IpoDocument.kind == kind, IpoDocument.url == url)):
                db.add(IpoDocument(issue_id=issue.id, kind=kind, url=url, status="pending", filed_on=filed))
        db.flush()
    db.commit()
    return out


def pending_drafts_query(*, newest_first: bool = True) -> Any:
    """Unread drafts of companies still at the draft stage (no final prospectus attached), the most recently filed first."""
    offered = select(IpoDocument.issue_id).where(IpoDocument.kind == "prospectus")
    q = (select(IpoDocument).join(IpoIssue, IpoIssue.id == IpoDocument.issue_id)
         .where(IpoDocument.kind == "drhp", IpoDocument.status == "pending", IpoIssue.status == "drhp_filed", IpoIssue.board == "mainboard",
                IpoIssue.id.not_in(offered)))
    return q.order_by(IpoDocument.filed_on.desc().nulls_last() if newest_first else IpoDocument.filed_on.asc().nulls_last(), IpoDocument.id)


def read_drafts(db: Session, c: PoliteNse, *, limit: int, now: datetime | None = None, use_ai: bool = True, log: Callable[[str], None] | None = None) -> dict[str, int]:
    """Reads up to ``limit`` unread drafts, newest filing first: the code reader (financials, offer, flags) and, when AI is on, the key-point questions."""
    out = {"read": 0, "failed": 0}
    for doc in list(db.scalars(pending_drafts_query().limit(limit))):
        issue = db.get(IpoIssue, doc.issue_id)
        status = SV.read_document(db, c, doc, now=now, use_ai=use_ai)
        out["read" if status == "read" else "failed"] += 1
        if log:
            log(f"  {issue.company_name if issue else doc.issue_id}: draft {status}{'' if status == 'read' else f' ({doc.error})'}")
    return out


def build(db: Session, c: PoliteNse, user_id: UUID | None, *, start_year: int, end_year: int | None = None, read_documents: bool = True, outcomes_too: bool = True,
          log: Callable[[str], None] = print, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    end_year = end_year or now.year
    stats = {"issues": 0, "sme_skipped": 0, "bids_found": 0, "bids_missing": 0, "documents_read": 0, "outcomes": 0, "stopped": None}
    try:
        for year in range(end_year, start_year - 1, -1):          # newest year first, so recent listings arrive first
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


RECENT_LISTING_DAYS = 60          # NSE's past-issues list read each evening over this many days back


def refresh_recent_listings(db: Session, c: PoliteNse, *, now: datetime | None = None, days: int = RECENT_LISTING_DAYS) -> dict[str, int]:
    """Issues that listed lately, from NSE's past-issues list: their listing date and final issue price, so the evening pass marks them listed and stores their
    listing prices. Without this an issue that listed after the history build never got a listing date and was shown nowhere once its bidding week had passed.
    Every board is read (SME listings leave the SME tab once listed); a mainboard issue with no closing bids stored gets them from its issue page."""
    now = now or datetime.now(timezone.utc)
    today = SV.now_ist(now).date()
    out = {"rows": 0, "listed": 0, "bids_added": 0}
    for row in equity_rows(S.past(c, today - timedelta(days=days), today)):
        try:
            fields = P.issue_fields(row, "listed")
        except P.FormatUnrecognised:
            continue
        fields["status"] = store.status_for(fields, "past", today)
        issue = store.upsert_issue(db, fields, source="nse_past", raw=row, now=now)
        db.commit()
        out["rows"] += 1
        if issue.status == "listed":
            out["listed"] += 1
        if issue.board == "mainboard" and store.latest_snapshot(db, issue.id, final_only=True) is None:
            stats = {"documents_read": 0, "bids_found": 0, "bids_missing": 0}
            try:
                _one(db, c, issue, stats, read_documents=False, log=lambda _m: None, now=now)
            except NseBlocked:
                raise
            except Exception as exc:  # noqa: BLE001 - one issue's page never stops the others
                db.rollback()
                logger.info("ipo_recent_listing_bids_failed symbol=%s error_class=%s", issue.symbol, type(exc).__name__)
                continue
            out["bids_added"] += stats["bids_found"]
    return out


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
