"""Scheduled derivatives ingestion (on by default since 15 Dec; turn off with DERIVATIVES_SCHEDULER_ENABLED / DERIVATIVES_CHAIN_POLL_ENABLED / DERIVATIVES_FUTURES_OI_POLL_ENABLED = false).

- master_refresh_loop: once a day at the configured IST hour, refresh the Dhan instrument master (new/changed/expired/removed contracts are detected, old specs preserved).
- chain_polling_loop: during market hours, snapshot option chains in PRIORITY order (active strategies' underlyings, then the zone board's F&O stocks, then the rest),
  bounded per cycle so the 3-second provider limit is respected. It never claims full coverage: it only polls what the cycle budget allows.
- futures_oi_polling_loop: during market hours, fetch today's 1-minute candles with open interest for the near-month future of the zone board's F&O stocks, so the
  chart's intraday OI build-up and the radar's OI spoke have data. Bounded per cycle; stored candles are never duplicated.
Both reuse the shared job engine, so every run is visible, resumable and cancellable from the API.
"""
import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.models import BrokerCredential
from app.models.derivatives import DerivativeContract
from app.services import derivatives_ingest as di

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


def _user_id():
    with Session(engine) as db:
        cred = db.scalar(select(BrokerCredential).where(BrokerCredential.broker == "dhan"))
        return cred.user_id if cred else None


def _run(kind: str, tasks: list[di.TaskSpec], params: dict, user_id) -> str:
    sf = lambda: Session(engine)  # noqa: E731
    with sf() as db:
        job = di.create_job(db, kind, params, tasks, priority=20, user_id=user_id)
        job_id = job.id
    status = di.run_job(sf, job_id, di.RenewingClient(sf, user_id), sleep=__import__("time").sleep)
    with sf() as db:
        di.refresh_coverage(db)
    return status


def master_refresh_once() -> str | None:
    uid = _user_id()
    if uid is None:
        return None
    return _run("master_refresh", [di.TaskSpec(f"master:{datetime.now(timezone.utc):%Y%m%d%H%M}", "master_refresh", {})], {"scheduled": True}, uid)


def _in_market_hours(now: datetime) -> bool:
    from app.config import NSE_NON_TRADING_DATES
    return now.weekday() < 5 and now.date() not in NSE_NON_TRADING_DATES and time(9, 15) <= now.time() <= time(15, 30)


def board_fno_underlyings(db: Session) -> list[str]:
    """The zone board's F&O stocks, most relevant first: stocks with a live zone (either side, ranked as the board ranks them), then the biggest movers.
    Empty when the board has not been built; errors are logged and give an empty list, so polling falls back to its usual order."""
    try:
        from app.services import zone_board as zb
        b = zb.get_board(db)
    except Exception:  # noqa: BLE001
        logger.warning("zone board unavailable for derivatives priority", exc_info=True)
        return []
    out: list[str] = []
    ranked = [zb.rank(b, d, "fno", set()) for d in ("bullish", "bearish")]
    for i in range(max((len(r) for r in ranked), default=0)):
        for r in ranked:
            if i < len(r) and r[i]["symbol"] not in out:
                out.append(r[i]["symbol"])
    movers = sorted((s for s in b["stocks"].values() if s.get("fno") and s.get("change_pct") is not None), key=lambda s: -abs(s["change_pct"]))
    out += [s["symbol"] for s in movers if s["symbol"] not in out]
    return out


def _priority(db: Session) -> list[str]:
    out = list(di.strategy_underlyings(db))
    out += [s for s in board_fno_underlyings(db) if s not in out]
    return out


def chain_cycle_once() -> str | None:
    """One bounded polling cycle. Returns the job status, or None when Dhan is not connected, the market is closed or nothing is eligible."""
    now = datetime.now(IST)
    if not _in_market_hours(now):
        return None
    uid = _user_id()
    if uid is None:
        return None
    with Session(engine) as db:
        tasks = di.plan_chains(db, priority_underlyings=_priority(db), expiry_count=1, limit=settings.derivatives_chain_poll_max_underlyings, not_before=now.date())
    if not tasks:
        return None
    return _run("chains_poll", tasks, {"scheduled": True, "max_underlyings": settings.derivatives_chain_poll_max_underlyings}, uid)


def plan_futures_oi_today(db: Session, symbols: list[str], now: datetime, limit: int) -> list[di.TaskSpec]:
    """One task per stock: today's 1-minute candles (with OI) of its nearest unexpired stock future, from the open to now. The key carries the minute,
    so each cycle is a new task; storage skips candles already stored."""
    local = now.astimezone(IST)
    start = datetime.combine(local.date(), time(9, 15), tzinfo=IST)
    end = local + timedelta(minutes=1)
    tasks: list[di.TaskSpec] = []
    for sym in symbols:
        if len(tasks) >= limit:
            break
        c = db.scalar(select(DerivativeContract).where(DerivativeContract.instrument_type == "FUTSTK", DerivativeContract.underlying_symbol == sym.upper(),
                                                       DerivativeContract.status == "active", DerivativeContract.valid_to.is_(None), DerivativeContract.expiry >= start)
                      .order_by(DerivativeContract.expiry).limit(1))
        if c is None:
            continue
        tasks.append(di.TaskSpec(f"fut1m:{c.id}:live:{local:%Y%m%d%H%M}", "futures_intraday", {"contract_id": str(c.id), "start": start.isoformat(), "end": end.isoformat()}))
    return tasks


def futures_oi_cycle_once() -> str | None:
    """One bounded cycle of intraday futures OI for the board's F&O stocks. None when the market is closed, Dhan is not connected or nothing is eligible."""
    now = datetime.now(IST)
    if not _in_market_hours(now):
        return None
    uid = _user_id()
    if uid is None:
        return None
    with Session(engine) as db:
        tasks = plan_futures_oi_today(db, _priority(db), now, settings.derivatives_futures_oi_poll_max_underlyings)
    if not tasks:
        return None
    return _run("futures_oi_poll", tasks, {"scheduled": True, "max_underlyings": settings.derivatives_futures_oi_poll_max_underlyings}, uid)


async def master_refresh_loop() -> None:
    last_day = None
    while True:
        now = datetime.now(IST)
        if now.hour >= settings.derivatives_master_refresh_hour_ist and last_day != now.date():
            try:
                logger.warning("derivatives master refresh: %s", await asyncio.to_thread(master_refresh_once))
                last_day = now.date()
            except Exception:  # noqa: BLE001
                logger.exception("derivatives master refresh failed; will retry next cycle")
        await asyncio.sleep(1800)


async def chain_polling_loop() -> None:
    while True:
        try:
            status = await asyncio.to_thread(chain_cycle_once)
            if status:
                logger.warning("derivatives chain polling cycle: %s", status)
        except Exception:  # noqa: BLE001
            logger.exception("derivatives chain polling cycle failed")
        await asyncio.sleep(settings.derivatives_chain_poll_interval_seconds)


async def futures_oi_polling_loop() -> None:
    while True:
        try:
            status = await asyncio.to_thread(futures_oi_cycle_once)
            if status:
                logger.warning("derivatives futures OI cycle: %s", status)
        except Exception:  # noqa: BLE001
            logger.exception("derivatives futures OI cycle failed")
        await asyncio.sleep(settings.derivatives_futures_oi_poll_interval_seconds)
