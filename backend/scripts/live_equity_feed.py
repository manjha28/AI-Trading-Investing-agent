"""Continuous live feed: keeps market_bars fresh for the FULL tracked NSE equity universe during market hours, through the
app's own rate-limit-aware batch backfill (same mechanism as scripts/fetch_equity_1m.py, looped instead of one-shot).

Why this exists: MARKET_DATA_SCHEDULER_ENABLED is off and no cron job pulls equity bars, so market_bars goes stale the
moment a session starts (confirmed: an 18-hour-old last bar at today's open). Zone Board and Market Watch both read
market_bars directly, so one shared loop here fixes staleness for both instead of each page fetching separately.

Run from backend/:  python scripts/live_equity_feed.py
Read-only market data only (never places/modifies/cancels an order). Catches and logs per-cycle failures; the loop itself
never dies from one bad cycle. Re-fetches a 2-hour trailing window every cycle (idempotent upsert, safe to overlap) rather
than tracking per-instrument last-fetched state, so a missed cycle self-heals on the next one.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.api import market_data as md  # noqa: E402
from app.config import settings  # noqa: E402
from app.models import BrokerCredential, Instrument, User  # noqa: E402
from app.services import intraday_backfill  # noqa: E402
from app.services.trading_calendar import TRADING, classify_day  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
WINDOW = timedelta(hours=2)
CYCLE_SECONDS = 180          # measured: a 530-symbol batch realistically takes 2-4 minutes end to end; see report


def market_open_now(now: datetime) -> bool:
    ist = now.astimezone(IST)
    return classify_day(ist.date(), "equity_in") == TRADING and dtime(9, 15) <= ist.time() < dtime(15, 30)


def equity_universe(db: Session) -> list[Instrument]:
    insts = db.scalars(select(Instrument).where(Instrument.asset_class == "equity", Instrument.country == "IN", Instrument.is_synthetic.is_(False))).all()
    return [i for i in insts if any(m.provider == "dhan" and m.is_verified for m in i.provider_identifiers)]


def one_cycle(db: Session, user_id, insts: list[Instrument]) -> dict:
    now = datetime.now(timezone.utc)
    start, end = now - WINDOW, now
    job = intraday_backfill.new_job(user_id, insts, start, end)
    with md._history_sync_jobs_lock:
        md._history_sync_jobs[job["id"]] = job
        md._history_sync_jobs_in_flight[(user_id, intraday_backfill.BATCH_KEY)] = job["id"]
    intraday_backfill.run_batch(job["id"], user_id, [i.id for i in insts], start, end)
    snap = md._history_sync_jobs[job["id"]]
    ok = sum(1 for r in snap["instruments"] if r["status"] == "complete")
    failed = sum(1 for r in snap["instruments"] if r["status"] not in ("complete", "queued"))
    return {"ok": ok, "failed": failed, "total": len(insts)}


def main() -> None:
    eng = create_engine(settings.database_url)
    with Session(eng) as db:
        cred = db.scalar(select(BrokerCredential).where(BrokerCredential.broker == "dhan"))
        if cred is None:
            sys.exit("no connected Dhan credential: cannot fetch")
        user = db.get(User, cred.user_id)
        _ = user
        insts = equity_universe(db)
    print(f"live_equity_feed: {len(insts)} Dhan-verified equity instruments, cycle={CYCLE_SECONDS}s window={WINDOW}", flush=True)
    while True:
        now = datetime.now(timezone.utc)
        if not market_open_now(now):
            print(f"{datetime.now(IST):%H:%M:%S} market closed, sleeping 120s", flush=True)
            time.sleep(120)
            continue
        t0 = time.time()
        try:
            with Session(eng) as db:
                insts = equity_universe(db)
                result = one_cycle(db, cred.user_id, insts)
            dt = time.time() - t0
            print(f"{datetime.now(IST):%H:%M:%S} cycle done in {dt:.0f}s: {result['ok']}/{result['total']} ok, {result['failed']} failed", flush=True)
        except Exception as e:  # noqa: BLE001 - the loop must survive any single cycle's failure
            print(f"{datetime.now(IST):%H:%M:%S} cycle FAILED: {type(e).__name__}: {e}", flush=True)
            dt = time.time() - t0
        time.sleep(max(5, CYCLE_SECONDS - dt))


if __name__ == "__main__":
    main()
