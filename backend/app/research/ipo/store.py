"""Writing issues, bid snapshots and outcomes. Upserts never overwrite a known value with an unknown one, and every field written records where it came from."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ipo import IpoIssue, IpoSubscriptionSnapshot
from app.research.ipo import parse as P

IST = ZoneInfo("Asia/Kolkata")
_STATUS_ORDER = {"drhp_filed": 0, "upcoming": 1, "open": 2, "closed": 3, "listed": 4, "withdrawn": 4}
_FIELDS = ("symbol", "company_name", "series", "isin", "board", "open_date", "close_date", "listing_date", "price_low", "price_high", "issue_price", "lot_size",
           "issue_size_cr", "fresh_cr", "ofs_cr", "shares_offered", "anchor_cr")


def find_issue(db: Session, *, symbol: str | None, company_name: str) -> IpoIssue | None:
    if symbol:
        hit = db.scalar(select(IpoIssue).where(func.upper(IpoIssue.symbol) == symbol.upper()).order_by(IpoIssue.open_date.desc().nulls_last()).limit(1))
        if hit is not None:
            return hit
    key = P.slug(company_name)
    return db.scalar(select(IpoIssue).where(IpoIssue.issue_key == key).limit(1))


def find_issue_by_company(db: Session, company_name: str) -> IpoIssue | None:
    """An issue already stored under this company name: first by the NSE-style issue_key slug, then (for a row keyed by its NSE symbol instead of a slug) by
    comparing every SME-board row's own name slug. Used to match a BSE SME issue against one already stored from NSE, since BSE gives no NSE symbol to
    match on; a company never listed on NSE gets a new row instead."""
    key = P.slug(company_name)
    hit = db.scalar(select(IpoIssue).where(IpoIssue.issue_key == key).limit(1))
    if hit is not None:
        return hit
    for row in db.scalars(select(IpoIssue).where(IpoIssue.board == "sme")):
        if P.slug(row.company_name) == key:
            return row
    return None


def upsert_bse_issue(db: Session, fields: dict[str, Any], *, raw: dict[str, Any] | None = None, now: datetime | None = None) -> tuple[IpoIssue, bool]:
    """A BSE-sourced issue: matched by company name to a row already stored (from NSE or an earlier BSE read) so the same company is never stored twice; a
    row already known keeps its own values (BSE only fills a field that is still unknown, and never changes which exchange a matched row is marked as,
    since it may already be an NSE issue). A company not found anywhere is stored new, marked exchange='bse'. Returns (issue, created)."""
    now = now or datetime.now(timezone.utc)
    issue = find_issue_by_company(db, fields["company_name"])
    created = issue is None
    if issue is None:
        issue = IpoIssue(issue_key=P.slug(fields["company_name"]), company_name=fields["company_name"], status=fields.get("status") or "upcoming",
                         board=fields.get("board") or "sme", exchange="bse", sources={}, raw={}, created_at=now, updated_at=now)
        db.add(issue)
    sources = dict(issue.sources or {})
    for f in _FIELDS:
        if f == "company_name":
            continue
        v = fields.get(f)
        if v is None or getattr(issue, f) is not None:
            continue
        setattr(issue, f, v)
        sources[f] = {"source": "bse", "at": now.isoformat(timespec="seconds")}
    new_status = fields.get("status")
    if new_status and (created or _STATUS_ORDER.get(new_status, -1) >= _STATUS_ORDER.get(issue.status, -1)):
        issue.status = new_status
    issue.sources = sources
    if raw is not None:
        issue.raw = {**(issue.raw or {}), "bse": raw}
    issue.updated_at = now
    db.flush()
    return issue, created


def status_for(fields: dict[str, Any], listed_as: str, today: date) -> str:
    """listed_as: the list the row came from ('current', 'upcoming', 'past'). Dates decide between open and closed."""
    if listed_as == "past":
        return "listed" if fields.get("listing_date") and fields["listing_date"] <= today else "closed"
    if listed_as == "upcoming":
        return "upcoming"
    o, c = fields.get("open_date"), fields.get("close_date")
    if o and o > today:
        return "upcoming"
    if c and c < today:
        return "closed"
    return "open"


def upsert_issue(db: Session, fields: dict[str, Any], *, source: str, raw: dict[str, Any] | None = None, now: datetime | None = None) -> IpoIssue:
    now = now or datetime.now(timezone.utc)
    issue = find_issue(db, symbol=fields.get("symbol"), company_name=fields["company_name"])
    if issue is None:
        issue = IpoIssue(issue_key=fields.get("issue_key") or P.slug(fields["company_name"]), company_name=fields["company_name"], status=fields.get("status") or "upcoming",
                         board=fields.get("board") or "mainboard", sources={}, raw={}, created_at=now, updated_at=now)
        db.add(issue)
    sources = dict(issue.sources or {})
    for f in _FIELDS:
        v = fields.get(f)
        if v is None:
            continue
        if getattr(issue, f) != v:
            setattr(issue, f, v)
        sources[f] = {"source": source, "at": now.isoformat(timespec="seconds")}
    if fields.get("symbol") and issue.issue_key != fields["symbol"] and not db.scalar(select(IpoIssue.id).where(IpoIssue.issue_key == fields["symbol"], IpoIssue.id != issue.id)):
        issue.issue_key = fields["symbol"]
    new_status = fields.get("status")
    if new_status and (issue.status not in _STATUS_ORDER or _STATUS_ORDER[new_status] >= _STATUS_ORDER.get(issue.status, -1) or issue.status == "upcoming"):
        issue.status = new_status                    # status only moves forward (a cached older list never sends a listed issue back to 'open')
    issue.sources = sources
    if raw is not None:
        issue.raw = {**(issue.raw or {}), source: raw}
    issue.updated_at = now
    db.flush()
    return issue


def record_snapshot(db: Session, issue: IpoIssue, categories: dict[str, dict[str, Any]], *, source: str, taken_at: datetime, is_final: bool, raw: Any,
                    now: datetime | None = None) -> IpoSubscriptionSnapshot | None:
    """One reading of the category bids. A reading already stored for the same source and time is not stored twice."""
    now = now or datetime.now(timezone.utc)
    if taken_at.tzinfo is None:
        taken_at = taken_at.replace(tzinfo=IST)
    taken_at = taken_at.astimezone(timezone.utc)        # stored in UTC, so a database that drops the offset still reads it back right (see utc())
    exists = db.scalar(select(IpoSubscriptionSnapshot.id).where(IpoSubscriptionSnapshot.issue_id == issue.id, IpoSubscriptionSnapshot.source == source,
                                                                IpoSubscriptionSnapshot.taken_at == taken_at))
    if exists:
        return None
    snap = IpoSubscriptionSnapshot(issue_id=issue.id, taken_at=taken_at, source=source, is_final=is_final, categories=categories,
                                   raw=raw if isinstance(raw, dict) else {"rows": raw}, fetched_at=now)
    db.add(snap)
    db.flush()
    return snap


def latest_snapshot(db: Session, issue_id: Any, *, final_only: bool = False, before: datetime | None = None) -> IpoSubscriptionSnapshot | None:
    q = select(IpoSubscriptionSnapshot).where(IpoSubscriptionSnapshot.issue_id == issue_id)
    if final_only:
        q = q.where(IpoSubscriptionSnapshot.is_final.is_(True))
    if before is not None:
        q = q.where(IpoSubscriptionSnapshot.taken_at <= before)
    return db.scalar(q.order_by(IpoSubscriptionSnapshot.taken_at.desc()).limit(1))


def utc(value: datetime) -> datetime:
    """A stored time as an aware UTC time (SQLite hands back times without their offset; they were stored in UTC)."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def money(v: Decimal | None) -> str | None:
    return None if v is None else format(v.normalize(), "f")
