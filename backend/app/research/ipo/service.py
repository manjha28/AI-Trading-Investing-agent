"""The IPO analyser's work cycles (calendar, bid snapshots, documents, outcomes) and what the IPOs page shows.

Each cycle is safe to run again: it only adds what is new. Every cycle respects IPO_NSE_ENABLED (sources.client raises IpoSourceOff when it is off)."""
from __future__ import annotations

import hashlib
import logging
import math
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ipo import IpoDocument, IpoDocumentAnalysis, IpoIssue, IpoOutcome, IpoSubscriptionSnapshot
from app.research.ipo import DISCLAIMER, allotment, documents as D, model as M, outcomes, parse as P, pdftext, reader, sources as S, store
from app.research.ipo.config import DEFAULT, IpoConfig
from app.services.nse_data import NseBlocked, NseDocumentUnavailable, PoliteNse

logger = logging.getLogger(__name__)
IST = store.IST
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
    return counts


def _categories_from(data: Any) -> dict[str, dict[str, Any]] | None:
    table = P.find_category_table(data)
    if not table:
        return None
    try:
        return P.categories_from_rows(table)
    except P.FormatUnrecognised:
        return None


def snapshot_open(db: Session, c: PoliteNse, *, now: datetime | None = None) -> dict[str, Any]:
    """One reading of the category bids of every open mainboard issue (and the closing reading of one that closed today or yesterday)."""
    now = now or datetime.now(timezone.utc)
    local = now_ist(now)
    out: dict[str, Any] = {"read": 0, "unrecognised": [], "final": 0}
    q = select(IpoIssue).where(IpoIssue.board == "mainboard", IpoIssue.symbol.is_not(None), IpoIssue.status.in_(("open", "closed")),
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
    return out


def find_documents(db: Session, c: PoliteNse, issue: IpoIssue, *, detail_data: Any = None, offer_docs: Any = None) -> int:
    """Records the offer documents and allotment notices that the issue's NSE detail page (and NSE's offer-document list) link to. Returns how many are new."""
    found: list[tuple[str, str]] = []
    if detail_data is None and issue.symbol:
        try:
            detail_data = S.detail(c, issue.symbol, issue.series)
        except NseDocumentUnavailable:
            detail_data = None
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
    for kind, url in found:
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


def read_document(db: Session, c: PoliteNse, doc: IpoDocument, *, now: datetime | None = None, use_ai: bool = True, ai_call: Any = None) -> str:
    """Downloads and reads one document. Returns its new status."""
    now = now or datetime.now(timezone.utc)
    issue = db.get(IpoIssue, doc.issue_id)
    try:
        content = S.pdf(c, doc.url)
    except NseDocumentUnavailable as exc:
        doc.status, doc.error, doc.fetched_at = "unavailable", str(exc)[:300], now
        db.commit()
        return doc.status
    doc.sha256, doc.fetched_at = hashlib.sha256(content).hexdigest(), now
    try:
        pages = pdftext.pages(content)
    except pdftext.PdfUnreadable as exc:
        doc.status, doc.error = "failed", str(exc)[:300]
        db.commit()
        return doc.status
    doc.pages = len(pages)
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
    got = D.read(pages, price_high=issue.price_high if issue else None)
    answers, ai_model = reader.ask(pages, got["sections"], call=ai_call) if use_ai else ({}, None)
    issue_ctx = {"ofs_share_pct": _ofs_share(issue)} if issue else None
    flags = D.flags(got["facts"], answers, issue=issue_ctx)
    row = db.scalar(select(IpoDocumentAnalysis).where(IpoDocumentAnalysis.document_id == doc.id, IpoDocumentAnalysis.reader_version == D.READER_VERSION))
    if row is None:
        row = IpoDocumentAnalysis(document_id=doc.id, reader_version=D.READER_VERSION, built_at=now, sections={}, facts={}, answers={}, flags=[])
        db.add(row)
    row.built_at, row.sections, row.facts, row.answers, row.flags, row.ai_model = now, got["sections"], got["facts"], answers, flags, ai_model
    fresh = (got["facts"].get("offer") or {}).get("fresh_issue_cr") or {}
    if issue is not None and issue.fresh_cr is None and fresh.get("value"):
        issue.fresh_cr = Decimal(fresh["value"])
        issue.sources = {**(issue.sources or {}), "fresh_cr": {"source": f"{doc.kind} page {fresh.get('page')}", "at": now.isoformat(timespec="seconds")}}
    doc.status, doc.error = "read", None
    db.commit()
    return doc.status


def _ofs_share(issue: IpoIssue | None) -> float | None:
    if issue is None or issue.fresh_cr is None or issue.ofs_cr is None:
        return None
    total = issue.fresh_cr + issue.ofs_cr
    return round(float(issue.ofs_cr / total * 100), 1) if total > 0 else None


def read_pending_documents(db: Session, c: PoliteNse, *, limit: int = 3, now: datetime | None = None) -> dict[str, int]:
    """Reads up to ``limit`` pending documents of open, upcoming or just-closed mainboard issues (newest first)."""
    out = {"read": 0, "failed": 0}
    q = (select(IpoDocument).join(IpoIssue, IpoIssue.id == IpoDocument.issue_id)
         .where(IpoDocument.status == "pending", IpoIssue.board == "mainboard").order_by(IpoIssue.open_date.desc().nulls_last()).limit(limit))
    for doc in list(db.scalars(q)):
        status = read_document(db, c, doc, now=now)
        out["read" if status == "read" else "failed"] += 1
    return out


def record_outcomes(db: Session, user_id: UUID, *, now: datetime | None = None, limit: int = 30) -> int:
    """Listing outcomes for listed mainboard issues that do not have one yet (Dhan candles)."""
    now = now or datetime.now(timezone.utc)
    done = 0
    q = (select(IpoIssue).outerjoin(IpoOutcome, IpoOutcome.issue_id == IpoIssue.id)
         .where(IpoIssue.board == "mainboard", IpoIssue.listing_date.is_not(None), IpoIssue.listing_date <= now.date(),
                (IpoOutcome.issue_id.is_(None)) | (IpoOutcome.day30_close.is_(None)))
         .order_by(IpoIssue.listing_date.desc()).limit(limit))
    for issue in list(db.scalars(q)):
        try:
            if outcomes.record(db, user_id, issue, now=now) is not None:
                done += 1
            db.commit()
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
    rows = sorted(rows, key=lambda r: (DOC_PREFERENCE.index(r[0].kind), -r[1].built_at.timestamp()))
    return rows[0][0], rows[0][1]


def size_cr(issue: IpoIssue) -> Decimal | None:
    if issue.issue_size_cr is not None:
        return issue.issue_size_cr
    price = issue.issue_price or issue.price_high
    if issue.shares_offered and price:
        return (Decimal(issue.shares_offered) * price / Decimal(10_000_000)).quantize(Decimal("0.01"))
    return None


def issue_features(db: Session, issue: IpoIssue, snap: IpoSubscriptionSnapshot | None) -> dict[str, float]:
    a = best_analysis(db, issue.id)
    analysis = {"flags": a[1].flags, "facts": a[1].facts} if a else None
    return M.feature_row(categories=snap.categories if snap else {}, open_date=issue.open_date, size_cr=size_cr(issue),
                         nifty_30d_pct=outcomes.nifty_change_before(db, issue.open_date), analysis=analysis)


def dataset(db: Session) -> pd.DataFrame:
    """One row per listed (or withdrawn) mainboard issue with closing category bids and a known outcome."""
    rows: list[dict[str, Any]] = []
    q = select(IpoIssue, IpoOutcome).join(IpoOutcome, IpoOutcome.issue_id == IpoIssue.id).where(IpoIssue.board == "mainboard")
    for issue, out in db.execute(q):
        if out.withdrawn:
            y, gain = 0, 0.0
        elif out.gain_close_pct is None:
            continue
        else:
            y, gain = int(out.gain_close_pct > 0), float(out.gain_close_pct)
        snap = store.latest_snapshot(db, issue.id, final_only=True)
        if snap is None:
            continue
        feats = issue_features(db, issue, snap)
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


def verdict_for(db: Session, issue: IpoIssue, doc: dict[str, Any] | None, *, now: datetime | None = None, cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    """The verdict panel: model state, chance, expected gain, allotment chance, expected value, verdict and reasons. Held back with a reason when the bids are stale or missing."""
    now = now or datetime.now(timezone.utc)
    local = now_ist(now)
    snap = store.latest_snapshot(db, issue.id)
    state = (doc or {}).get("state", "not_trained")
    out: dict[str, Any] = {"model_state": state, "as_of": store.utc(snap.taken_at).isoformat() if snap else None, "early": None, "held_reason": None,
                           "p_higher": None, "expected_gain_pct": None, "rule": None, "decision": None}
    if issue.board != "mainboard":
        out["held_reason"] = "SME issues are not analysed."
        return out
    if snap is None:
        out["held_reason"] = "No category bids yet: the verdict comes once bidding opens." if issue.status in {"upcoming", "drhp_filed"} else "No category bids are stored for this issue."
        return out
    bidding_now = issue.status == "open" and issue.close_date is not None and local.date() <= issue.close_date and time(9, 0) <= local.time() <= time(17, 30)
    if bidding_now and (now - store.utc(snap.taken_at)) > timedelta(minutes=cfg.decision.stale_minutes):
        out["held_reason"] = f"Bids were last read at {store.utc(snap.taken_at).astimezone(IST):%d %b %H:%M} IST, more than {cfg.decision.stale_minutes} minutes ago; the verdict waits for a fresh reading."
        return out
    taken_local = store.utc(snap.taken_at).astimezone(IST)
    out["early"] = bool(not snap.is_final and issue.close_date is not None and (taken_local.date() < issue.close_date or taken_local.hour < cfg.decision.verdict_hour_ist))
    feats = issue_features(db, issue, snap)
    rule = M.rule_score(pd.DataFrame([feats]), cfg)[0]
    out["rule"] = {"passes": bool(rule), "text": f"Simple rule (QIB at least {cfg.rule.min_qib_times:g}x and total at least {cfg.rule.min_total_times:g}x): "
                   + ("passes" if rule else "does not pass")}
    sc = M.score(doc, feats)
    a = best_analysis(db, issue.id)
    reds = sum(1 for f in (a[1].flags if a else []) if f.get("level") == "red")
    price = issue.issue_price or issue.price_high
    lot_value = (price * issue.lot_size) if price is not None and issue.lot_size else None
    retail = (snap.categories.get("retail") or {}).get("times")
    if sc is not None:
        out["p_higher"], out["expected_gain_pct"] = sc["p_higher"], sc["expected_gain_pct"]
    out["decision"] = M.decide(p_higher=out["p_higher"], expected_gain_pct=out["expected_gain_pct"], retail_times=retail, lot_value=lot_value, red_flags=reds, cfg=cfg)
    out["lot_value"] = _f(lot_value)
    if state != "passed" and out["decision"]["verdict"]:
        out["decision"]["reasons"].append("Learning mode: the model has not passed its yearly tests, so this verdict is for reading only.")
    return out


def _issue_card(db: Session, issue: IpoIssue, doc: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    snap = store.latest_snapshot(db, issue.id)
    a = best_analysis(db, issue.id)
    flags = a[1].flags if a else []
    out_row = db.get(IpoOutcome, issue.id)
    return {
        "id": str(issue.id), "symbol": issue.symbol, "company_name": issue.company_name, "status": issue.status, "board": issue.board,
        "open_date": issue.open_date.isoformat() if issue.open_date else None, "close_date": issue.close_date.isoformat() if issue.close_date else None,
        "listing_date": issue.listing_date.isoformat() if issue.listing_date else None,
        "price_low": _f(issue.price_low), "price_high": _f(issue.price_high), "issue_price": _f(issue.issue_price), "lot_size": issue.lot_size,
        "size_cr": _f(size_cr(issue)), "anchor_cr": _f(issue.anchor_cr),
        "subscription": _cats_view(snap),
        "flag_counts": {lvl: sum(1 for f in flags if f.get("level") == lvl) for lvl in ("red", "amber", "good")} if a else None,
        "top_flags": flags[:3],
        "verdict": verdict_for(db, issue, doc, now=now) if issue.status in {"open", "closed"} else None,
        "outcome": {"gain_open_pct": out_row.gain_open_pct, "gain_close_pct": out_row.gain_close_pct, "withdrawn": out_row.withdrawn,
                    "day30_close": _f(out_row.day30_close), "listing_close": _f(out_row.listing_close)} if out_row else None,
    }


def page(db: Session, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    doc = M.load()
    # Nulls LAST: a drhp_filed issue usually has no open_date yet, and there can be hundreds of them. Sorting nulls first
    # let that backlog consume the whole limit before any dated (open/upcoming/listed) issue was ever reached.
    issues = list(db.scalars(select(IpoIssue).where(IpoIssue.board == "mainboard").order_by(IpoIssue.open_date.desc().nulls_last(), IpoIssue.updated_at.desc()).limit(400)))
    groups: dict[str, list[dict[str, Any]]] = {"open": [], "upcoming": [], "drhp_filed": [], "listed": []}
    for issue in issues:
        g = {"open": "open", "closed": "open", "upcoming": "upcoming", "drhp_filed": "drhp_filed", "listed": "listed", "withdrawn": "listed"}.get(issue.status)
        if g is None or (g == "listed" and len(groups["listed"]) >= 120):
            continue
        if g == "open" and issue.status == "closed" and issue.close_date and issue.close_date < now_ist(now).date() - timedelta(days=7):
            continue
        groups[g].append(_issue_card(db, issue, doc, now))
    last = db.scalar(select(IpoSubscriptionSnapshot.fetched_at).order_by(IpoSubscriptionSnapshot.fetched_at.desc()).limit(1))
    return {"groups": groups, "model": model_card(doc), "sources": {"nse_enabled": _nse_on(), "last_bid_reading": last.isoformat() if last else None,
            "ai_reader": reader.ai_available()}, "disclaimer": DISCLAIMER}


def _nse_on() -> bool:
    from app.config import settings
    return bool(settings.ipo_nse_enabled)


def model_card(doc: dict[str, Any] | None) -> dict[str, Any]:
    if not doc:
        return {"state": "not_trained", "reason": "No model file yet: the history build on the server has not run.", "validation": None}
    keep = ("state", "reason", "version", "built_at", "rows", "listed_higher", "data_range", "validation", "weights", "features")
    return {k: doc.get(k) for k in keep}


def similar(db: Session, issue: IpoIssue, feats: dict[str, float], n: int = 5) -> list[dict[str, Any]]:
    """Listed issues closest in demand and size (QIB, retail and total times subscribed, issue size), with how they listed. Distance by code on those four inputs."""
    keys = ("log_qib", "log_retail", "log_total", "log_size_cr")
    if any(math.isnan(feats.get(k, float("nan"))) for k in ("log_qib", "log_total")):
        return []
    out: list[tuple[float, dict[str, Any]]] = []
    q = select(IpoIssue, IpoOutcome).join(IpoOutcome, IpoOutcome.issue_id == IpoIssue.id).where(IpoIssue.board == "mainboard", IpoIssue.id != issue.id,
                                                                                               IpoOutcome.gain_close_pct.is_not(None))
    for other, res in db.execute(q.limit(1500)):
        snap = store.latest_snapshot(db, other.id, final_only=True)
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
    return [r for _, r in out[:n]]


def detail(db: Session, issue_id: UUID, *, now: datetime | None = None) -> dict[str, Any] | None:
    now = now or datetime.now(timezone.utc)
    issue = db.get(IpoIssue, issue_id)
    if issue is None:
        return None
    doc = M.load()
    card = _issue_card(db, issue, doc, now)
    card["verdict"] = verdict_for(db, issue, doc, now=now) if issue.status not in {"drhp_filed"} else None
    snaps = list(db.scalars(select(IpoSubscriptionSnapshot).where(IpoSubscriptionSnapshot.issue_id == issue.id).order_by(IpoSubscriptionSnapshot.taken_at)))
    by_day: dict[str, IpoSubscriptionSnapshot] = {}
    for s in snaps:
        by_day[store.utc(s.taken_at).astimezone(IST).date().isoformat()] = s
    card["by_day"] = [{"day": d, **(_cats_view(s) or {})} for d, s in sorted(by_day.items())]
    card["timeline"] = [{"what": w, "date": d.isoformat()} for w, d in (("Bidding opens", issue.open_date), ("Bidding closes", issue.close_date), ("Listing", issue.listing_date)) if d]
    docs = list(db.scalars(select(IpoDocument).where(IpoDocument.issue_id == issue.id)))
    card["documents"] = [{"kind": d.kind, "url": d.url, "status": d.status, "pages": d.pages, "error": d.error} for d in docs]
    a = best_analysis(db, issue.id)
    if a:
        d_, an = a
        card["analysis"] = {"document_kind": d_.kind, "built_at": an.built_at.isoformat(), "ai_model": an.ai_model, "flags": an.flags, "facts": an.facts,
                            "sections": an.sections,
                            "key_points": [{"id": q["id"], "question": q["q"], **an.answers[q["id"]]} for q in reader.QUESTIONS
                                           if q["id"] in an.answers and an.answers[q["id"]].get("verified")]}
        drhp = next((x for x in docs if x.kind == "drhp"), None)
        if d_.kind != "drhp" and drhp is not None:
            old = db.scalar(select(IpoDocumentAnalysis).where(IpoDocumentAnalysis.document_id == drhp.id).order_by(IpoDocumentAnalysis.built_at.desc()).limit(1))
            if old is not None:
                card["analysis"]["changes_from_draft"] = D.compare({"facts": old.facts, "answers": old.answers}, {"facts": an.facts, "answers": an.answers})
    else:
        card["analysis"] = None
    snap = store.latest_snapshot(db, issue.id, final_only=True) or store.latest_snapshot(db, issue.id)
    card["similar"] = similar(db, issue, issue_features(db, issue, snap)) if snap else []
    card["disclaimer"] = DISCLAIMER
    return card


def raw_dir() -> Path:
    from app.config import settings
    return Path(settings.ipo_raw_dir)


__all__ = ["refresh_calendar", "snapshot_open", "find_documents", "read_document", "read_pending_documents", "record_outcomes", "mark_listed", "dataset", "page", "detail",
           "NseBlocked"]
