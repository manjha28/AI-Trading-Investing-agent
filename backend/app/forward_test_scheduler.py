"""Background loop: while the market is open, refresh data and re-run each active forward test; reconcile live orders for users that have any."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.dhan_execution.service import OPEN, reconcile
from app.models.forward_live import DhanLiveOrder, ForwardTest
from app.services import forward_test as ft_service

logger = logging.getLogger("forward_test")


BIG_UNIVERSE = 30


def candle_due(ft: ForwardTest, now: datetime) -> bool:
    """For large lists a pass is expensive, and signals only change when a decision candle closes: run once per candle (15s after the close)."""
    minutes = {"1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "30m": 30, "60m": 60}.get((ft.definition or {}).get("decision_timeframe", "5m"), 5)
    local = now.astimezone(ft_service.IST)
    since_open = local.hour * 60 + local.minute - (9 * 60 + 15)
    if since_open < 0:
        return False
    boundary_minutes = (since_open // minutes) * minutes
    boundary = local.replace(hour=9, minute=15, second=0, microsecond=0) + timedelta(minutes=boundary_minutes)
    last = ft_service.aware(ft.last_run_at)
    return now >= boundary.astimezone(timezone.utc) + timedelta(seconds=15) and (last is None or last < boundary.astimezone(timezone.utc) + timedelta(seconds=15))


def should_run(ft: ForwardTest, now: datetime) -> bool:
    if ft.status != "active":
        return False
    if ft.last_run_at is None:
        return True                                           # first pass after creation: warm-up data and a first snapshot
    if ft_service.session_open(now):
        big = ft_service.uses_master(ft) or len(ft.instrument_ids or []) > BIG_UNIVERSE
        return candle_due(ft, now) if big else True
    local = now.astimezone(ft_service.IST)
    after_close = local.weekday() < 5 and local.time() >= time(15, 31)
    last = ft_service.aware(ft.last_run_at).astimezone(ft_service.IST)
    return after_close and last.time() < time(15, 31) and last.date() == local.date()


def run_pass(now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    done = failed = 0
    with Session(engine) as db:
        for ft in list(db.scalars(select(ForwardTest).where(ForwardTest.status == "active"))):
            if not should_run(ft, now):
                continue
            result = ft_service.run_once(db, ft, now, client_factory=(lambda uid: ft_service.build_client(db, uid)) if ft.execute_live else None)
            failed += bool(result["error"])
            done += 1
        for user_id in set(db.scalars(select(DhanLiveOrder.user_id).where(DhanLiveOrder.status.in_(OPEN)))):
            try:
                reconcile(db, user_id, lambda uid: ft_service.build_client(db, uid), now=now)
            except Exception:  # noqa: BLE001
                db.rollback()
                logger.exception("dhan_live_reconcile_failed")
    return {"ran": done, "failed": failed}


async def forward_test_loop() -> None:
    while True:
        try:
            if settings.forward_test_enabled:
                await asyncio.to_thread(run_pass)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("forward_test_loop_failed")
        await asyncio.sleep(settings.forward_test_interval_seconds)


PAPER_CHECK_SECONDS = 10                        # each test and scanner is still run once per closed candle; this is only how soon the close is noticed


def run_paper_pass(now: datetime | None = None) -> None:
    """Delta paper tests and the paper scanner (24x7, never an order). Separate from the Dhan pass, which can take many minutes on a large universe and
    left these waiting behind it (30 Nov 2026)."""
    now = now or datetime.now(timezone.utc)
    with Session(engine) as db:
        try:
            from app.crypto_delta import forward as crypto_forward
            crypto_forward.run_pass(db, now)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("crypto_forward_pass_failed")
        try:
            from app.delta_scanner import service as scanner_service
            scanner_service.run_pass(db, now)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("delta_scanner_pass_failed")
        try:                                                  # the frozen 5 EMA short, paper only; once per 5-minute candle
            from app.crypto_delta import five_ema_frozen
            five_ema_frozen.run_pass(db, now)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("five_ema_frozen_pass_failed")


async def crypto_paper_loop() -> None:
    while True:
        try:
            if settings.forward_test_enabled:
                await asyncio.to_thread(run_paper_pass)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("crypto_paper_loop_failed")
        await asyncio.sleep(PAPER_CHECK_SECONDS)


def run_breakout_paper() -> None:
    from app.crypto_delta import epes_paper, failed_breakout_paper
    with Session(engine) as db:
        try:
            failed_breakout_paper.run_pass(db)
        except Exception:  # noqa: BLE001 - one paper test failing must not stop the other
            db.rollback()
            logger.exception("failed_breakout_paper_failed")
        try:
            epes_paper.run_pass(db)                           # hourly
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("epes_paper_failed")


async def breakout_paper_loop() -> None:
    """Its own loop: it reads a few hundred coins and must not delay the 5-minute paper tests."""
    while True:
        try:
            if settings.forward_test_enabled:
                await asyncio.to_thread(run_breakout_paper)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("breakout_paper_loop_failed")
        await asyncio.sleep(30)
