"""The IPO watch loop (IPO_WATCH_ENABLED and IPO_NSE_ENABLED): a reading of the category bids every 30 minutes from 9:30 to 17:45 IST on bidding days, and once each
evening (after 20:00 IST) the calendar, recent listings, new drafts, documents, closing bids, listing outcomes, our verdict record, the gain to the last close and the ML GMP forward test. Every 3 hours on any day (and soon after a restart) the issue pages of
open and upcoming issues: bid lot, issue size, offer documents and NSE's latest category bids, so a weekend or a restart never leaves the open issues empty; then
their offer documents in order (open issues, just-closed, upcoming; a failed read is tried again after 12 hours), and only then a few unread drafts (DRHPs). Leader-only (one replica), polite to NSE, and it never stops the app."""
from __future__ import annotations

import asyncio
import logging
import time as _time
from datetime import datetime, time, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.models import User
from app.research.ipo import forward as FWD, history, service as SV, sources as S, track as TRK
from app.services.nse_data import NseBlocked

logger = logging.getLogger(__name__)
_state: dict[str, Any] = {"started": False, "last_snapshot": 0.0, "last_calendar": 0.0, "last_details": None, "evening_done": None, "drafts_day": None}
DETAILS_EVERY = 3 * 3600          # the issue pages of open and upcoming issues (lot, size, offer documents, latest bids), on any day and right after a restart
LIVE_DOCS_EACH_CHECK = 6          # offer documents of open, then just-closed, then upcoming issues, read at each check before any draft
DRAFTS_EACH_CHECK = 2             # unread drafts (DRHPs) read at each 3-hourly check, newest filing first, after the open issues' documents
DRAFTS_EACH_EVENING = 4
REBUILD_EACH_EVENING = 150        # past listings given a rebuilt verdict record each evening, newest first, until all have one


def _owner_id(db: Any) -> Any:
    return db.scalar(select(User.id).where(User.email_verified.is_(True)).order_by(User.created_at).limit(1))


def tick(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    local = SV.now_ist(now)
    out: dict[str, Any] = {}
    weekday = local.weekday() < 5
    with Session(engine) as db:
        if not _state["started"]:
            out["requeued"] = SV.requeue_interrupted_reads(db)     # reads cut off by a restart go back in the queue at once
            _state["started"] = True
        c = S.client(budget=200)
        try:
            if weekday and time(9, 30) <= local.time() <= time(17, 45) and _time.monotonic() - _state["last_snapshot"] >= 29 * 60:
                if _time.monotonic() - _state["last_calendar"] >= 2 * 3600:
                    out["calendar"] = SV.refresh_calendar(db, c, now=now)
                    _state["last_calendar"] = _time.monotonic()
                out["bids"] = SV.snapshot_open(db, c, now=now)
                _state["last_snapshot"] = _time.monotonic()
            if _state["last_details"] is None or _time.monotonic() - _state["last_details"] >= DETAILS_EVERY:
                try:                                                  # NSE turning the pages away never stops the reading of documents already kept
                    if "calendar" not in out:
                        out["calendar"] = SV.refresh_calendar(db, c, now=now)
                    out["details"] = SV.refresh_open_details(db, c, now=now)
                except NseBlocked as exc:
                    db.rollback()
                    out["details_stopped"] = str(exc)[:160]
                out["documents"] = SV.read_pending_documents(db, c, limit=LIVE_DOCS_EACH_CHECK, now=now, open_only=True)
                if _state.get("drafts_day") != local.date():          # once a day (and right after a restart): NSE's offer-document list
                    out["drafts"] = history.refresh_drafts(db, c, now=now)
                    _state["drafts_day"] = local.date()
                out["drafts_read"] = history.read_drafts(db, c, limit=DRAFTS_EACH_CHECK, now=now)
                _state["last_details"] = _time.monotonic()
            if local.time() >= time(20, 0) and _state["evening_done"] != local.date():
                out["calendar"] = SV.refresh_calendar(db, c, now=now)
                if _state.get("drafts_day") != local.date():
                    out["drafts"] = history.refresh_drafts(db, c, now=now)
                    _state["drafts_day"] = local.date()
                try:                                                  # recent listings first, so they are marked listed and their listing prices stored
                    out["recent_listings"] = history.refresh_recent_listings(db, c, now=now)
                except NseBlocked:
                    raise
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    out["recent_listings_failed"] = type(exc).__name__
                out["listed"] = SV.mark_listed(db, now=now)
                out["closing_bids"] = SV.snapshot_open(db, c, now=now)
                out["details"] = SV.refresh_open_details(db, c, now=now)
                out["documents"] = SV.read_pending_documents(db, c, limit=LIVE_DOCS_EACH_CHECK, now=now)
                out["drafts_read"] = history.read_drafts(db, c, limit=DRAFTS_EACH_EVENING, now=now)
                owner = _owner_id(db)
                if owner is not None:
                    out["outcomes"] = SV.record_outcomes(db, owner, now=now, nse=c)
                try:                                                  # the gain to the last close, on its own so a verdict failure never leaves it empty
                    out["last_close"] = TRK.refresh_last_close(db, c, now=now)
                except NseBlocked:
                    raise
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    out["last_close_failed"] = type(exc).__name__
                try:                                                  # our verdicts kept before listing and scored after
                    out["verdicts"] = {"kept": TRK.record(db, now=now), "rebuilt": TRK.rebuild(db, now=now, limit=REBUILD_EACH_EVENING),
                                       "scored": TRK.score(db, now=now)}
                except NseBlocked:
                    raise
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    out["verdicts_failed"] = type(exc).__name__
                try:                                                  # the ML GMP forward test, after the outcomes; a failure here never repeats the evening
                    out["ml_gmp"] = {"scored": FWD.score(db, now=now), "made": FWD.record(db, now=now)}
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    out["ml_gmp_failed"] = type(exc).__name__
                _state["evening_done"] = local.date()
        except NseBlocked as exc:
            out["stopped"] = str(exc)[:160]
        finally:
            c.close()
    return out


async def ipo_watch_loop() -> None:
    await asyncio.sleep(90)
    while True:
        if settings.ipo_nse_enabled:
            try:
                summary = await asyncio.to_thread(tick)
                if summary:
                    logger.info("ipo_watch %s", summary)
            except Exception as exc:  # noqa: BLE001 - the loop must survive any single failure
                logger.warning("ipo_watch_failed error_class=%s", type(exc).__name__)
        await asyncio.sleep(300)
