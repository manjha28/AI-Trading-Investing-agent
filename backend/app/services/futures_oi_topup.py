"""Nightly top-up of the daily futures candles (with open interest) for F&O stocks, through the existing derivatives job engine. Read-only market-data requests to Dhan; no order endpoint.
It stores Dhan's provider-rolled near-month series exactly as received (never spliced). A failure stops quietly and leaves the board showing OI as unknown."""
from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import BrokerCredential
from app.models.derivatives import DerivativeContract
from app.services import derivatives_ingest as di

logger = logging.getLogger(__name__)
WINDOW_DAYS = 12


def plan(db: Session, days: int = WINDOW_DAYS) -> list[di.TaskSpec]:
    now = di.utcnow()
    nearest: dict[str, DerivativeContract] = {}
    for c in db.scalars(select(DerivativeContract).where(DerivativeContract.instrument_type == "FUTSTK", DerivativeContract.status == "active", DerivativeContract.valid_to.is_(None),
                                                         DerivativeContract.expiry >= now.date()).order_by(DerivativeContract.expiry)):
        nearest.setdefault(c.underlying_symbol, c)
    return [di.TaskSpec(f"fut1d:{c.id}:{now:%Y%m%d}", "futures_daily", {"contract_id": str(c.id), "start": (now - timedelta(days=days)).date().isoformat(), "end": now.date().isoformat(),
                                                                       "expiry_code": 0, "series_kind": "provider_rolled"}) for c in nearest.values()]


def run_once(days: int = WINDOW_DAYS) -> str | None:
    sf = lambda: Session(engine)  # noqa: E731
    with sf() as db:
        cred = db.scalar(select(BrokerCredential).where(BrokerCredential.broker == "dhan"))
        if cred is None:
            return None
        user_id = cred.user_id
        tasks = plan(db, days)
        if not tasks:
            return None
        job = di.create_job(db, "futures_oi_topup", {"scheduled": True, "days": days}, tasks, priority=30, user_id=user_id)
        job_id = job.id
    status = di.run_job(sf, job_id, di.RenewingClient(sf, user_id), sleep=time.sleep)
    with sf() as db:
        di.refresh_coverage(db)
    return status


def start_thread() -> None:
    def run() -> None:
        try:
            logger.info("futures_oi_topup status=%s", run_once())
        except Exception as exc:  # noqa: BLE001
            logger.warning("futures_oi_topup_failed error_class=%s", type(exc).__name__)
    threading.Thread(target=run, name="futures-oi-topup", daemon=True).start()
