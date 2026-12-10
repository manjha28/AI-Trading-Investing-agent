"""Continuous live feed: keeps market_bars fresh for the tracked NSE equity universe during market hours, through the
app's own rate-limit-aware fetch primitive (same underlying call fetch_equity_1m.py / intraday_backfill use).

Why this exists: MARKET_DATA_SCHEDULER_ENABLED is off and no cron job pulls equity bars, so market_bars goes stale the
moment a session starts (confirmed: an 18-hour-old last bar at today's open). Zone Board and Market Watch both read
market_bars directly, so one shared loop here fixes staleness for both instead of each page fetching separately.

TIERED, not concurrent - measured and confirmed why: every Dhan market-data call goes through a process-wide lock
(app.broker_adapters._wait_for_dhan_market_data) enforcing a hard 1 request/second ACROSS ALL THREADS, deliberately,
to respect Dhan's rate limit. A thread pool was tried and measured: 0.97s/symbol sequential vs 1.00s/symbol with an
8-way pool - no improvement, because the bottleneck is that global lock, not Python-side concurrency. Weakening that
lock is a real-account-risk judgment call outside this fix's scope, so it is left untouched. Given a hard ~1 req/s
ceiling, the full ~459-symbol universe cannot refresh faster than ~459s (~7.6 min) no matter what. The fix that's
actually legitimate within that ceiling: a FAST tier (the F&O-flagged subset people actually watch, same universe
`order_block_alerts/watch.py` uses) gets refreshed every cycle (~60-90s for ~66 symbols), and a SLOW tier (everything
else) advances a bounded slice each cycle in round-robin, so it still fully cycles every few minutes without ever
delaying the fast tier.

Run from backend/:  python scripts/live_equity_feed.py
Read-only market data only (never places/modifies/cancels an order). Catches and logs per-symbol and per-cycle failures;
the loop itself never dies from one bad cycle. Re-fetches a 2-hour trailing window every cycle (idempotent upsert, safe
to overlap) rather than tracking per-instrument last-fetched state, so a missed cycle self-heals on the next one.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.api import market_data as md  # noqa: E402
from app.config import settings  # noqa: E402
from app.models import BrokerCredential, Instrument, User  # noqa: E402
from app.models.derivatives import DerivativeInstrument  # noqa: E402
from app.services import intraday_backfill as backfill  # noqa: E402
from app.services.trading_calendar import TRADING, classify_day  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
WINDOW = timedelta(hours=2)
SLOW_SLICE = 40                 # slow-tier symbols advanced per cycle (round-robin); ~40s added per cycle at the 1 req/s ceiling
BREATHING_ROOM_SECONDS = 20     # idle time left on the shared Dhan rate-limit lock each cycle, so real user requests aren't starved


def market_open_now(now: datetime) -> bool:
    ist = now.astimezone(IST)
    return classify_day(ist.date(), "equity_in") == TRADING and dtime(9, 15) <= ist.time() < dtime(15, 30)


def equity_universe(db: Session) -> list[Instrument]:
    insts = db.scalars(select(Instrument).where(Instrument.asset_class == "equity", Instrument.country == "IN", Instrument.is_synthetic.is_(False))).all()
    return [i for i in insts if any(m.provider == "dhan" and m.is_verified for m in i.provider_identifiers)]


def fno_symbols(db: Session) -> set[str]:
    return {str(s).upper() for s in db.scalars(select(DerivativeInstrument.underlying_symbol).where(
        DerivativeInstrument.category == "stock", DerivativeInstrument.has_futures.is_(True), DerivativeInstrument.status == "active"))}


def tiers(db: Session, insts: list[Instrument]) -> tuple[list[Instrument], list[Instrument]]:
    fno = fno_symbols(db)
    fast = [i for i in insts if i.symbol.upper() in fno]
    slow = [i for i in insts if i.symbol.upper() not in fno]
    return fast, slow


def fetch_one(engine, user: User, provider, instrument: Instrument, start: datetime, end: datetime) -> dict:
    """One symbol, one short-lived session (SQLAlchemy sessions are not thread-safe to share). Mirrors
    intraday_backfill._backfill_one's core logic, minus the job-dict bookkeeping that isn't needed here."""
    with Session(engine) as db:
        before = backfill._measure(db, instrument, start, end)
        if before["status"] == "unsupported":
            return {"symbol": instrument.symbol, "status": "failed", "reason": "unsupported_market"}
        if before["missing_minutes"] == 0 and before["status"] != "refuse":
            return {"symbol": instrument.symbol, "status": "already_fresh"}
        for attempt in range(len(backfill.RATE_LIMIT_PAUSES_SECONDS) + 1):
            try:
                result = md.sync_history(instrument_id=instrument.id, start=start, end=end, interval="1m",
                                         limit=min(md.MAX_DHAN_1M_BACKFILL_BARS, md.MAX_DHAN_1M_CHUNK_BARS),
                                         provider=provider, _user=user, db=db, background_tasks=None)
                attempts = backfill._attempts_of(result)
                unavailable = result.sync_status == "unavailable"
            except HTTPException as error:
                db.rollback()
                detail = error.detail if isinstance(error.detail, dict) else {}
                attempts = list(detail.get("provider_attempts", []))
                unavailable = True
            if not unavailable:
                return {"symbol": instrument.symbol, "status": "completed"}
            if backfill._rate_limited(attempts) and attempt < len(backfill.RATE_LIMIT_PAUSES_SECONDS):
                time.sleep(backfill.RATE_LIMIT_PAUSES_SECONDS[attempt])   # only this one worker thread waits, not the whole cycle
                continue
            first = next((a for a in attempts if a.get("provider") == backfill.PROVIDER), attempts[0] if attempts else {})
            return {"symbol": instrument.symbol, "status": "failed",
                    "reason": "rate_limited_after_retries" if backfill._rate_limited(attempts) else (first.get("provider_error_code") or "provider_unavailable")}
        return {"symbol": instrument.symbol, "status": "failed", "reason": "exhausted_retries"}


def fetch_many(engine, user: User, provider, insts: list[Instrument]) -> dict:
    now = datetime.now(timezone.utc)
    start, end = now - WINDOW, now
    results = [fetch_one(engine, user, provider, inst, start, end) for inst in insts]
    ok = sum(1 for r in results if r["status"] in ("completed", "already_fresh"))
    failed = [r for r in results if r["status"] == "failed"]
    rate_limited = sum(1 for r in failed if r["reason"] == "rate_limited_after_retries")
    return {"ok": ok, "failed": len(failed), "total": len(insts), "rate_limited": rate_limited, "failures": failed[:5]}


def main() -> None:
    eng = create_engine(settings.database_url)
    with Session(eng) as db:
        cred = db.scalar(select(BrokerCredential).where(BrokerCredential.broker == "dhan"))
        if cred is None:
            sys.exit("no connected Dhan credential: cannot fetch")
        user = db.get(User, cred.user_id)
        insts = equity_universe(db)
        fast, slow = tiers(db, insts)
    print(f"live_equity_feed: {len(fast)} fast-tier (F&O) + {len(slow)} slow-tier equity symbols, "
          f"slow slice={SLOW_SLICE}/cycle, window={WINDOW}", flush=True)
    slow_pos = 0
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
                fast, slow = tiers(db, insts)
                provider = md.market_data_provider_for_user(db, user.id)
                fast_result = fetch_many(eng, user, provider, fast)
                slice_ = [slow[(slow_pos + k) % len(slow)] for k in range(min(SLOW_SLICE, len(slow)))] if slow else []
                slow_result = fetch_many(eng, user, provider, slice_)
                slow_pos = (slow_pos + len(slice_)) % max(1, len(slow))
            dt = time.time() - t0
            print(f"{datetime.now(IST):%H:%M:%S} cycle done in {dt:.0f}s | fast {fast_result['ok']}/{fast_result['total']} ok "
                  f"({fast_result['rate_limited']} rate-limited) | slow slice {slow_result['ok']}/{slow_result['total']} ok, "
                  f"pos={slow_pos}/{len(slow)}", flush=True)
            if fast_result["rate_limited"] or slow_result["rate_limited"]:
                print("  rate-limit signal seen - this is the global Dhan throttle, not something this loop controls", flush=True)
        except Exception as e:  # noqa: BLE001 - the loop must survive any single cycle's failure
            print(f"{datetime.now(IST):%H:%M:%S} cycle FAILED: {type(e).__name__}: {e}", flush=True)
            dt = time.time() - t0
        # BREATHING_ROOM, not just "no extra delay needed": _wait_for_dhan_market_data() is ONE process-wide 1 req/s
        # lock, shared with every live user-facing Dhan call the web app itself makes. Looping back-to-back (the
        # old `max(2, 5 - dt)` left ~2s of gap after a 103s cycle) kept that lock saturated nearly the whole
        # session, so a real user's request queued behind however many background requests were ahead of it -
        # reported as "the backend feels slow". This deliberately leaves the lock free for real requests between
        # cycles, at the cost of slightly less frequent background refreshes (fresh data roughly every ~2.3min
        # instead of ~1.75min for the fast tier - still far better than the 18-hour staleness before any of this).
        time.sleep(max(BREATHING_ROOM_SECONDS, 5 - dt))


if __name__ == "__main__":
    main()
