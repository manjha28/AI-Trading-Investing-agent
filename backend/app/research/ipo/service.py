"""The IPO analyser's work cycles (calendar, bid snapshots, documents, outcomes) and what the IPOs page shows.

Each cycle is safe to run again: it only adds what is new. Every cycle respects IPO_NSE_ENABLED (sources.client raises IpoSourceOff when it is off)."""
from __future__ import annotations

import hashlib
import logging
import math
import os
import socket
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pandas as pd
from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.orm import Session, defer

from app.config import settings
from app.models.ipo import IpoDocument, IpoDocumentAnalysis, IpoIssue, IpoOutcome, IpoSubscriptionSnapshot, IpoVerdictRecord
from app.research.ipo import DISCLAIMER, ai as AI, allotment, bidphase as BP, documents as D, extract as EX, quality as QL, model as M, notes as N, outcomes, parse as P, pdftext, reader, sectors as SECT, sources as S, store, verdict as V
from app.research.ipo.config import DEFAULT, IpoConfig
from app.services.nse_data import NseBlocked, NseDocumentUnavailable, PoliteNse

logger = logging.getLogger(__name__)
IST = store.IST
BOARDS_READ = ("mainboard", "sme")    # NSE's own SME platform (Emerge) is read like the mainboard: dates, bids and the offer document
SME_HELD = ("SME issue: the bids and the offer document's points are shown, but there is no Apply or Skip, because the verdict's thresholds and the model are "
            "built on mainboard listings, and SME bids and listings behave differently (small issues, one lot is a large sum, a market maker on the book).")
DOC_PREFERENCE = ("rhp", "prospectus", "drhp")


