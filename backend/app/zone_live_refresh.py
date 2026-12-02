"""Keeps the zone board live: during the NSE session, once a minute, fetch the newest COMPLETED 1-minute candles for the stocks the board can show, then rebuild the board cache so a request never waits.

Read-only Dhan market-data calls through the same sync path as the nightly completion (rate-limit retries and pauses included); no order endpoint is touched. The Dhan adapter drops candles that are
still forming, and storage ignores duplicates, so a bar is stored once, complete. A failing stock is logged and skipped; the board's own freshness checks then hide it with a stated reason.
After the close the existing completion pass still fills any hole."""
from __future__ import annotations

import asyncio
import logging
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
CYCLE_SECONDS = 60
WORKERS = 4
OVERLAP_MINUTES = 12                               # each pass re-asks the last few minutes, so a missed pass or a short outage heals itself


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


def board_instruments(db: Session) -> list[UUID]:
    """The stocks worth refreshing: every stock the board has seen in its recent window, shown or hidden (a hidden one may come back). New listings join after the next nightly pass."""
    from app.services import zone_board as zb
    b = zb.get_board(db)
    symbols = {s for s in b["stocks"]} | {h["symbol"] for h in b["hidden"]}
    if not symbols:
        return []
    return list(db.scalars(select(Instrument.id).where(Instrument.symbol.in_(symbols), Instrument.instrument_kind == "stock")))


def _chunk(ids: list[UUID], parts: int) -> list[list[UUID]]:
    return [ids[i::parts] for i in range(parts) if ids[i::parts]]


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
            reason = history_backfill._sync(md, db, user, provider, instrument, start, end, "1m", 500)
            if reason:
                failed += 1
                logger.warning("zone_live_failed symbol=%s reason=%s", instrument.symbol, reason[:100])
            else:
                done += 1
    return {"done": done, "failed": failed}


def run_cycle(now: datetime | None = None, first_of_day: bool = False) -> dict[str, Any] | None:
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
        ids = board_instruments(db)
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
    while True:
        wait = 30.0
        try:
            now = datetime.now(timezone.utc)
            if in_session(now):
                today = now.astimezone(IST).date()
                t0 = _time.monotonic()
                result = await asyncio.to_thread(run_cycle, now, first_done != today)
                if result is not None:
                    first_done = today
                    logger.warning("zone_live_cycle %s", result)
                wait = max(5.0, CYCLE_SECONDS - (_time.monotonic() - t0))
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - retried at the next pass; the board shows its own freshness state meanwhile
            logger.warning("zone_live_error error_class=%s", type(error).__name__)
        await asyncio.sleep(wait)
