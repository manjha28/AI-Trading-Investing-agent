"""Keeps the zone board live: during the NSE session, once a minute, fetch the newest COMPLETED 1-minute candles for the stocks the board can show, then rebuild the board cache so a request never waits.

Read-only Dhan market-data calls through the same sync path as the nightly completion (rate-limit retries and pauses included); no order endpoint is touched. The Dhan adapter drops candles that are
still forming, and storage ignores duplicates, so a bar is stored once, complete. A failing stock is logged and skipped; the board's own freshness checks then hide it with a stated reason.
After the close the existing completion pass still fills any hole."""
from __future__ import annotations

import asyncio
import logging
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import NSE_NON_TRADING_DATES
from app.models import BrokerCredential, Instrument, User, UserMarketDataSettings

logger = logging.getLogger("zone_live_refresh")
IST = ZoneInfo("Asia/Kolkata")
OPEN, CLOSE_PLUS = time(9, 15), time(15, 36)       # the last pass runs a few minutes after the close so the final candles are stored
CYCLE_MINUTES = 2                                  # shown stocks every 2 minutes (the Flow replay is 1-minute). A pass per minute over every stock exceeded Dhan's data limits (about 5 requests a second, 100,000 a day)
HIDDEN_EVERY = 3                                   # stocks the board currently hides are refreshed on every third pass
CYCLE_DELAY_SECONDS = 15                           # after the boundary, so the last minute of the candle is complete at the provider
MIN_REQUEST_GAP = 0.28                             # at most about 3.5 requests a second across all workers
WORKERS = 4
OVERLAP_MINUTES = 12                               # each pass re-asks the last few minutes, so a missed pass or a short outage heals itself


_gate = threading.Lock()
_next_slot = 0.0


def _pace() -> None:
    """Spaces provider calls across all workers so a pass stays under Dhan's rate limit instead of tripping it and pausing everything."""
    global _next_slot
    with _gate:
        now = _time.monotonic()
        at = max(now, _next_slot)
        _next_slot = at + MIN_REQUEST_GAP
    if at > now:
        _time.sleep(at - now)


def seconds_to_next_pass(now: datetime) -> float:
    """Seconds until CYCLE_DELAY_SECONDS after the next 5-minute boundary."""
    local = now.astimezone(IST)
    into = (local.minute % CYCLE_MINUTES) * 60 + local.second + local.microsecond / 1e6
    return max(5.0, CYCLE_MINUTES * 60 - into + CYCLE_DELAY_SECONDS)


def in_session(now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.weekday() < 5 and local.date() not in NSE_NON_TRADING_DATES and OPEN < local.time() <= CLOSE_PLUS


def window(now: datetime, first_of_day: bool) -> tuple[datetime, datetime]:
    local = now.astimezone(IST)
    open_at = datetime.combine(local.date(), OPEN, tzinfo=IST)
    start = open_at if first_of_day else max(open_at, local - timedelta(minutes=OVERLAP_MINUTES))
    return start.astimezone(timezone.utc), now


def _dhan_user(db: Session) -> User | None:
    return db.scalar(select(User).join(UserMarketDataSettings, UserMarketDataSettings.user_id == User.id).join(BrokerCredential, BrokerCredential.user_id == User.id)
                     .where(User.email_verified.is_(True), UserMarketDataSettings.selected_provider == "dhan", BrokerCredential.broker == "dhan").order_by(User.created_at).limit(1))


def board_instruments(db: Session, include_hidden: bool = True) -> list[UUID]:
    """The stocks worth refreshing: every stock the board has seen in its recent window, shown or hidden (a hidden one may come back). New listings join after the next nightly pass."""
    from app.services import zone_board as zb
    b = zb.get_board(db)
    symbols = {s for s in b["stocks"]} | ({h["symbol"] for h in b["hidden"]} if include_hidden else set())
    if not symbols:
        return []
    rows = db.execute(select(Instrument.id, Instrument.symbol).where(Instrument.symbol.in_(symbols), Instrument.instrument_kind == "stock")).all()
    shown = set(b["stocks"])
    return [r.id for r in sorted(rows, key=lambda r: (r.symbol not in shown, r.symbol))]       # shown stocks first, so a slow pass still refreshes what is on screen


def _chunk(ids: list[UUID], parts: int) -> list[list[UUID]]:
    return [ids[i::parts] for i in range(parts) if ids[i::parts]]      # round-robin keeps the shown stocks at the front of every worker's list


def refresh_chunk(user_id: UUID, ids: list[UUID], start: datetime, end: datetime) -> dict[str, int]:
    from app.api import market_data as md
    from app.db import engine
    from app.services import history_backfill
    done = failed = 0
    with Session(engine) as db:
        user = db.get(User, user_id)
        if user is None:
            return {"done": 0, "failed": len(ids)}
        provider = md.market_data_provider_for_user(db, user_id)
        for iid in ids:
            instrument = db.get(Instrument, iid)
            if instrument is None:
                continue
            _pace()
            asked_until = max(start + timedelta(minutes=1), datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=2))   # fresh per call, padded: Dhan can return a candle stamped at the window end, which the strict range check rejects as out of range and counts toward the circuit breaker. Unfinished candles are still dropped by the completeness filter
            reason = history_backfill._sync(md, db, user, provider, instrument, start, asked_until, "1m", 500)
            if reason:
                failed += 1
                logger.warning("zone_live_failed symbol=%s reason=%s", instrument.symbol, reason[:100])
            else:
                done += 1
    return {"done": done, "failed": failed}


def run_cycle(now: datetime | None = None, first_of_day: bool = False, include_hidden: bool = True) -> dict[str, Any] | None:
    """One pass. None when no Dhan data user exists. Rebuilds the board cache at the end so the next request is instant."""
    from app.db import engine
    from app.services import zone_board as zb
    now = now or datetime.now(timezone.utc)
    t0 = _time.monotonic()
    with Session(engine) as db:
        user = _dhan_user(db)
        if user is None:
            return None
        user_id = user.id
        ids = board_instruments(db, include_hidden)
    start, end = window(now, first_of_day)
    totals = {"done": 0, "failed": 0}
    if ids:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for r in pool.map(lambda part: refresh_chunk(user_id, part, start, end), _chunk(ids, WORKERS)):
                totals["done"] += r["done"]
                totals["failed"] += r["failed"]
    fetched = _time.monotonic() - t0
    zb.clear_cache()
    with Session(engine) as db:
        zb.get_board(db)
    return {"instruments": len(ids), **totals, "fetch_seconds": round(fetched, 1), "total_seconds": round(_time.monotonic() - t0, 1)}


async def zone_live_refresh_loop() -> None:
    first_done: date | None = None
    passes = 0
    while True:
        wait = 30.0
        try:
            now = datetime.now(timezone.utc)
            if in_session(now):
                today = now.astimezone(IST).date()
                result = await asyncio.to_thread(run_cycle, now, first_done != today, first_done != today or passes % HIDDEN_EVERY == 0)
                passes += 1
                if result is not None:
                    first_done = today
                    logger.warning("zone_live_cycle %s", result)
                wait = seconds_to_next_pass(datetime.now(timezone.utc))
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - retried at the next pass; the board shows its own freshness state meanwhile
            logger.warning("zone_live_error error_class=%s", type(error).__name__)
        await asyncio.sleep(wait)
