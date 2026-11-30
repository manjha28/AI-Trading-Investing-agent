"""The fast path for Live tests and scanners: act within seconds of a candle close, not on the once-a-minute general pass.

Every second: any Live test or scanner whose candle closed CLOSE_DELAY seconds ago is run (after waiting briefly for Delta to publish that candle).
Every second: waiting stop entries. Every few seconds: live orders not yet seen holding their stop and target are checked. Placing and closing stay in delta_execution.service."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.crypto_delta import forward
from app.crypto_delta.candles import RESOLUTION_SECONDS, load_candles, sync_candles
from app.db import engine
from app.delta_execution import service as live
from app.delta_scanner import service as scanner
from app.models.crypto_delta import CryptoForwardTest
from app.models.delta_scanner import DeltaScanner

logger = logging.getLogger("delta_execution")
CLOSE_DELAY = 2             # seconds after the close before the first candle request
CANDLE_WAIT = 20            # give up waiting for the just-closed candle after this long and run anyway (freshness checks still apply)
PROTECT_EVERY = 5


def wait_for_candle(db: Session, symbol: str, resolution: str, now: datetime, *, sleep=time.sleep) -> bool:
    """Poll until Delta has published the candle that just closed."""
    step = RESOLUTION_SECONDS[resolution]
    opened = datetime.fromtimestamp((int(now.timestamp()) // step) * step - step, tz=timezone.utc)
    for _ in range(CANDLE_WAIT):
        at = datetime.now(timezone.utc)
        sync_candles(db, symbol, resolution, opened, at, now=at)
        if load_candles(db, symbol, resolution, opened, at, now=at):
            return True
        sleep(1)
    return False


def run_live_pass(db: Session, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    ran = 0
    for ft in list(db.scalars(select(CryptoForwardTest).where(CryptoForwardTest.status == "active", CryptoForwardTest.execute_live.is_(True)))):
        if forward.due(ft, now, CLOSE_DELAY):
            try:
                wait_for_candle(db, ft.symbol, ft.resolution, now)
            except Exception:  # noqa: BLE001 - run_once records the data error itself
                db.rollback()
            forward.run_once(db, ft)
            ran += 1
    for sc in list(db.scalars(select(DeltaScanner).where(DeltaScanner.status == "active", DeltaScanner.execute_live.is_(True)))):
        if scanner.due(sc, now, CLOSE_DELAY + 3):
            scanner.run_once(db, sc)
            ran += 1
    return ran


def _tick(protect: bool) -> None:
    with Session(engine) as db:
        run_live_pass(db)
        if protect:
            live.protection_pass(db)            # includes the waiting entries
        else:
            live.watch_resting(db)              # a filled stop entry must get its stop within a second or two; no Delta call when nothing waits


async def delta_live_loop() -> None:
    count = 0
    while True:
        try:
            if settings.forward_test_enabled:
                await asyncio.to_thread(_tick, count % PROTECT_EVERY == 0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("delta_live_loop_failed")
        count += 1
        await asyncio.sleep(1)
