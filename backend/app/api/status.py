"""Public data-health status for an outside uptime check (no login).

Scope (added 11 Dec 2026 for the hourly uptime check): feed state, last tick time, last scan time and the scan's skipped count, so an hourly market-hours
check can test data health without signing in. It exposes NO secrets, keys, tokens, user ids, holdings, balances, orders, positions or
strategy names: only times, states and counts. Read-only, cached for a short time so repeated hits cannot load the database.
"""
from __future__ import annotations

import threading
import time as time_module
from datetime import datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Response
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db import engine

router = APIRouter(tags=["status"])

IST = ZoneInfo("Asia/Kolkata")
CACHE_SECONDS = 30
# liquid NSE stocks whose newest stored 1-minute bar stands for "is minute data still arriving" (an index lookup each, never a table scan)
REFERENCE_SYMBOLS = ("RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS")
SESSION_OPEN, SESSION_CLOSE = time(9, 15), time(15, 30)
TICK_STALE_SECONDS = 300        # during the session, minute data older than this is reported stale
SCAN_STALE_SECONDS = 3900       # scans run at least hourly during the session (45/60-minute cadence) plus a margin

_cache: dict[str, Any] = {"at": 0.0, "body": None}
_cache_lock = threading.Lock()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


def _age_seconds(value: datetime | None, now: datetime) -> int | None:
    if value is None:
        return None
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return max(0, int((now - value).total_seconds()))


def nse_session_state(now: datetime) -> str:
    """open | closed | unknown (a year whose NSE holiday calendar is not configured)."""
    from app.services.trading_calendar import TRADING, UNKNOWN, classify_day

    local = now.astimezone(IST)
    kind = classify_day(local.date(), "equity_in")
    if kind == UNKNOWN:
        return "unknown"
    if kind != TRADING:
        return "closed"
    return "open" if SESSION_OPEN <= local.time() < SESSION_CLOSE else "closed"


def _live_feed() -> dict[str, Any]:
    """The in-process Dhan browser feed. It only connects while someone has Market watch open, so "idle" is normal with no viewer."""
    try:
        from app.api.market_data import dhan_live_feed_hub

        h = dhan_live_feed_hub.health("ticker")
        return {"state": h.get("stream_state"), "is_live": bool(h.get("is_live")), "last_tick_at": h.get("last_successful_packet_at")}
    except Exception:  # noqa: BLE001 - status never fails because of the feed
        return {"state": "unknown", "is_live": False, "last_tick_at": None}


def _stored_minute_data(db: Session, now: datetime) -> dict[str, Any]:
    from app.models import Instrument, MarketBar

    ids = list(db.scalars(select(Instrument.id).where(Instrument.symbol.in_(REFERENCE_SYMBOLS), Instrument.venue.in_(("NSE", "XNSE")),
                                                      Instrument.is_synthetic.is_(False))))
    newest: datetime | None = None
    for iid in ids:
        ts = db.scalar(select(func.max(MarketBar.timestamp)).where(MarketBar.instrument_id == iid, MarketBar.interval == "1m",
                                                                   MarketBar.is_synthetic.is_(False)))
        if ts is not None:
            ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
            newest = ts if newest is None or ts > newest else newest
    return {"last_1m_bar_at": _iso(newest), "age_seconds": _age_seconds(newest, now), "basis": "newest stored 1-minute bar of " + ", ".join(REFERENCE_SYMBOLS)}


def _latest_scan(db: Session, now: datetime) -> dict[str, Any] | None:
    from app.api.signals_lab import SCAN_DATA_SKIP_REASONS
    from app.models.jobs import ScanRun
    from app.models.strategies import ScanRejection

    newest = db.scalar(select(ScanRun).order_by(ScanRun.started_at.desc()).limit(1))
    if newest is None:
        return None
    group = list(db.scalars(select(ScanRun).where(ScanRun.scan_run_id == newest.scan_run_id)))
    instruments: set[str] = set()
    for r in group:
        instruments.update(str(i) for i in (r.instrument_ids or []))
    skipped = db.execute(select(ScanRejection.reason_code, ScanRejection.instrument_id).where(
        ScanRejection.scan_run_id == newest.scan_run_id, ScanRejection.reason_code.in_(SCAN_DATA_SKIP_REASONS)).distinct()).all()
    by_reason: dict[str, int] = {}
    for code, _ in skipped:
        by_reason[code] = by_reason.get(code, 0) + 1
    statuses = {r.status for r in group}
    finished = max((r.finished_at for r in group if r.finished_at), default=None)
    return {
        "started_at": _iso(newest.started_at),
        "finished_at": _iso(finished),
        "age_seconds": _age_seconds(newest.started_at, now),
        "status": "running" if "running" in statuses else "failed" if "failed" in statuses else "succeeded",
        "instruments_scanned": len(instruments),
        "skipped_for_data": len({iid for _, iid in skipped}),
        "skipped_by_reason": by_reason,
    }


def build_status(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    session = nse_session_state(now)
    body: dict[str, Any] = {"generated_at": now.isoformat(), "nse_session": session, "live_feed": _live_feed()}
    try:
        with Session(engine) as db:
            body["database"] = "available"
            body["minute_data"] = _stored_minute_data(db, now)
            body["latest_scan"] = _latest_scan(db, now)
    except SQLAlchemyError:
        body["database"] = "unavailable"
        body["minute_data"] = None
        body["latest_scan"] = None
    problems: list[str] = []
    if body["database"] != "available":
        problems.append("database unavailable")
    if session == "open":
        age = (body["minute_data"] or {}).get("age_seconds")
        if age is None or age > TICK_STALE_SECONDS:
            problems.append("minute data is stale" if age is not None else "no minute data stored")
        scan = body["latest_scan"]
        if scan is None or (scan["age_seconds"] or 0) > SCAN_STALE_SECONDS:
            problems.append("no scan in the last hour")
        elif scan["status"] == "failed":
            problems.append("latest scan failed")
    body["problems"] = problems
    body["ok"] = not problems
    return body


@router.get("/status")
def public_status(response: Response) -> dict[str, Any]:
    """Public, no login. Times, states and counts only (see the module docstring for what is never exposed)."""
    response.headers["Cache-Control"] = f"public, max-age={CACHE_SECONDS}"
    with _cache_lock:
        if _cache["body"] is not None and time_module.monotonic() - _cache["at"] < CACHE_SECONDS:
            return _cache["body"]
    body = build_status()
    with _cache_lock:
        _cache["at"], _cache["body"] = time_module.monotonic(), body
    return body
