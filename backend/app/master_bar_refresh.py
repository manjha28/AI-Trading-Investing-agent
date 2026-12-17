"""Keep real 1-minute bars fresh for the whole Market watch master list while the market is open.

Dhan data calls are paced at one per second, so each pass (every minute) spends a time budget on the STALEST symbols first and the next pass
continues: with ~340 symbols every one is refreshed roughly every 7 minutes. Consumers (the scanner, whole-list forward tests) read the stored bars
and their own freshness gates decide what is current enough; live orders additionally require data fresher than that, so they stay blocked on
anything the rotation has not reached recently. Runs for every user with Dhan as their data source (18 Dec: before, only for users with a whole-list
forward test or strategy, so most stocks had no 1-minute data at all). After the close, one more rotation fills each stock up to the session's last minute,
then stops until the next session.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.models import BrokerCredential, Strategy, StrategyVersion, User, UserMarketDataSettings
from app.models.forward_live import ForwardTest
from app.services import forward_test as fts
from app.services import lab

logger = logging.getLogger("master_bar_refresh")
IST = ZoneInfo("Asia/Kolkata")
SESSION_LAST_MINUTE = (15, 29)            # the 1-minute candle that starts at 15:29 IST is the session's last
AFTER_CLOSE_EVERY = timedelta(minutes=5)  # after the close a pass runs at most this often
AFTER_CLOSE_BUDGET_SECONDS = 240         # each after-close pass may spend this long (Dhan is paced at about one call a second)
AFTER_CLOSE_TRIES = 3                     # a stock with no trade in the last minutes keeps its gap after this many tries per session
_after_close: dict = {"last": None, "tries": {}}


def _strategy_uses_master(definition: dict | None) -> bool:
    d = definition or {}
    universe = d.get("universe") or []
    return lab.MASTER_TOKEN in universe or (not universe and str(((d.get("source") or {}).get("provenance") or {}).get("starter_key", "")).startswith("reg_"))


def users_needing_master(db: Session) -> list[User]:
    wanted: set = set()
    for ft in db.scalars(select(ForwardTest).where(ForwardTest.status == "active")):
        if fts.uses_master(ft):
            wanted.add(ft.user_id)
    for strategy in db.scalars(select(Strategy).where(Strategy.status == "active")):
        version = db.scalar(select(StrategyVersion).where(StrategyVersion.strategy_id == strategy.id, StrategyVersion.version == strategy.current_version))
        if version is not None and _strategy_uses_master(version.definition):
            wanted.add(strategy.user_id)
    if not wanted:
        return []
    return list(db.scalars(select(User).join(UserMarketDataSettings, UserMarketDataSettings.user_id == User.id).join(BrokerCredential, BrokerCredential.user_id == User.id).where(
        User.id.in_(wanted), User.email_verified.is_(True), UserMarketDataSettings.selected_provider == "dhan", BrokerCredential.broker == "dhan")))


def dhan_users(db: Session) -> list[User]:
    """Every verified user whose market data comes from Dhan: their whole Market watch list gets 1-minute data every session."""
    return list(db.scalars(select(User).join(UserMarketDataSettings, UserMarketDataSettings.user_id == User.id).join(BrokerCredential, BrokerCredential.user_id == User.id).where(
        User.email_verified.is_(True), UserMarketDataSettings.selected_provider == "dhan", BrokerCredential.broker == "dhan")))


def _missing_session_end(db: Session, instruments: list, now: datetime) -> list:
    """After the close: the stocks whose stored 1-minute data stops before the last minute of the latest completed session."""
    from app.api import market_data as md

    lasts = fts.last_bar_times(db, [i.id for i in instruments])
    out = []
    for inst in instruments:
        session = md._expected_market_session_date(inst, now)
        end = datetime.combine(session, time(SESSION_LAST_MINUTE[0], SESSION_LAST_MINUTE[1]), tzinfo=IST)
        last = lasts.get(inst.id)
        if (last is None or last < end) and _after_close["tries"].get((inst.id, session), 0) < AFTER_CLOSE_TRIES:
            out.append(inst)
    return out


def run_pass(now: datetime | None = None, *, budget_seconds: float | None = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    live = fts.session_open(now)
    if not live:
        if _after_close["last"] is not None and now - _after_close["last"] < AFTER_CLOSE_EVERY:
            return {"users": 0, "refreshed": 0, "errors": 0}
        _after_close["last"] = now
        if len(_after_close["tries"]) > 20000:
            _after_close["tries"].clear()
    budget = budget_seconds if budget_seconds is not None else float(settings.master_bar_refresh_budget_seconds)
    refreshed = errors = users = 0
    with Session(engine) as db:
        for user in dhan_users(db):
            instruments = lab.master_instruments(db, user.id, limit=None)
            if not live:
                instruments = _missing_session_end(db, instruments, now)      # after the close: only what still lacks the end of the session
            else:
                from app import zone_live_refresh as zl
                covered = zl.covered_ids(now)
                instruments = [i for i in instruments if i.id not in covered]  # the zone board's loop refreshes its live-zone stocks every pass: spend the shared Dhan rate on the rest
            if not instruments:
                continue
            users += 1
            result = fts.refresh_bars(db, user, instruments, now, max_seconds=budget if live else AFTER_CLOSE_BUDGET_SECONDS)
            if not live:
                from app.api import market_data as md
                for inst in instruments:
                    if inst.id in result:                                   # only stocks actually tried count toward the limit
                        key = (inst.id, md._expected_market_session_date(inst, now))
                        _after_close["tries"][key] = _after_close["tries"].get(key, 0) + 1
            refreshed += sum(1 for v in result.values() if v is None)
            errors += sum(1 for v in result.values() if v is not None)
    if not live and (refreshed or _after_close.get("board_at") is None):
        _after_close["board_at"] = now
        _rebuild_zone_board(now)                                            # the live zone loop stops at the close: show the session with its filled minutes now, not at tomorrow's open
    return {"users": users, "refreshed": refreshed, "errors": errors}


def _rebuild_zone_board(now: datetime) -> None:
    """After the close, once a top-up stored candles: build and store the zone board again, so the board the pages read covers the whole session. Errors are logged, never raised."""
    from app.services import zone_board as zb
    try:
        with Session(engine) as db:
            zb.refresh_now(db, now)
    except Exception:  # noqa: BLE001 - the stored board stays as it was; the next top-up or the next session tries again
        logger.warning("zone_board_rebuild_after_close_failed", exc_info=True)


async def master_bar_refresh_loop() -> None:
    while True:
        try:
            if settings.master_bar_refresh_enabled:
                await asyncio.to_thread(run_pass)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("master_bar_refresh_failed")
        await asyncio.sleep(10)