def now_ist(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(IST)


# --- cycles ------------------------------------------------------------------------------------------------------------

def refresh_calendar(db: Session, c: PoliteNse, *, now: datetime | None = None) -> dict[str, int]:
    """Current and upcoming issues from NSE. SME issues are stored (so they are recognised) but never analysed."""
    today = now_ist(now).date()
    counts = {"current": 0, "upcoming": 0, "unrecognised": 0}
    for listed_as, rows in (("current", S.current(c)), ("upcoming", S.upcoming(c))):
        for row in rows:
            if not isinstance(row, dict):
                counts["unrecognised"] += 1
                continue
            try:
                fields = P.issue_fields(row, "open")
            except P.FormatUnrecognised:
                counts["unrecognised"] += 1
                continue
            fields["status"] = store.status_for(fields, listed_as, today)
            store.upsert_issue(db, fields, source=f"nse_{listed_as}", raw=row, now=now)
            counts[listed_as] += 1
    db.commit()
    if settings.ipo_bse_enabled:
        counts.update(refresh_calendar_bse(db, now=now))
    return counts


def refresh_calendar_bse(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """BSE's combined public-issues list: its SME rows are the new information here (an SME issue BSE alone lists is stored, matched by company name so
    one already stored from NSE is never duplicated); its MainBoard rows name nothing new (NSE already covers the mainboard) and are not stored."""
    now = now or datetime.now(timezone.utc)
    counts = {"bse_sme": 0, "bse_matched": 0, "bse_unrecognised": 0}
    try:
        c = S.bse_client()
    except S.IpoSourceOff:
        return counts
    try:
        rows = S.bse_issue_rows(c, now=now)
    except S.BseBlocked as exc:
        logger.warning("ipo_bse_calendar_stopped %s", exc)
        return counts
    today = now_ist(now).date()
    for row in rows:
        try:
            fields = P.bse_issue_fields(row)
        except P.FormatUnrecognised:
            counts["bse_unrecognised"] += 1
            continue
        if fields["board"] != "sme":
            continue
        fields["status"] = store.status_for(fields, "current", today)
        issue, created = store.upsert_bse_issue(db, fields, raw=row, now=now)
        counts["bse_sme" if created else "bse_matched"] += 1
    db.commit()
    return counts


def snapshot_open_bse(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """One reading of BSE's price-wise demand curve for every open SME issue BSE itself is the source of. BSE's public pages never give a category-wise
    (QIB/NII/retail/market-maker) split anywhere, so the snapshot's categories are left empty rather than guessed; the real, price-wise curve is kept in
    the snapshot's raw answer instead. Also fills the issue's lot size and records its offer-document link, the first time either is seen."""
    now = now or datetime.now(timezone.utc)
    local = now_ist(now)
    out: dict[str, Any] = {"read": 0, "failed": 0}
    try:
        c = S.bse_client()
    except S.IpoSourceOff:
        return out
    q = select(IpoIssue).where(IpoIssue.exchange == "bse", IpoIssue.status == "open", IpoIssue.close_date >= local.date() - timedelta(days=4))
    for issue in db.scalars(q):
        nav = ((issue.raw or {}).get("bse") or {}).get("navigate_url")
        if not isinstance(nav, str):
            out["failed"] += 1
            continue
        try:
            detail, demand = S.bse_issue_detail(c, nav, now=now)
        except S.BseBlocked as exc:
            logger.warning("ipo_bse_snapshot_stopped %s", exc)
            break
        got_something = False
        if demand is not None:
            try:
                curve = P.bse_demand_curve(demand)
            except P.FormatUnrecognised:
                curve = None
            if curve is not None:
                raw = {"demand_curve": [{"price": str(r["price"]), "quantity": r["quantity"]} for r in curve]}
                if store.record_snapshot(db, issue, {}, source="bse", taken_at=now, is_final=False, raw=raw, now=now):
                    out["read"] += 1
                got_something = True
        if detail is not None:
            try:
                f = P.bse_detail_fields(detail)
            except P.FormatUnrecognised:
                f = {}
            if f.get("lot_size") and issue.lot_size is None:
                issue.lot_size = f["lot_size"]
                issue.sources = {**(issue.sources or {}), "lot_size": {"source": "bse_detail", "at": now.isoformat(timespec="seconds")}}
            doc_url = f.get("document_url")
            if doc_url and not db.scalar(select(IpoDocument.id).where(IpoDocument.issue_id == issue.id, IpoDocument.url == doc_url)):
                kind = S.document_kind(doc_url) or "rhp"   # BSE's own label on the link rarely says which document it is; 'rhp' is the usual final document
                db.add(IpoDocument(issue_id=issue.id, kind=kind, url=doc_url, status="pending"))
            got_something = True
        if not got_something:
            out["failed"] += 1
    db.commit()
    return out


def _categories_from(data: Any) -> dict[str, dict[str, Any]] | None:
    table, _ = P.detail_categories(data)
    if not table:
        return None
    try:
        return P.categories_from_rows(table)
    except P.FormatUnrecognised:
        return None


def snapshot_open(db: Session, c: PoliteNse, *, now: datetime | None = None) -> dict[str, Any]:
    """One reading of the category bids of every open mainboard or NSE SME issue (and the closing reading of one that closed today or yesterday)."""
    now = now or datetime.now(timezone.utc)
    local = now_ist(now)
    out: dict[str, Any] = {"read": 0, "unrecognised": [], "final": 0}
    q = select(IpoIssue).where(IpoIssue.board.in_(BOARDS_READ), IpoIssue.symbol.is_not(None), IpoIssue.status.in_(("open", "closed")),
                               IpoIssue.close_date >= local.date() - timedelta(days=4))
    for issue in db.scalars(q):
        after_close = issue.close_date is not None and (local.date() > issue.close_date or (local.date() == issue.close_date and local.time() >= time(17, 30)))
        if after_close and store.latest_snapshot(db, issue.id, final_only=True) is not None:
            continue
        if issue.open_date and local.date() < issue.open_date:
            continue
        try:
            data = S.active_category(c, issue.symbol or "", now=now)
        except NseDocumentUnavailable:
            continue
        cats = _categories_from(data)
        if cats is None:
            out["unrecognised"].append(issue.symbol)
            continue
        stamp = P.update_time(data) if isinstance(data, dict) else None
        taken = stamp.replace(tzinfo=IST) if stamp else now
        snap = store.record_snapshot(db, issue, cats, source="nse_live", taken_at=taken, is_final=after_close, raw=data, now=now)
        if snap is not None:
            out["read"] += 1
            out["final"] += int(after_close)
    db.commit()
    if settings.ipo_bse_enabled:
        out["bse"] = snapshot_open_bse(db, now=now)
    return out


def find_documents(db: Session, c: PoliteNse, issue: IpoIssue, *, detail_data: Any = None, offer_docs: Any = None) -> int:
    """Records the offer documents and allotment notices that the issue's NSE detail page (and NSE's offer-document list) link to. Returns how many are new."""
    found: list[tuple[str, str]] = []
    if detail_data is None and issue.symbol:
        try:
            detail_data = S.detail(c, issue.symbol, issue.series)
        except NseDocumentUnavailable:
            detail_data = None
    if detail_data is not None:
        found.extend(P.detail_fields(detail_data)["documents"])         # the issue page names its offer documents (NSE serves them as zip files)
    for url in S.pdf_links(detail_data) if detail_data is not None else []:
        kind = S.document_kind(url) or _kind_near(detail_data, url)
        if kind:
            found.append((kind, url))
    if offer_docs is not None:
        name = P.slug(issue.company_name)
        for row in _rows(offer_docs):
            label = " ".join(str(v) for v in row.values() if isinstance(v, str))
            if name and name in P.slug(label):
                for url in S.pdf_links(row):
                    kind = S.document_kind(label) or S.document_kind(url)
                    if kind:
                        found.append((kind, url))
    new = 0
    for kind, url in dict.fromkeys(found):
        if db.scalar(select(IpoDocument.id).where(IpoDocument.issue_id == issue.id, IpoDocument.kind == kind, IpoDocument.url == url)):
            continue
        db.add(IpoDocument(issue_id=issue.id, kind=kind, url=url, status="pending"))
        new += 1
    db.flush()
    return new


def _rows(obj: Any) -> list[dict[str, Any]]:
    if isinstance(obj, list):
        return [r for r in obj if isinstance(r, dict)]
    if isinstance(obj, dict):
        for v in obj.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return [r for r in v if isinstance(r, dict)]
    return []


def _kind_near(data: Any, url: str) -> str | None:
    """The document kind named by the label next to a link (the dict that holds the link)."""
    hit: str | None = None

    def walk(node: Any) -> None:
        nonlocal hit
        if hit:
            return
        if isinstance(node, dict):
            if any(isinstance(v, str) and url.split("/")[-1] in v for v in node.values()):
                hit = S.document_kind(" ".join(str(v) for v in node.values() if isinstance(v, str)))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    return hit


CRORE = Decimal(10_000_000)


def apply_detail(issue: IpoIssue, data: Any, *, now: datetime) -> list[str]:
    """Fills what the NSE issue page states and the issue does not have yet: bid lot, price band, fresh issue, the sale by existing holders, the anchor portion and the
    issue size. Rupee amounts that the page gives in shares are worked out here at the upper price (shares x upper price), and the source says so. Returns the fields set."""
    f = P.detail_fields(data)
    stamp = now.isoformat(timespec="seconds")
    sources = dict(issue.sources or {})
    done: list[str] = []

    def put(field: str, value: Any, source: str) -> None:
        if value is None or getattr(issue, field) is not None:
            return
        setattr(issue, field, value)
        sources[field] = {"source": source, "at": stamp}
        done.append(field)

    put("lot_size", f["lot_size"], "nse_detail (bid lot)")
    put("price_low", f["price_low"], "nse_detail (price range)")
    put("price_high", f["price_high"], "nse_detail (price range)")
    put("fresh_cr", f["fresh_cr"], "nse_detail (issue size text)")
    put("ofs_cr", f["ofs_cr"], "nse_detail (issue size text)")
    put("shares_offered", f["offered_shares"], "nse_detail (category table total, without the anchor part)")
    has_ofs = "offer for sale" in str(data).lower()
    hi = issue.price_high
    if f["fresh_cr"] is not None and (f["ofs_cr"] is not None or not has_ofs):
        # the page states the whole issue in rupees: that is the size
        put("issue_size_cr", (f["fresh_cr"] + (f["ofs_cr"] or Decimal(0))).quantize(Decimal("0.01")), "nse_detail (fresh issue + sale by holders, as stated)")
    if hi is not None and hi > 0:
        if f["ofs_shares"]:
            put("ofs_cr", (Decimal(f["ofs_shares"]) * hi / CRORE).quantize(Decimal("0.01")), "nse_detail (shares on sale x upper price)")
        if f["anchor_shares"]:
            put("anchor_cr", (Decimal(f["anchor_shares"]) * hi / CRORE).quantize(Decimal("0.01")), "nse_detail (anchor portion shares x upper price)")
        if f["anchor_shares"] and issue.shares_offered:
            put("issue_size_cr", (Decimal(issue.shares_offered + f["anchor_shares"]) * hi / CRORE).quantize(Decimal("0.01")),
                "nse_detail ((shares offered + anchor portion) x upper price)")
        elif f["fresh_cr"] is not None and f["ofs_shares"]:
            put("issue_size_cr", (f["fresh_cr"] + Decimal(f["ofs_shares"]) * hi / CRORE).quantize(Decimal("0.01")),
                "nse_detail (fresh issue + shares on sale x upper price)")
    if done:
        issue.sources = sources
    return done


def refresh_open_details(db: Session, c: PoliteNse, *, now: datetime | None = None) -> dict[str, Any]:
    """For every open, upcoming or just-closed mainboard or NSE SME issue: its NSE issue page, which holds the bid lot, the issue size text, the offer documents and the latest
    consolidated category bids with NSE's own update time. Works on any day: on a weekend it stores Friday's closing reading, stamped with NSE's time, once."""
    now = now or datetime.now(timezone.utc)
    local = now_ist(now)
    out: dict[str, Any] = {"issues": 0, "filled": 0, "bids": 0, "documents": 0}
    q = select(IpoIssue).where(IpoIssue.board.in_(BOARDS_READ), IpoIssue.symbol.is_not(None),
                               or_(IpoIssue.status.in_(("open", "upcoming")), and_(IpoIssue.status == "closed", IpoIssue.close_date >= local.date() - timedelta(days=4))))
    for issue in list(db.scalars(q)):
        try:
            data = S.detail(c, issue.symbol or "", issue.series, ttl_hours=0.9 if issue.status == "open" else 6.0)
        except NseDocumentUnavailable:
            continue
        if not isinstance(data, dict):
            continue
        out["issues"] += 1
        out["filled"] += len(apply_detail(issue, data, now=now))
        if issue.status in {"open", "closed"} and not (issue.open_date and local.date() < issue.open_date):
            table, stamp = P.detail_categories(data)
            cats = _categories_from(data) if table else None
            if cats and stamp is not None:
                taken = stamp.replace(tzinfo=IST)
                after_close = issue.close_date is not None and taken.date() >= issue.close_date and taken.time() >= time(17, 0)
                if store.record_snapshot(db, issue, cats, source="nse_live", taken_at=taken, is_final=after_close, raw=data.get("activeCat") or {}, now=now):
                    out["bids"] += 1
        out["documents"] += find_documents(db, c, issue, detail_data=data)
        db.commit()
    return out


READER_MARK = f"reader:{socket.gethostname()}:{os.getpid()}"   # kept on a document while this process reads it, so a restart only re-queues its own reads
READ_RETRY_AFTER = timedelta(hours=12)     # a live issue's document that could not be read is tried again after this
READ_STUCK_AFTER = timedelta(hours=1)      # a read still marked "reading" this long after it started never finished (the server stopped it or ran out of memory)
OPEN_RETRY_AFTER = timedelta(hours=2)      # an open issue's document that could not be read is tried again sooner: bidding lasts only three days


def reading_now(doc: IpoDocument, an: IpoDocumentAnalysis | None = None, *, now: datetime | None = None) -> bool:
    """True only while a read of the document is really going on: marked "reading", started less than READ_STUCK_AFTER ago, and started after the reading
    shown (a "reading" mark left behind by a read that was stopped, or that a second process finished, no longer shows the document as being read)."""
    if doc.status != "reading" or doc.fetched_at is None:
        return False
    now = now or datetime.now(timezone.utc)
    started = doc.fetched_at if doc.fetched_at.tzinfo else doc.fetched_at.replace(tzinfo=timezone.utc)
    if started < now - READ_STUCK_AFTER:
        return False
    if an is not None and an.reader_version == D.READER_VERSION and an.built_at is not None:
        built = an.built_at if an.built_at.tzinfo else an.built_at.replace(tzinfo=timezone.utc)
        return built < started
    return True


def shown_status(doc: IpoDocument, an: IpoDocumentAnalysis | None = None, *, now: datetime | None = None) -> str:
    """The document's status as the page shows it: a stale "reading" mark shows as "read" when a reading is kept, else as "failed"."""
    if doc.status != "reading" or reading_now(doc, an, now=now):
        return doc.status
    return "read" if an is not None else "failed"


def read_document(db: Session, c: PoliteNse, doc: IpoDocument, *, now: datetime | None = None, use_ai: bool = True, ai_call: Any = None,
                  force: bool = False) -> str:
    """Downloads and reads one document. Returns its new status. Marked "reading" first, so a read that never finishes shows as such; any failure is recorded on
    the document with its reason (one bad document never stops the queue). Only NSE blocking stops the run, and puts the document back in the queue.
    A document another process started reading less than READ_STUCK_AFTER ago is left to that read ("busy"), unless ``force`` (a read asked for by hand)."""
    now = now or datetime.now(timezone.utc)
    doc_id = doc.id
    if not force:
        claimed = db.execute(update(IpoDocument).where(IpoDocument.id == doc_id, or_(IpoDocument.status != "reading", IpoDocument.fetched_at.is_(None),
                                                                                     IpoDocument.fetched_at < now - READ_STUCK_AFTER))
                             .values(status="reading", error=READER_MARK, fetched_at=now).execution_options(synchronize_session=False))
        db.commit()
        if claimed.rowcount == 0:
            logger.info("ipo_document_read_skipped kind=%s reason=busy", doc.kind)
            return "busy"
        db.refresh(doc)
    else:
        doc.status, doc.error, doc.fetched_at = "reading", READER_MARK, now
        db.commit()
    try:
        return _read_document(db, c, doc, now=now, use_ai=use_ai, ai_call=ai_call)
    except (KeyboardInterrupt, SystemExit):
        db.rollback()
        again = db.get(IpoDocument, doc_id)
        if again is not None and again.status == "reading":
            again.status, again.error = "failed", "The read was stopped before it finished."
            db.commit()
        raise
    except NseBlocked:
        db.rollback()
        again = db.get(IpoDocument, doc_id)
        if again is not None:
            again.status = "pending"
            db.commit()
        raise
    except Exception as exc:  # noqa: BLE001 - recorded on the document; the next document is still read
        db.rollback()
        logger.warning("ipo_document_read_failed kind=%s error_class=%s", doc.kind, type(exc).__name__)
        again = db.get(IpoDocument, doc_id)
        if again is None:
            return "failed"
        again.status, again.error, again.fetched_at = "failed", f"{type(exc).__name__}: {str(exc)[:200]}", now
        db.commit()
        return "failed"


def _code_gaps(fin: dict[str, Any]) -> bool:
    """True when the code reader missed one of the main restated rows, or a year that its other rows have."""
    if any(k not in fin for k in reader.FIN_ROWS):
        return True
    years = {p for r in fin.values() for p in (r.get("values") or {}) if p.startswith("FY")}
    return any(not years <= {p for p, v in (fin[k].get("values") or {}).items() if v is not None} for k in reader.FIN_ROWS)


def _read_document(db: Session, c: PoliteNse, doc: IpoDocument, *, now: datetime, use_ai: bool, ai_call: Any) -> str:
    issue = db.get(IpoIssue, doc.issue_id)
    try:
        content = S.pdf(c, doc.url)
    except NseDocumentUnavailable as exc:
        doc.status, doc.error, doc.fetched_at = "unavailable", str(exc)[:300], now
        db.commit()
        return doc.status
    doc.sha256, doc.fetched_at = hashlib.sha256(content).hexdigest(), now
    try:
        pages = pdftext.pages_isolated(content)
    except pdftext.PdfUnreadable as exc:
        doc.status, doc.error = "failed", str(exc)[:300]
        db.commit()
        return doc.status
    doc.pages = len(pages)
    pdftext.save_text(_raw_dir(), doc.sha256, pages)
    if doc.kind == "allotment_notice":
        try:
            parsed = allotment.parse_notice(pages)
        except P.FormatUnrecognised as exc:
            doc.status, doc.error = "failed", f"format not recognised: {exc}"[:300]
            db.commit()
            return doc.status
        cats = {k: {kk: vv for kk, vv in v.items() if kk != "page"} for k, v in parsed["categories"].items()}
        taken = datetime.combine(issue.close_date or now_ist(now).date(), time(23, 59), tzinfo=IST)  # type: ignore[union-attr]
        store.record_snapshot(db, issue, cats, source="allotment_notice", taken_at=taken, is_final=True,  # type: ignore[arg-type]
                              raw={"url": doc.url, "pages": parsed["pages"], "anchor_shares": parsed["anchor_shares"], "anchor_price": parsed["anchor_price"]}, now=now)
        if parsed["anchor_shares"] and parsed["anchor_price"] and issue is not None and issue.anchor_cr is None:
            issue.anchor_cr = (Decimal(parsed["anchor_shares"]) * Decimal(parsed["anchor_price"]) / Decimal(10_000_000)).quantize(Decimal("0.01"))
            issue.sources = {**(issue.sources or {}), "anchor_cr": {"source": "allotment_notice", "at": now.isoformat(timespec="seconds")}}
        doc.status, doc.error = "read", None
        db.commit()
        return doc.status
    got = D.read(pages, price_high=issue.price_high if issue else None, company_name=issue.company_name if issue else None)
    AI.reset_used()
    answers, ai_model = reader.ask(pages, got["sections"], call=ai_call) if use_ai else ({}, None)
    if use_ai and _code_gaps(got["facts"]["financials"]):
        # the code reader goes first; only when it missed a row or a year does an AI reader copy the restated table, and each figure it gives is checked on
        # its page by code and kept only where the code has no figure of its own (cross_check_financials)
        pulled = EX.financials(pages, got["sections"], call=ai_call)
        if pulled:
            got["facts"]["financials"] = D._consistent(D.cross_check_financials(got["facts"]["financials"], pulled))
        peer_rows = EX.peers(pages, got["sections"], call=ai_call)
        if peer_rows:
            got["facts"]["peer_table"] = peer_rows
    missing = [k for k in reader.FIN_ROWS if k not in got["facts"]["financials"]]
    if use_ai and missing:
        extra = reader.ask_financials(pages, got["sections"], missing, call=ai_call)
        if extra:
            got["facts"]["financials"].update(extra)
    if use_ai and ai_call is None and AI.used_label():
        ai_model = AI.used_label()
    got["facts"]["derived"] = D.derived(got["facts"], price_high=issue.price_high if issue else None)
    try:
        got["facts"]["notes"] = N.read(pages, got["sections"])
    except Exception:                                    # the notes never stop a reading
        logger.exception("ipo investor notes failed for %s", doc.url)
    issue_ctx = {"ofs_share_pct": _ofs_share(issue)} if issue else None
    flags = D.flags(got["facts"], answers, issue=issue_ctx)
    if got["facts"].get("notes"):
        flags = N.merge_flags(flags, got["facts"]["notes"], N.points(got["facts"]["notes"], price_high=issue.price_high if issue else None,
                                                                    fin=got["facts"].get("financials") or {}, fresh_cr=issue.fresh_cr if issue else None,
                                                                    peers=got["facts"].get("peer_table")))
    row = db.scalar(select(IpoDocumentAnalysis).where(IpoDocumentAnalysis.document_id == doc.id, IpoDocumentAnalysis.reader_version == D.READER_VERSION))
    if row is None:
        row = IpoDocumentAnalysis(document_id=doc.id, reader_version=D.READER_VERSION, built_at=now, sections={}, facts={}, answers={}, flags=[])
        db.add(row)
    row.built_at, row.sections, row.facts, row.answers, row.flags, row.ai_model = now, got["sections"], got["facts"], answers, flags, ai_model
    fresh = (got["facts"].get("offer") or {}).get("fresh_issue_cr") or {}
    if issue is not None and issue.fresh_cr is None and fresh.get("value"):
        issue.fresh_cr = Decimal(fresh["value"])
        issue.sources = {**(issue.sources or {}), "fresh_cr": {"source": f"{doc.kind} page {fresh.get('page')}", "at": now.isoformat(timespec="seconds")}}
    only_new = (got["facts"].get("offer") or {}).get("fresh_only") or {}
    if issue is not None and issue.ofs_cr is None and only_new.get("value"):     # no one is selling: the whole issue is new shares
        issue.ofs_cr = Decimal(0)
        issue.sources = {**(issue.sources or {}), "ofs_cr": {"source": f"{doc.kind} page {only_new.get('page')} (fresh issue only)", "at": now.isoformat(timespec="seconds")}}
    doc.status, doc.error = "read", None
    db.commit()
    return doc.status


def reading_summary(answers: dict[str, Any] | None, ai_model: str | None) -> dict[str, Any]:
    """How the reader's questions came out: answered and checked on the page, answered but the quote not found on the page given, not stated in the document,
    chapter not found, or the call failed. ``ai`` is False when the reader was off (no answers asked)."""
    answers = answers or {}
    out = {"ai": bool(ai_model), "asked": len(reader.QUESTIONS) if ai_model else 0, "checked": 0, "unchecked": 0, "not_stated": 0, "no_chapter": 0, "failed": 0}
    for q in reader.QUESTIONS:
        a = answers.get(q["id"])
        if not a or not ai_model:
            continue
        if a.get("verified"):
            out["checked"] += 1
        elif a.get("error"):
            out["failed"] += 1
        elif a.get("section_missing"):
            out["no_chapter"] += 1
        elif a.get("answer") in {"yes", "no", "text"}:
            out["unchecked"] += 1
        else:
            out["not_stated"] += 1
    return out


def reread(db: Session, c: PoliteNse, symbol: str, *, now: datetime | None = None, use_ai: bool = True) -> list[dict[str, Any]]:
    """Reads one issue's offer documents again now (the kept file, no new download) and says what each reading found: chapters, restated rows, answers."""
    now = now or datetime.now(timezone.utc)
    issue = db.scalar(select(IpoIssue).where(IpoIssue.symbol == symbol.upper()).order_by(IpoIssue.open_date.desc().nulls_last()).limit(1))
    if issue is None:
        return []
    out = []
    docs = sorted(db.scalars(select(IpoDocument).where(IpoDocument.issue_id == issue.id, IpoDocument.kind.in_(tuple(KIND_ORDER)))), key=lambda d: KIND_ORDER.get(d.kind, 9))
    for doc in docs:
        status = read_document(db, c, doc, now=now, use_ai=use_ai, force=True)
        row = db.scalar(select(IpoDocumentAnalysis).where(IpoDocumentAnalysis.document_id == doc.id, IpoDocumentAnalysis.reader_version == D.READER_VERSION))
        ans = (row.answers if row else {}) or {}
        out.append({"kind": doc.kind, "status": status, "error": doc.error, "pages": doc.pages,
                    "chapters": {k: f"{v['from_page']}-{v['to_page']}" for k, v in ((row.sections if row else {}) or {}).items()},
                    "rows": {k: v.get("page") for k, v in (((row.facts if row else {}) or {}).get("financials") or {}).items()},
                    "derived": ((row.facts if row else {}) or {}).get("derived") or {},
                    "answers_verified": sum(1 for a in ans.values() if a.get("verified")), "answers_asked": len(ans),
                    "reading": reading_summary(ans, row.ai_model if row else None),
                    "peer_pages": (((row.facts if row else {}) or {}).get("peers") or {}).get("pages"),
                    "sector": SECT.issue_sector(db, issue.symbol, issue.status, ans, row.facts if row else None),
                    "unchecked": {k: {"page": a.get("page"), "quote": (a.get("quote") or "")[:120]} for k, a in ans.items()
                                  if not a.get("verified") and a.get("answer") in {"yes", "no", "text"}},
                    "chapters_by_keywords": sorted({k for k, a in ans.items() if a.get("found_by") == "keywords"})})
    return out


def _ofs_share(issue: IpoIssue | None) -> float | None:
    if issue is None or issue.fresh_cr is None or issue.ofs_cr is None:
        return None
    total = issue.fresh_cr + issue.ofs_cr
    return round(float(issue.ofs_cr / total * 100), 1) if total > 0 else None


KIND_ORDER = {"prospectus": 0, "rhp": 1, "drhp": 2}


def _raw_dir() -> str:
    from app.config import settings
    return settings.ipo_raw_dir


def _text_dirs() -> list[str]:
    """Where the page text of a document read may be kept: the API's own folder first, then the folders set in IPO_TEXT_DIRS (the history build keeps its own)."""
    from app.config import settings
    return [_raw_dir(), *[d.strip() for d in settings.ipo_text_dirs.split(",") if d.strip()]]


def requeue_interrupted_reads(db: Session) -> int:
    """At start-up this process reads nothing yet, so a document marked "reading" by this same server (or with no mark, from before marks were kept) was cut off
    by the restart (a deploy): it goes back in the queue at once, instead of waiting for READ_STUCK_AFTER and then the retry delay. A read that another process
    is running (a re-read by hand on the server) keeps its mark, so the restart never starts a second read of the same document."""
    host = f"reader:{socket.gethostname()}:"
    n = 0
    for doc in db.scalars(select(IpoDocument).where(IpoDocument.status == "reading")):
        if doc.error and doc.error.startswith("reader:") and not doc.error.startswith(host):
            continue
        doc.status, doc.error = "pending", None
        n += 1
    if n:
        db.commit()
    return n


TEXT_PAGES_MAX = 15           # pages of text one call returns
TEXT_PAGE_CHARS = 15_000      # characters of one page returned
TEXT_FIND_MAX = 60            # pages listed for a search
_text_building: set[str] = set()


def document_text(db: Session, issue_id: UUID, kind: str, *, start: int = 1, end: int | None = None, find: str | None = None) -> dict[str, Any] | None:
    """The page text of an issue's kept offer document, as the reader saw it, so a reading can be checked against the document itself. Only the kept file is used
    (nothing is downloaded). The text is kept after a reading; for a document read before that, it is prepared in the background and the answer says so."""
    doc = db.scalar(select(IpoDocument).where(IpoDocument.issue_id == issue_id, IpoDocument.kind == kind).order_by(IpoDocument.fetched_at.desc().nulls_last()).limit(1))
    if doc is None:
        return None
    base = {"kind": doc.kind, "url": doc.url, "status": doc.status, "pages": doc.pages}
    pages_ = next((t for d in _text_dirs() if (t := pdftext.load_text(d, doc.sha256)) is not None), None) if doc.sha256 else None
    if pages_ is None:
        kept = Path(_raw_dir()) / "docs" / (Path(doc.url.split("?")[0]).name)
        if not kept.exists():
            return {**base, "state": "not_kept", "text": "The file is not kept on the server yet; it is downloaded when the document is read."}
        key = str(doc.id)
        if key not in _text_building:
            _text_building.add(key)
            import threading

            def build() -> None:
                try:
                    content = kept.read_bytes()
                    if content[:4] == b"PK\x03\x04":
                        content = S.pdf_from_zip(content)
                    pdftext.save_text(_raw_dir(), hashlib.sha256(content).hexdigest(), pdftext.pages_isolated(content))
                except Exception as exc:  # noqa: BLE001 - recorded in the log; the next call tries again
                    logger.info("ipo_document_text_failed error_class=%s", type(exc).__name__)
                finally:
                    _text_building.discard(key)
            threading.Thread(target=build, name="ipo-doc-text", daemon=True).start()
            if doc.sha256 is None:
                return {**base, "state": "preparing", "text": "The page text is being prepared; ask again in a few minutes."}
        return {**base, "state": "preparing", "text": "The page text is being prepared; ask again in a few minutes."}
    out: dict[str, Any] = {**base, "state": "ready", "pages": len(pages_)}
    if find:
        needle = find.lower()
        hits = [i + 1 for i, t in enumerate(pages_) if needle in t.lower()]
        out["find"] = {"text": find, "pages": hits[:TEXT_FIND_MAX], "count": len(hits)}
    start = max(1, start)
    end = min(len(pages_), end if end is not None else start, start + TEXT_PAGES_MAX - 1)
    out["text_pages"] = [{"page": p, "text": pages_[p - 1][:TEXT_PAGE_CHARS]} for p in range(start, end + 1)] if start <= len(pages_) else []
    return out


def release_stuck_reads(db: Session, *, now: datetime | None = None) -> int:
    """Documents left "reading" by a read that never finished are marked failed with that reason (a live issue's are tried again later)."""
    now = now or datetime.now(timezone.utc)
    n = 0
    for doc in db.scalars(select(IpoDocument).where(IpoDocument.status == "reading", IpoDocument.fetched_at < now - READ_STUCK_AFTER)):
        doc.status, doc.error = "failed", "The last read did not finish (the server stopped it or ran out of memory)."
        n += 1
    if n:
        db.commit()
    return n


def _live_filter(today: date) -> Any:
    """Open issues, issues closed in the last 7 days (not listed yet) and upcoming issues opening within UPCOMING_DAYS (or with no date yet)."""
    return or_(IpoIssue.status == "open",
               and_(IpoIssue.status == "closed", IpoIssue.close_date >= today - timedelta(days=7)),
               and_(IpoIssue.status == "upcoming", or_(IpoIssue.open_date.is_(None), IpoIssue.open_date <= today + timedelta(days=UPCOMING_DAYS))))


def live_document_queue(db: Session, *, now: datetime | None = None) -> list[IpoDocument]:
    """Offer documents of live mainboard and NSE SME issues waiting to be read, in reading order: open issues first, then just-closed, then upcoming, mainboard
    before SME within each; the red herring
    prospectus or prospectus before a draft (a draft is skipped once the issue has one of those); waiting documents before ones that failed (tried again after
    READ_RETRY_AFTER, or OPEN_RETRY_AFTER while the issue is open)."""
    now = now or datetime.now(timezone.utc)
    today = now_ist(now).date()
    final = select(IpoDocument.issue_id).where(IpoDocument.kind.in_(("rhp", "prospectus")))
    retry = and_(IpoDocument.status.in_(("failed", "unavailable")),
                 or_(IpoDocument.fetched_at.is_(None), IpoDocument.fetched_at < now - READ_RETRY_AFTER,
                     and_(IpoIssue.status == "open", IpoDocument.fetched_at < now - OPEN_RETRY_AFTER)))
    current = select(IpoDocumentAnalysis.document_id).where(IpoDocumentAnalysis.reader_version == D.READER_VERSION)
    older = and_(IpoDocument.status == "read", IpoDocument.id.not_in(current))      # read by an older reader: read again (the file is kept, so no new download)
    q = (select(IpoDocument, IpoIssue.status, IpoIssue.board).join(IpoIssue, IpoIssue.id == IpoDocument.issue_id)
         .where(IpoIssue.board.in_(BOARDS_READ), _live_filter(today), IpoDocument.kind.in_(tuple(KIND_ORDER)),
                or_(IpoDocument.status == "pending", retry, older),
                or_(IpoDocument.kind != "drhp", IpoDocument.issue_id.not_in(final))))
    rows = db.execute(q).all()
    rank = {"open": 0, "closed": 1, "upcoming": 2}
    rows.sort(key=lambda r: (rank.get(r[1], 3), r[2] != "mainboard", r[0].status not in ("pending", "read"), KIND_ORDER.get(r[0].kind, 9), -(r[0].filed_on or date.min).toordinal()))
    return [r[0] for r in rows]


def read_pending_documents(db: Session, c: PoliteNse, *, limit: int = 3, now: datetime | None = None, open_only: bool = False) -> dict[str, int]:
    """Reads up to ``limit`` offer documents in priority order: open issues, then just-closed, then upcoming (see live_document_queue). Without ``open_only``, the
    rest of the budget goes to other pending documents of mainboard issues (allotment notices, newest issue first). Drafts of companies with no dates yet are
    read separately (history.read_drafts), after these."""
    now = now or datetime.now(timezone.utc)
    out = {"read": 0, "failed": 0, "stuck": release_stuck_reads(db, now=now)}
    todo = live_document_queue(db, now=now)[:limit]
    if not open_only and len(todo) < limit:
        live_ids = {d.id for d in todo}
        q = (select(IpoDocument).join(IpoIssue, IpoIssue.id == IpoDocument.issue_id)
             .where(IpoDocument.status == "pending", IpoIssue.board == "mainboard", IpoDocument.kind != "drhp")
             .order_by(IpoIssue.open_date.desc().nulls_last()).limit(limit))
        todo += [d for d in db.scalars(q) if d.id not in live_ids][: limit - len(todo)]
    for doc in todo:
        status = read_document(db, c, doc, now=now)
        if status != "busy":
            out["read" if status == "read" else "failed"] += 1
    return out


def record_outcomes(db: Session, user_id: UUID, *, now: datetime | None = None, limit: int = 30, nse: PoliteNse | None = None) -> int:
    """Listing outcomes for listed mainboard issues that do not have one yet, or whose day-30 close is still to come. With ``nse`` (a PoliteNse client), outcomes
    stored on Dhan's adjusted prices alone are also looked up again in NSE's daily file (see outcomes.record), so a later split or bonus no longer shows as a loss."""
    now = now or datetime.now(timezone.utc)
    done = 0
    todo = (IpoOutcome.issue_id.is_(None)) | (IpoOutcome.day30_close.is_(None) & (IpoOutcome.source != "dhan_nse"))
    if nse is not None:
        todo = todo | ((IpoOutcome.source == "dhan") & IpoOutcome.withdrawn.is_(False))
    q = (select(IpoIssue).outerjoin(IpoOutcome, IpoOutcome.issue_id == IpoIssue.id)
         .where(IpoIssue.board == "mainboard", IpoIssue.listing_date.is_not(None), IpoIssue.listing_date <= now.date(), todo)
         .order_by(IpoIssue.listing_date.desc()).limit(limit))
    for issue in list(db.scalars(q)):
        try:
            if outcomes.record(db, user_id, issue, now=now, nse=nse) is not None:
                done += 1
            db.commit()
        except NseBlocked:
            db.rollback()
            raise
        except Exception as exc:  # noqa: BLE001 - one stock's history failure never stops the others
            db.rollback()
            logger.info("ipo_outcome_failed symbol=%s error_class=%s", issue.symbol, type(exc).__name__)
    return done


def mark_listed(db: Session, *, now: datetime | None = None) -> int:
    """Closed issues whose listing date has passed become 'listed'."""
    today = now_ist(now).date()
    n = 0
    for issue in db.scalars(select(IpoIssue).where(IpoIssue.status.in_(("closed", "open")), IpoIssue.listing_date.is_not(None), IpoIssue.listing_date <= today)):
        issue.status = "listed"
        n += 1
    for issue in db.scalars(select(IpoIssue).where(IpoIssue.status == "open", IpoIssue.close_date < today)):
        issue.status = "closed"
        n += 1
    db.commit()
    return n


# --- reading back --------------------------------------------------------------------------------------------------------

def best_analysis(db: Session, issue_id: UUID) -> tuple[IpoDocument, IpoDocumentAnalysis] | None:
    rows = db.execute(select(IpoDocument, IpoDocumentAnalysis).join(IpoDocumentAnalysis, IpoDocumentAnalysis.document_id == IpoDocument.id)
                      .where(IpoDocument.issue_id == issue_id, IpoDocument.kind.in_(DOC_PREFERENCE))).all()
    if not rows:
        return None
    rows = sorted(rows, key=lambda r: (DOC_PREFERENCE.index(r[0].kind), -store.utc(r[1].built_at).timestamp()))
    return rows[0][0], rows[0][1]


SUMMARY_ROWS = ("revenue", "total_income", "ebitda", "pat", "net_worth", "borrowings", "eps_diluted", "cfo")


def _fresh_facts(issue: IpoIssue | None, facts: dict[str, Any]) -> dict[str, Any]:
    """The stored facts with their ratios worked out again from today's price band: the band is often announced after the document was read, and the issue
    P/E depends on it."""
    if issue is None or not facts:
        return facts
    return {**facts, "derived": {**(facts.get("derived") or {}), **D.derived(facts, price_high=issue.price_high)}}


def _notes_for(db: Session, doc: IpoDocument, an: IpoDocumentAnalysis, issue: IpoIssue | None = None) -> dict[str, Any] | None:
    """The investor notes of a reading. A reading made before this version of the notes gets them from the page text kept with it (no new download and no
    re-read); they are stored with the reading and their red, amber and good points are counted among its flags."""
    have = (an.facts or {}).get("notes")
    if have and have.get("version") == N.NOTES_VERSION:
        return have
    pages_ = next((t for d in _text_dirs() if (t := pdftext.load_text(d, doc.sha256)) is not None), None) if doc.sha256 else None
    if pages_ is None:
        return have
    try:
        got = N.read(pages_, an.sections or None)
    except Exception:
        logger.exception("ipo investor notes failed for %s", doc.url)
        return have
    try:
        an.facts = {**(an.facts or {}), "notes": got}
        an.flags = N.merge_flags(an.flags, got, N.points(got, price_high=issue.price_high if issue else None, fin=(an.facts or {}).get("financials") or {},
                                                         fresh_cr=issue.fresh_cr if issue else None, peers=(an.facts or {}).get("peer_table")))
        db.commit()
    except Exception:
        db.rollback()
    return got


def investor_notes(issue: IpoIssue | None, notes: dict[str, Any] | None, facts: dict[str, Any]) -> dict[str, Any] | None:
    """What the card shows of the notes: valuation checks worked out from today's price band, the points to weigh, and the document's own tables."""
    if not notes:
        return None
    worked = N.points(notes, price_high=issue.price_high if issue else None, fin=facts.get("financials") or {}, fresh_cr=issue.fresh_cr if issue else None,
                      peers=facts.get("peer_table"))
    lit = notes.get("litigation") or {}
    return {
        "version": notes.get("version"), "valuation": worked["valuation"], "points": worked["points"],
        "industry_pe": notes.get("industry_pe"), "industry_pb": notes.get("industry_pb"), "nav": notes.get("nav"), "waca": notes.get("waca") or {},
        "sellers": notes.get("selling_costs") or [], "kpis": notes.get("kpi_table") or [], "litigation": lit or None, "risks": notes.get("risks"),
        "fresh_only": bool(((facts.get("offer") or {}).get("fresh_only") or {}).get("value")),
    }


def document_summary(db: Session, issue: IpoIssue, a: tuple[IpoDocument, IpoDocumentAnalysis] | None, *, investor: bool = False) -> dict[str, Any] | None:
    """What the offer document said, in brief, for the card: the business, the latest full year's figures (each with its page), growth and ratios computed by code,
    the use of the money, the risks put first, the peers' P/E from the document's own table, and how much of it was read and checked. Only verified answers are
    used. ``rereading`` is True while a newer reader is going through the document again (the figures shown are from the earlier reading until it ends)."""
    if a is None:
        return None
    d_, an = a
    facts, answers = _fresh_facts(issue, an.facts or {}), an.answers or {}
    fin, der = facts.get("financials") or {}, facts.get("derived") or {}

    def said(qid: str) -> dict[str, Any] | None:
        x = answers.get(qid) or {}
        return {"text": x.get("summary"), "page": x.get("page")} if x.get("verified") and x.get("summary") else None
    years = sorted({k for r in fin.values() for k in (r.get("values") or {}) if k.startswith("FY")})
    latest = years[-1] if years else None
    figures = {k: {"value": fin[k]["values"].get(latest), "page": fin[k].get("page"), "unit": fin[k].get("unit"),
                   "by": (fin[k].get("period_source") or {}).get(latest) or fin[k].get("found_by") or "code",
                   "disagreement": (fin[k].get("gemini_disagreement") or {}).get(latest)}
               for k in SUMMARY_ROWS if k in fin and latest and fin[k]["values"].get(latest) is not None}
    med, n, pe_from = peer_pe_for(db, issue, an)
    checked = sum(len(r.get("values") or {}) for r in fin.values()) + sum(1 for p in facts.get("peer_table") or [] for k in ("pe", "eps_diluted", "ronw") if p.get(k))
    return {
        "kind": d_.kind, "pages": d_.pages, "built_at": an.built_at.isoformat(), "reader": an.reader_version, "rereading": reading_now(d_, an),
        "business": said("business_summary"), "objects": said("objects_summary"), "top_risks": said("top_risks"), "promoter_holding": said("promoter_holding"),
        "latest_year": latest, "figures": figures,
        "revenue_cagr_pct": der.get("revenue_cagr_pct"), "revenue_cagr_years": der.get("revenue_cagr_years"), "pat_margin_pct": der.get("pat_margin_pct"),
        "roe_pct": der.get("roe_pct"), "debt_to_net_worth": der.get("debt_to_net_worth"), "issue_pe": der.get("issue_pe"), "issue_pe_post": der.get("issue_pe_post"), "post_issue_dilution_pct": der.get("post_issue_dilution_pct"), "issue_pe_basis": der.get("issue_pe_basis"), "issue_eps": der.get("issue_eps"), "issue_eps_page": der.get("issue_eps_page"),
        "peer_pe_median": round(med, 1) if med is not None else None, "peers_with_pe": n, "peer_pe_from": pe_from,
        "peers": [p for p in facts.get("peer_table") or [] if not p.get("is_company")][:6],
        "figures_checked": checked, "reading": reading_summary(answers, an.ai_model),
        "investor": investor_notes(issue, _notes_for(db, d_, an, issue), facts) if investor else None,
    }


def flags_by_issue(db: Session, issue_ids: list[UUID]) -> dict[UUID, list[dict[str, Any]]]:
    """The flags of each issue's best-read offer document (red herring before prospectus before draft, newest reading first), in one query."""
    if not issue_ids:
        return {}
    rows = db.execute(select(IpoDocument.issue_id, IpoDocument.kind, IpoDocumentAnalysis.flags, IpoDocumentAnalysis.built_at)
                      .join(IpoDocumentAnalysis, IpoDocumentAnalysis.document_id == IpoDocument.id)
                      .where(IpoDocument.issue_id.in_(issue_ids), IpoDocument.kind.in_(DOC_PREFERENCE))).all()
    best: dict[UUID, tuple[tuple[int, float], list[dict[str, Any]]]] = {}
    for issue_id, kind, flags, built in rows:
        key = (DOC_PREFERENCE.index(kind), -store.utc(built).timestamp())
        if issue_id not in best or key < best[issue_id][0]:
            best[issue_id] = (key, list(flags or []))
    return {k: v[1] for k, v in best.items()}


def latest_snapshots(db: Session, issue_ids: list[UUID], *, final_only: bool = False) -> dict[UUID, IpoSubscriptionSnapshot]:
    """The latest bid reading of each issue, in one query, without the stored raw answers (which can be large)."""
    if not issue_ids:
        return {}
    q = select(IpoSubscriptionSnapshot).options(defer(IpoSubscriptionSnapshot.raw)).where(IpoSubscriptionSnapshot.issue_id.in_(issue_ids))
    if final_only:
        q = q.where(IpoSubscriptionSnapshot.is_final.is_(True))
    out: dict[UUID, IpoSubscriptionSnapshot] = {}
    for snap in db.scalars(q):
        have = out.get(snap.issue_id)
        if have is None or store.utc(snap.taken_at) > store.utc(have.taken_at):
            out[snap.issue_id] = snap
    return out


def size_cr(issue: IpoIssue) -> Decimal | None:
    if issue.issue_size_cr is not None:
        return issue.issue_size_cr
    price = issue.issue_price or issue.price_high
    if issue.shares_offered and price and issue.status in {"listed", "withdrawn"}:
        return (Decimal(issue.shares_offered) * price / CRORE).quantize(Decimal("0.01"))
    return None                     # an open issue's bid-table share count leaves out the anchor portion, so it is not an issue size


def issue_features(db: Session, issue: IpoIssue, snap: IpoSubscriptionSnapshot | None, *, analysis: dict[str, Any] | None | bool = False,
                   nifty: dict[Any, float | None] | None = None) -> dict[str, float]:
    if analysis is False:
        a = best_analysis(db, issue.id)
        analysis = {"flags": a[1].flags, "facts": a[1].facts} if a else None
    if nifty is not None:
        if issue.open_date not in nifty:
            nifty[issue.open_date] = outcomes.nifty_change_before(db, issue.open_date)
        n30 = nifty[issue.open_date]
    else:
        n30 = outcomes.nifty_change_before(db, issue.open_date)
    return M.feature_row(categories=snap.categories if snap else {}, open_date=issue.open_date, size_cr=size_cr(issue), nifty_30d_pct=n30,
                         analysis=analysis if isinstance(analysis, dict) else None)


CHECKED_SOURCES = {"dhan_nse", "nse", "exchange"}       # listing prices as traded (NSE's daily file for the day, with or without Dhan's candles), or an exchange-recorded withdrawal
UNCHECKED_SOURCES = {"dhan", "dhan_unmatched"}   # listing prices from Dhan's history alone, which is adjusted for later splits and bonuses


def outcome_ok(out: IpoOutcome, issue: IpoIssue) -> bool:  # noqa: ARG001 - the issue is kept in the signature for callers
    """Only an outcome checked against NSE's prices for the listing day counts (shown, trained on, compared with). One on Dhan's adjusted prices alone can be
    off by a split or bonus that came years later (Thyrocare's 2021 bonus halved its 2016 listing price in that history), so it waits for the NSE check, however
    plausible it looks."""
    return bool(out.withdrawn) or out.source in CHECKED_SOURCES


def dataset(db: Session) -> pd.DataFrame:
    """One row per listed (or withdrawn) mainboard issue with closing category bids and a known, plausible outcome."""
    rows: list[dict[str, Any]] = []
    pairs = list(db.execute(select(IpoIssue, IpoOutcome).join(IpoOutcome, IpoOutcome.issue_id == IpoIssue.id).where(IpoIssue.board == "mainboard")))
    finals = latest_snapshots(db, [i.id for i, _ in pairs], final_only=True)
    records = {r.issue_id: r for r in db.scalars(select(IpoVerdictRecord))}
    nifty: dict[Any, float | None] = {}
    for issue, out in pairs:
        if not outcome_ok(out, issue):
            continue
        if out.withdrawn:
            y, gain = 0, 0.0
        elif out.gain_close_pct is None:
            continue
        else:
            y, gain = int(out.gain_close_pct > 0), float(out.gain_close_pct)
        snap = finals.get(issue.id)
        if snap is None:
            continue
        feats = issue_features(db, issue, snap, nifty=nifty)
        rec = records.get(issue.id)
        if rec is not None and rec.layer_points is not None:
            feats["layer_points"] = float(rec.layer_points)          # what our other layers said before listing (track.py)
        listed_on = out.listing_date or issue.listing_date or issue.close_date
        if listed_on is None:
            continue
        rows.append({**feats, "y": y, "gain_pct": gain, "listed_on": pd.Timestamp(listed_on), "symbol": issue.symbol})
    return pd.DataFrame(rows)


def _f(v: Decimal | None) -> str | None:
    return store.money(v)


def _cats_view(snap: IpoSubscriptionSnapshot | None) -> dict[str, Any] | None:
    if snap is None:
        return None
    return {"taken_at": store.utc(snap.taken_at).isoformat(), "source": snap.source, "is_final": snap.is_final,
            "categories": {k: v for k, v in snap.categories.items() if k in P.CATEGORIES}}


def market_mood(db: Session, *, today: date, cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    """Average listing-day close of the latest mainboard listings checked against NSE's prices (withdrawals left out), up to cfg.layers.market_listings,
    and only those listed within cfg.layers.market_window_days: listings from years ago say nothing about today's market."""
    q = (select(IpoOutcome.gain_close_pct).join(IpoIssue, IpoIssue.id == IpoOutcome.issue_id)
         .where(IpoIssue.board == "mainboard", IpoOutcome.source == "dhan_nse", IpoOutcome.withdrawn.is_(False), IpoOutcome.gain_close_pct.is_not(None),
                IpoOutcome.listing_date <= today, IpoOutcome.listing_date >= today - timedelta(days=cfg.layers.market_window_days))
         .order_by(IpoOutcome.listing_date.desc()).limit(cfg.layers.market_listings))
    gains = [float(g) for g in db.scalars(q)]
    return {"listings": len(gains), "avg_gain_pct": round(sum(gains) / len(gains), 1) if gains else None}


def peer_pe_for(db: Session | None, issue: IpoIssue | None, an: IpoDocumentAnalysis) -> tuple[float | None, int, str | None]:
    """The median P/E of the listed peers the document names, and where it came from: 'stored' (the app's stored valuations of those peers) first, else
    'document' (the P/E the document itself prints for each peer). One source for the score and the summary, so the two never disagree."""
    if db is not None and issue is not None:
        sector = SECT.issue_sector(db, issue.symbol, issue.status, an.answers, an.facts)
        peers = (sector or {}).get("peers") or []
        med, n = SECT.peer_pe(db, peers) if peers else (None, 0)
        if med is not None:
            return med, n, "stored"
    med, n = EX.peer_pe_median((an.facts or {}).get("peer_table"))
    return med, n, "document" if med is not None else None


def quality_for(db: Session, issue: IpoIssue, a: tuple[IpoDocument, IpoDocumentAnalysis] | None, cfg: IpoConfig = DEFAULT) -> dict[str, Any] | None:
    """The business quality score from the best offer document read (quality.py), with the listed peers' P/E from the app's stored valuations."""
    if a is None:
        return None
    d_, an = a
    med, n, _ = peer_pe_for(db, issue, an)
    return QL.score(_fresh_facts(issue, an.facts or {}), an.answers, ofs_share_pct=_ofs_share(issue), peer_pe_median=med, peers_with_pe=n, kind=d_.kind, cfg=cfg)


def verdict_for(db: Session, issue: IpoIssue, doc: dict[str, Any] | None, *, now: datetime | None = None, cfg: IpoConfig = DEFAULT,
                snap: IpoSubscriptionSnapshot | None | bool = False, nifty: dict[Any, float | None] | None = None,
                mood: dict[str, Any] | None = None, pool: dict[str, Any] | None = None) -> dict[str, Any]:
    """``pool``: a cache dict shared across calls in one page, holding the past day-wise readings (bidphase.history) once read.

    The verdict panel, built from layers (see verdict.py): demand from the category bids, the offer document's flags, the issue's make-up, the market mood and
    the trained model, which is one layer and counts only once it has passed its yearly tests. The verdict is held back with a reason when bids are missing or
    stale; the layers that can be judged without bids are still returned."""
    now = now or datetime.now(timezone.utc)
    local = now_ist(now)
    if snap is False:
        snap = store.latest_snapshot(db, issue.id)
    assert snap is None or isinstance(snap, IpoSubscriptionSnapshot)
    state = (doc or {}).get("state", "not_trained")
    lo, hi = V.score_range()
    out: dict[str, Any] = {"model_state": state, "as_of": store.utc(snap.taken_at).isoformat() if snap else None, "early": None, "held_reason": None,
                           "p_higher": None, "expected_gain_pct": None, "rule": None, "decision": None, "layers": [], "score": None, "score_range": [lo, hi],
                           "thresholds": V.thresholds(cfg), "bid_phase": None, "projection": None, "quality": None}
    if issue.board != "mainboard":
        out["held_reason"] = SME_HELD
        return out
    stale = False
    if snap is None:
        out["held_reason"] = ("No category bids yet: the verdict comes once bidding opens." if issue.status in {"upcoming", "drhp_filed"}
                              else "No category bids are stored for this issue yet. They are read from NSE's issue page on the next IPO check.")
    else:
        bidding_now = (issue.status == "open" and issue.close_date is not None and local.weekday() < 5 and local.date() <= issue.close_date
                       and time(10, 0) <= local.time() <= time(17, 0))
        if bidding_now and (now - store.utc(snap.taken_at)) > timedelta(minutes=cfg.decision.stale_minutes):
            stale = True
            out["held_reason"] = (f"Bids were last read at {store.utc(snap.taken_at).astimezone(IST):%d %b %H:%M} IST, more than {cfg.decision.stale_minutes} "
                                  "minutes ago; the verdict waits for a fresh reading.")
        taken_local = store.utc(snap.taken_at).astimezone(IST)
        out["early"] = bool(not snap.is_final and issue.close_date is not None and (taken_local.date() < issue.close_date or taken_local.hour < cfg.decision.verdict_hour_ist))
        ph = BP.phase(issue.open_date, issue.close_date, store.utc(snap.taken_at), is_final=snap.is_final, cfg=cfg)
        out["bid_phase"] = ph
        if ph is not None:
            out["early"] = not ph["closing"]
        if out["early"] and ph is not None and not stale:
            if pool is None:
                pool = {}
            if "points" not in pool:
                pool["points"] = BP.history(db, cfg=cfg)
            out["projection"] = BP.project(snap.categories, ph["days_left"], [p for p in pool["points"] if p.issue_id != issue.id], cfg)
    a = best_analysis(db, issue.id)
    quality = quality_for(db, issue, a, cfg)
    out["quality"] = quality
    flags = list(a[1].flags) if a else None
    analysis = {"flags": a[1].flags, "facts": a[1].facts} if a else None
    if nifty is None:
        nifty = {}
    if issue.open_date not in nifty:
        nifty[issue.open_date] = outcomes.nifty_change_before(db, issue.open_date)
    mood = mood if mood is not None else market_mood(db, today=local.date(), cfg=cfg)
    if stale:
        dem, hard = V._layer("demand", None, "The last bid reading is too old to judge."), False
    else:
        dem, hard = V.demand(snap.categories if snap else None, final=not out["early"], cfg=cfg, phase=out["bid_phase"], projection=out["projection"])
    doc_layer, reds = V.document(flags, a[0].kind if a else None, cfg, quality=quality)
    layers = [dem, doc_layer, V.issue_layer(_ofs_share(issue), cfg), V.market(mood["avg_gain_pct"], mood["listings"], nifty[issue.open_date], cfg)]
    sc = None
    if snap is not None:
        feats = issue_features(db, issue, snap, analysis=analysis, nifty=nifty)
        pts = V.other_points(layers)
        feats["layer_points"] = pts if pts is not None else float("nan")
        rule = M.rule_score(pd.DataFrame([feats]), cfg)[0]
        out["rule"] = {"passes": bool(rule), "text": f"Simple rule (QIB at least {cfg.rule.min_qib_times:g}x and total at least {cfg.rule.min_total_times:g}x): "
                       + ("passes" if rule else "does not pass")}
        sc = M.score(doc, feats)
    if sc is not None:
        out["p_higher"], out["expected_gain_pct"] = sc["p_higher"], sc["expected_gain_pct"]
    layers.append(V.model_layer(state, out["p_higher"], cfg))
    out["layers"] = layers
    combined = V.combine(layers, hard_skip=hard, red_flags=reds, cfg=cfg)
    out["score"] = combined["score"]
    price = issue.issue_price or issue.price_high
    lot_value = (price * issue.lot_size) if price is not None and issue.lot_size else None
    out["lot_value"] = _f(lot_value)
    if out["held_reason"]:
        return out
    retail = ((snap.categories if snap else {}).get("retail") or {}).get("times")
    base = M.decide(p_higher=out["p_higher"], expected_gain_pct=out["expected_gain_pct"] if state == "passed" else None, retail_times=retail,
                    lot_value=lot_value, red_flags=reds, cfg=cfg)
    out["decision"] = {"verdict": combined["verdict"], "allotment_chance": base["allotment_chance"], "expected_value": base["expected_value"],
                       "reasons": combined["reasons"], "aim": V.aim(combined["verdict"], quality, cfg)}
    return out


def _outcome_view(out_row: IpoOutcome | None, issue: IpoIssue) -> dict[str, Any] | None:
    if out_row is None:
        return None
    if not outcome_ok(out_row, issue):
        return {"gain_open_pct": None, "gain_close_pct": None, "withdrawn": False, "day30_close": None, "listing_close": None, "listing_open": None,
                "checked": False, "note": "Not yet checked against NSE's prices for the listing day (the stored daily prices are adjusted for later splits and bonuses).",
                "last_close": None, "last_close_date": None, "gain_last_pct": None}
    return {"gain_open_pct": out_row.gain_open_pct, "gain_close_pct": out_row.gain_close_pct, "withdrawn": out_row.withdrawn,
            "day30_close": _f(out_row.day30_close), "listing_close": _f(out_row.listing_close), "listing_open": _f(out_row.listing_open), "checked": True, "note": None,
            "last_close": _f(out_row.last_close), "last_close_date": out_row.last_close_date.isoformat() if out_row.last_close_date else None,
            "gain_last_pct": out_row.gain_last_pct}


def _card(issue: IpoIssue, *, snap: IpoSubscriptionSnapshot | None, flags: list[dict[str, Any]] | None, outcome: IpoOutcome | None,
          verdict: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": str(issue.id), "symbol": issue.symbol, "company_name": issue.company_name, "status": issue.status, "board": issue.board, "exchange": issue.exchange,
        "open_date": issue.open_date.isoformat() if issue.open_date else None, "close_date": issue.close_date.isoformat() if issue.close_date else None,
        "listing_date": issue.listing_date.isoformat() if issue.listing_date else None,
        "price_low": _f(issue.price_low), "price_high": _f(issue.price_high), "issue_price": _f(issue.issue_price), "lot_size": issue.lot_size,
        "size_cr": _f(size_cr(issue)), "anchor_cr": _f(issue.anchor_cr),
        "subscription": _cats_view(snap),
        "flag_counts": {lvl: sum(1 for f in flags if f.get("level") == lvl) for lvl in ("red", "amber", "good")} if flags is not None else None,
        "top_flags": (flags or [])[:3],
        "verdict": verdict,
        "outcome": _outcome_view(outcome, issue),
    }


LISTED_ON_PAGE = 120
DRAFTS_ON_PAGE = 400
UPCOMING_DAYS = 10            # the Upcoming list: issues opening within this many days


def page(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    """Everything the IPOs page lists, in a handful of queries: each list is read on its own (so a long draft backlog never crowds out the open issues), and bids,
    document flags and outcomes are read for all issues at once, without the large stored raw answers."""
    now = now or datetime.now(timezone.utc)
    today = now_ist(now).date()
    doc = M.load()
    base = select(IpoIssue).options(defer(IpoIssue.raw)).where(IpoIssue.board == "mainboard")
    soon = today + timedelta(days=UPCOMING_DAYS)
    offered = select(IpoDocument.issue_id).where(IpoDocument.kind == "prospectus")       # the final prospectus is out: no longer a draft waiting for dates
    filed = (select(IpoDocument.issue_id, func.max(IpoDocument.filed_on).label("filed_on")).where(IpoDocument.kind == "drhp")
             .group_by(IpoDocument.issue_id).subquery())
    drafts = base.where(IpoIssue.status == "drhp_filed", IpoIssue.id.not_in(offered))
    lists = {
        "open": list(db.scalars(base.where(or_(IpoIssue.status == "open", and_(IpoIssue.status == "closed", IpoIssue.close_date >= today - timedelta(days=7))))
                                .order_by(IpoIssue.close_date.asc().nulls_last(), IpoIssue.company_name))),
        # opening in the next UPCOMING_DAYS days (or dates not announced yet)
        "upcoming": list(db.scalars(base.where(IpoIssue.status == "upcoming", or_(IpoIssue.open_date.is_(None), IpoIssue.open_date <= soon))
                                    .order_by(IpoIssue.open_date.asc().nulls_last(), IpoIssue.company_name).limit(100))),
        # SME issues (NSE Emerge) taking bids, closed in the last week, or opening soon: bids and the offer document's points, no Apply or Skip
        "sme": list(db.scalars(select(IpoIssue).options(defer(IpoIssue.raw)).where(IpoIssue.board == "sme", _live_filter(today))
                               .order_by(case((IpoIssue.status == "open", 0), (IpoIssue.status == "closed", 1), else_=2), IpoIssue.close_date.asc().nulls_last(),
                                         IpoIssue.open_date.asc().nulls_last(), IpoIssue.company_name).limit(60))),
        "drhp_filed": list(db.scalars(drafts.outerjoin(filed, filed.c.issue_id == IpoIssue.id)
                                      .order_by(filed.c.filed_on.desc().nulls_last(), IpoIssue.updated_at.desc()).limit(DRAFTS_ON_PAGE))),
        "listed": list(db.scalars(base.where(IpoIssue.status.in_(("listed", "withdrawn")))
                                  .order_by(IpoIssue.listing_date.desc().nulls_last(), IpoIssue.open_date.desc().nulls_last()).limit(LISTED_ON_PAGE))),
    }
    with_bids = [i.id for g in ("open", "upcoming", "listed", "sme") for i in lists[g]]
    snaps = latest_snapshots(db, with_bids)
    for i in lists["open"] + lists["upcoming"] + lists["sme"]:
        a_ = best_analysis(db, i.id)
        if a_:
            _notes_for(db, a_[0], a_[1], i)           # once per reading: the notes' points are counted among the flags shown on the cards
    flags = flags_by_issue(db, [i.id for g in lists.values() for i in g])
    listed_ids = [i.id for i in lists["listed"]]
    outs = {o.issue_id: o for o in db.scalars(select(IpoOutcome).where(IpoOutcome.issue_id.in_(listed_ids)))} if listed_ids else {}
    nifty: dict[Any, float | None] = {}
    mood = market_mood(db, today=today)
    pool: dict[str, Any] = {}
    groups: dict[str, list[dict[str, Any]]] = {}
    for g, issues in lists.items():
        groups[g] = [_card(i, snap=snaps.get(i.id), flags=flags.get(i.id), outcome=outs.get(i.id),
                           verdict=verdict_for(db, i, doc, now=now, snap=snaps.get(i.id), nifty=nifty, mood=mood, pool=pool) if g in {"open", "upcoming", "sme"} else None)
                     for i in issues]
    from app.research.ipo import track as TRK
    every_record = list(db.scalars(select(IpoVerdictRecord)))              # a few hundred rows: one read for the cards and the track record
    recs = {r.issue_id: r for r in every_record}
    for card, i in zip(groups["listed"], lists["listed"], strict=True):
        snap = snaps.get(i.id)
        card["bid_source"] = snap.source if snap else None
        card["verdict_record"] = TRK.view(recs.get(i.id))
    states = document_states(db, [i.id for g in ("open", "upcoming", "sme") for i in lists[g] if i.id not in flags], now=now)
    for g in ("open", "upcoming", "sme"):
        for card, i in zip(groups[g], lists[g], strict=True):
            card["document"] = states.get(i.id) if i.id not in flags else None
            if i.id in flags:
                a = best_analysis(db, i.id)
                card["doc_summary"] = document_summary(db, i, a)
                if g in {"open", "sme"} and i.status != "upcoming":
                    card["sector"] = SECT.issue_sector(db, i.symbol, i.status, a[1].answers if a else None, a[1].facts if a else None)
    last = db.scalar(select(IpoSubscriptionSnapshot.fetched_at).order_by(IpoSubscriptionSnapshot.fetched_at.desc()).limit(1))
    counts = {g: n for g, n in db.execute(select(IpoIssue.status, func.count()).where(IpoIssue.board == "mainboard").group_by(IpoIssue.status))}
    later = db.scalar(select(func.count()).select_from(IpoIssue).where(IpoIssue.status == "upcoming", IpoIssue.open_date > soon)) or 0
    drafts_total = db.scalar(select(func.count()).select_from(drafts.subquery())) or 0
    unread = db.scalar(select(func.count()).select_from(_pending_drafts().subquery())) or 0
    from app.research.ipo import forward as FWD
    return {"groups": groups, "model": {**model_card(doc), "forward_test": FWD.summary(db), "verdict_track": TRK.summary(db, every_record)},
            "totals": {"drhp_filed": drafts_total, "listed": counts.get("listed", 0) + counts.get("withdrawn", 0), "upcoming_later": later, "drafts_unread": unread,
                       "upcoming_days": UPCOMING_DAYS, "sme": len(lists["sme"])},
            "market": mood,
            "sources": {"nse_enabled": _nse_on(), "watch_enabled": _watch_on(), "last_bid_reading": last.isoformat() if last else None, "ai_reader": reader.ai_available()}, "disclaimer": DISCLAIMER}


def document_states(db: Session, issue_ids: list[UUID], *, now: datetime | None = None) -> dict[UUID, dict[str, Any]]:
    """For issues whose offer document has no reading yet: where it stands. "none" (no document on NSE's issue page yet), "queued" (with its place in the reading
    order), "reading", or "failed" / "unavailable" with the reason and when it is tried again."""
    if not issue_ids:
        return {}
    now = now or datetime.now(timezone.utc)
    queue = [d.id for d in live_document_queue(db, now=now)]
    docs: dict[UUID, list[IpoDocument]] = {}
    for d in db.scalars(select(IpoDocument).where(IpoDocument.issue_id.in_(issue_ids), IpoDocument.kind.in_(tuple(KIND_ORDER)))):
        docs.setdefault(d.issue_id, []).append(d)
    out: dict[UUID, dict[str, Any]] = {}
    for issue_id in issue_ids:
        mine = sorted(docs.get(issue_id, []), key=lambda d: KIND_ORDER.get(d.kind, 9))
        if not mine:
            out[issue_id] = {"state": "none"}
            continue
        d = mine[0]
        state: dict[str, Any] = {"state": "queued" if d.status == "pending" else d.status, "kind": d.kind}
        if d.id in queue:
            state["place"] = queue.index(d.id) + 1
        if d.status in ("failed", "unavailable"):
            state["reason"] = d.error
            if d.fetched_at is not None:
                state["retry_after"] = (store.utc(d.fetched_at) + READ_RETRY_AFTER).isoformat(timespec="minutes")
        if d.status == "read":
            state["state"] = "read_no_flags"      # read, but its reading is stored under an older reader version or holds nothing
        out[issue_id] = state
    return out


def _pending_drafts() -> Any:
    from app.research.ipo import history
    return history.pending_drafts_query()


def _nse_on() -> bool:
    from app.config import settings
    return bool(settings.ipo_nse_enabled)


def _watch_on() -> bool:
    from app.config import settings
    return bool(settings.ipo_watch_enabled)


def model_card(doc: dict[str, Any] | None) -> dict[str, Any]:
    if not doc:
        return {"state": "not_trained", "reason": "No model file yet: the history build on the server has not run.", "validation": None}
    keep = ("state", "reason", "version", "built_at", "rows", "listed_higher", "data_range", "validation", "weights", "features")
    return {k: doc.get(k) for k in keep}


SIMILAR_MIN_SAME_SECTOR = 3     # fewer same-sector matches than this: the table is filled with the closest by demand, each marked as another sector


def similar(db: Session, issue: IpoIssue, feats: dict[str, float], n: int = 5, *, sector: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Listed issues closest in demand and size (QIB, retail and total times subscribed, issue size), with how they listed. Distance by code on those four inputs.

    When the issue's sector is known, issues in the same sector come first; each row says whether it matches on sector and demand, or on demand only."""
    keys = ("log_qib", "log_retail", "log_total", "log_size_cr")
    if any(math.isnan(feats.get(k, float("nan"))) for k in ("log_qib", "log_total")):
        return []
    q = (select(IpoIssue, IpoOutcome).options(defer(IpoIssue.raw)).join(IpoOutcome, IpoOutcome.issue_id == IpoIssue.id)
         .where(IpoIssue.board == "mainboard", IpoIssue.id != issue.id, IpoOutcome.gain_close_pct.is_not(None)).limit(1500))
    pairs = [(o, r) for o, r in db.execute(q) if outcome_ok(r, o)]
    finals = latest_snapshots(db, [o.id for o, _ in pairs], final_only=True)
    out: list[tuple[float, dict[str, Any]]] = []
    for other, res in pairs:
        snap = finals.get(other.id)
        if snap is None:
            continue
        f2 = M.feature_row(categories=snap.categories, open_date=other.open_date, size_cr=size_cr(other), nifty_30d_pct=None, analysis=None)
        dims = [(feats[k] - f2[k]) ** 2 for k in keys if not math.isnan(feats.get(k, float("nan"))) and not math.isnan(f2[k])]
        if len(dims) < 2:
            continue
        out.append((math.sqrt(sum(dims) / len(dims)), {"symbol": other.symbol, "company_name": other.company_name,
                                                        "listing_date": other.listing_date.isoformat() if other.listing_date else None,
                                                        "qib": (snap.categories.get("qib") or {}).get("times"), "total": (snap.categories.get("total") or {}).get("times"),
                                                        "gain_close_pct": res.gain_close_pct}))
    out.sort(key=lambda x: x[0])
    rows = [r for _, r in out]
    classes = SECT.classify(db, {r["symbol"] for r in rows if r["symbol"]})
    for r in rows:
        c = classes.get((r["symbol"] or "").upper()) or {}
        r["sector"], r["industry"] = c.get("sector"), c.get("industry")
        r["match"] = "demand"
    want = (sector or {}).get("sector")
    if not want:
        return rows[:n]
    same = [dict(r, match="sector_and_demand") for r in rows if r["sector"] == want][:n]
    if len(same) >= SIMILAR_MIN_SAME_SECTOR:
        return same
    return same + [r for r in rows if r["sector"] != want][:n - len(same)]


def detail(db: Session, issue_id: UUID, *, now: datetime | None = None) -> dict[str, Any] | None:
    now = now or datetime.now(timezone.utc)
    issue = db.get(IpoIssue, issue_id)
    if issue is None:
        return None
    doc = M.load()
    snap = store.latest_snapshot(db, issue.id)
    a = best_analysis(db, issue.id)
    if a:
        _notes_for(db, a[0], a[1], issue)            # counts the notes' points among the flags before the verdict is worked out
    nifty: dict[Any, float | None] = {}
    card = _card(issue, snap=snap, flags=a[1].flags if a else None, outcome=db.get(IpoOutcome, issue.id),
                 verdict=verdict_for(db, issue, doc, now=now, snap=snap, nifty=nifty) if issue.status not in {"drhp_filed"} else None)
    snaps = list(db.scalars(select(IpoSubscriptionSnapshot).options(defer(IpoSubscriptionSnapshot.raw))
                            .where(IpoSubscriptionSnapshot.issue_id == issue.id).order_by(IpoSubscriptionSnapshot.taken_at)))
    by_day: dict[str, IpoSubscriptionSnapshot] = {}
    for s in snaps:
        by_day[store.utc(s.taken_at).astimezone(IST).date().isoformat()] = s
    card["by_day"] = [{"day": d, **(_cats_view(s) or {})} for d, s in sorted(by_day.items())]
    card["timeline"] = [{"what": w, "date": d.isoformat()} for w, d in (("Bidding opens", issue.open_date), ("Bidding closes", issue.close_date), ("Listing", issue.listing_date)) if d]
    docs = list(db.scalars(select(IpoDocument).where(IpoDocument.issue_id == issue.id)))
    kept = {an.document_id: an for an in db.scalars(select(IpoDocumentAnalysis).options(defer(IpoDocumentAnalysis.answers), defer(IpoDocumentAnalysis.facts))
                                                   .where(IpoDocumentAnalysis.document_id.in_([d.id for d in docs])).order_by(IpoDocumentAnalysis.built_at))} if docs else {}
    card["documents"] = [{"kind": d.kind, "url": d.url, "status": shown_status(d, kept.get(d.id)), "pages": d.pages,
                          "error": None if (d.error or "").startswith("reader:") else d.error} for d in docs]
    if a:
        d_, an = a
        facts = {k: v for k, v in (an.facts or {}).items() if k != "peers"}
        if (an.facts or {}).get("peers"):
            facts["peer_pages"] = an.facts["peers"].get("pages")
        card["analysis"] = {"document_kind": d_.kind, "built_at": an.built_at.isoformat(), "ai_model": an.ai_model, "flags": an.flags, "facts": facts,
                            "sections": an.sections, "reading": reading_summary(an.answers, an.ai_model),
                            "key_points": [{"id": q["id"], "question": q["q"], **an.answers[q["id"]]} for q in reader.QUESTIONS
                                           if q["id"] in an.answers and an.answers[q["id"]].get("verified")]}
        drhp = next((x for x in docs if x.kind == "drhp"), None)
        if d_.kind != "drhp" and drhp is not None:
            old = db.scalar(select(IpoDocumentAnalysis).where(IpoDocumentAnalysis.document_id == drhp.id).order_by(IpoDocumentAnalysis.built_at.desc()).limit(1))
            if old is not None:
                card["analysis"]["changes_from_draft"] = D.compare({"facts": old.facts, "answers": old.answers}, {"facts": an.facts, "answers": an.answers})
    else:
        card["analysis"] = None
    card["quality"] = (card.get("verdict") or {}).get("quality") if card.get("verdict") else quality_for(db, issue, a)
    card["doc_summary"] = document_summary(db, issue, a, investor=True)
    fsnap = store.latest_snapshot(db, issue.id, final_only=True) or snap
    analysis = {"flags": a[1].flags, "facts": a[1].facts} if a else None
    card["sector"] = SECT.issue_sector(db, issue.symbol, issue.status, a[1].answers if a else None, a[1].facts if a else None)
    card["similar"] = similar(db, issue, issue_features(db, issue, fsnap, analysis=analysis, nifty=nifty), sector=card["sector"]) if fsnap else []
    card["disclaimer"] = DISCLAIMER
    return card


def raw_dir() -> Path:
    from app.config import settings
    return Path(settings.ipo_raw_dir)


__all__ = ["refresh_calendar", "snapshot_open", "find_documents", "read_document", "read_pending_documents", "record_outcomes", "mark_listed", "dataset", "page", "detail",
           "NseBlocked"]
