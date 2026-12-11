"""Live order-block Telegram watcher. Research-adjacent but runs continuously in production,
unlike the backtest-only folders elsewhere under app/research/. Not imported by the app.

Scope note (deviation from "full equity universe", disclosed): limited to the F&O-flagged
NSE equity universe (~66 symbols, the same set used for order-block research this session),
not all ~530 tracked equities. Looping the rate-limited Dhan fetch across the full universe
every 5 minutes would multiply API calls ~8x and risk throttling the production account for
a feature whose underlying signal (see reports/2026-12-10-order-block-day-trading.md) is
already known to carry only a few bps of edge, smaller than real trading costs. Extending to
the full universe needs smarter batching/throttling, not attempted here.

Mechanism: this VM has NO continuously-running equity market-data ingestion
(MARKET_DATA_SCHEDULER_ENABLED=false, no cron job pulls equity bars - confirmed by reading
compose.env/crontab and finding the newest stored equity bar was the prior session's close).
So this script pulls its own fresh bars each cycle via the same read-only, rate-limit-aware
path backend/scripts/fetch_equity_1m.py uses (app.services.intraday_backfill), then detects
zones, then alerts. It is the live data feed for this feature, not a passive reader of one.

Only alerts on the zone the Zone Board would actually SHOW for that stock/direction right now
(nearest non-mitigated zone, within max_distance_pct) - not every raw find_zones hit, which
fired on zones price had already moved away from and that never appear on the board at all.

Dedup: a Postgres table (OrderBlockAlertSent), not a file. A file was tried first and silently
never persisted - the only volume mounted into the api container is read-only - so every
container restart re-alerted on every zone still open. A database row survives recreation.
Also never alerts on a zone whose impulse candle is from before today, independent of the
dedup table, so a cold-started table can't resurface a multi-day-old zone either.

Timeliness: the poll loop sleeps until just after the next 5-minute candle close (IST wall
clock), not a blind fixed-interval timer - zones can only be newly confirmed when a candle
closes, so an arbitrary-phase timer could sit on an already-closed candle for up to ~5 minutes.
Same one-fetch-per-candle call volume, just aligned to the candles themselves.

Meaningfulness: a candidate zone is also run through the board's own liquidity/tradeability
gate (zone_board.zone_tradeable) before alerting - a zone the board itself would mark
untradeable (too illiquid, too cheap, costs would eat it) is not alerted on. Every alert also
carries the one real, disclosed number from the pre-registered backtest, so "meaningful" is
never oversold as "proven to move favorably" - it isn't.
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # backend/

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.api import market_data as md  # noqa: E402
from app.config import settings  # noqa: E402
from app.models import BrokerCredential, Instrument, MarketBar, User  # noqa: E402
from app.models.derivatives import DerivativeInstrument  # noqa: E402
from app.models.order_block_alerts import OrderBlockAlertSent  # noqa: E402
from app.services import intraday_backfill, telegram  # noqa: E402
from app.services.bar_quality import clean_and_validate  # noqa: E402
from app.services.timeframes import EQUITY_IN, aggregate  # noqa: E402
from app.services.trading_calendar import TRADING, classify_day  # noqa: E402
from app.services.zone_board import ZoneConfig, _daily_stats, find_zones, zone_tradeable  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
CFG = ZoneConfig()
POLL_SECONDS = 300  # matches MARKET_DATA_REFRESH_SECONDS; no fresher data exists than this cadence anyway
CANDLE_SECONDS = 300          # zones are detected on 5-minute candles; a cycle can't see a new zone any sooner
ALERT_BUFFER_SECONDS = 15     # lets the just-closed candle's data actually land before this cycle fetches it
DISCLAIMER = "Decision support, not investment advice. Zones are context, not signals or orders."


def seconds_until_next_candle_close(now: datetime, buffer_seconds: int = ALERT_BUFFER_SECONDS) -> float:
    """Sleep duration so the NEXT wake-up lands just after the next 5-minute candle closes (IST wall clock),
    instead of an arbitrary phase relative to whenever this process happened to start. A zone can only be
    newly confirmed when a new 5-minute candle closes, so waking up blindly on a fixed 300s timer (the old
    behaviour) could sit on an already-closed candle for up to ~5 minutes depending on phase. This keeps the
    same one-fetch-per-candle cadence (no increase in Dhan API call volume) but aligns its timing to the
    candles themselves. Always in (buffer_seconds, CANDLE_SECONDS + buffer_seconds]."""
    ist = now.astimezone(IST)
    seconds_into_candle = (ist.minute % 5) * 60 + ist.second + ist.microsecond / 1e6
    return (CANDLE_SECONDS - seconds_into_candle) + buffer_seconds


def fno_equity_universe(db: Session) -> list[Instrument]:
    syms = {str(s).upper() for s in db.scalars(
        select(DerivativeInstrument.underlying_symbol).where(
            DerivativeInstrument.category == "stock", DerivativeInstrument.has_futures.is_(True), DerivativeInstrument.status == "active"))}
    insts = db.scalars(select(Instrument).where(Instrument.asset_class == "equity", Instrument.country == "IN",
                                                 Instrument.venue == "NSE", Instrument.is_synthetic.is_(False))).all()
    return [i for i in insts if i.symbol.upper() in syms]


def already_sent(db: Session, symbol: str, direction: int, impulse_time) -> bool:
    return db.scalar(select(OrderBlockAlertSent.id).where(
        OrderBlockAlertSent.symbol == symbol, OrderBlockAlertSent.direction == direction,
        OrderBlockAlertSent.impulse_time == impulse_time)) is not None


def mark_sent(db: Session, symbol: str, direction: int, impulse_time) -> None:
    db.add(OrderBlockAlertSent(id=uuid4(), symbol=symbol, direction=direction, impulse_time=impulse_time, sent_at=datetime.now(timezone.utc)))
    try:
        db.commit()
    except IntegrityError:   # another cycle/process already recorded this exact zone - fine, it's the dedup doing its job
        db.rollback()


def refresh_bars(db: Session, insts: list[Instrument], owner_id, lookback_min: int = 20) -> None:
    """Every cycle crashed here with a KeyError: new_job() only builds the job dict, it never registers it into
    market_data._history_sync_jobs - and run_batch() looks the job up there to record progress. Same mistake as
    fetch_equity_1m.py avoids by registering the job first; this never did, so it silently failed every cycle
    (caught by main()'s broad except, so alerts kept working off whatever live_equity_feed.py had already
    fetched - but this instrument's own supplemental refresh was doing nothing)."""
    now = datetime.now(timezone.utc)
    start = now - timedelta(minutes=lookback_min)
    job = intraday_backfill.new_job(owner_id, insts, start, now)
    with md._history_sync_jobs_lock:
        md._history_sync_jobs[job["id"]] = job
        md._history_sync_jobs_in_flight[(owner_id, intraday_backfill.BATCH_KEY)] = job["id"]
    intraday_backfill.run_batch(job["id"], owner_id, [i.id for i in insts], start, now)


def load_1m(db: Session, instrument_id, since_days: int = 3):
    import pandas as pd
    start = datetime.now(timezone.utc) - timedelta(days=since_days)
    rows = db.execute(select(MarketBar.timestamp, MarketBar.open, MarketBar.high, MarketBar.low, MarketBar.close, MarketBar.volume).where(
        MarketBar.instrument_id == instrument_id, MarketBar.interval == "1m", MarketBar.source == "dhan",
        MarketBar.is_synthetic.is_(False), MarketBar.timestamp >= start).order_by(MarketBar.timestamp)).all()
    if not rows:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
    t, o, h, l, c, v = zip(*rows)
    return pd.DataFrame({"time": pd.to_datetime(t, utc=True), "open": [float(x) for x in o], "high": [float(x) for x in h],
                          "low": [float(x) for x in l], "close": [float(x) for x in c], "volume": [float(x) for x in v]})


EDGE_NOTE = ("This zone type beats a random-entry control but has not cleared trading costs net, "
             "per the pre-registered backtest (reports/2026-12-10-order-block-day-trading.md). "
             "Directionally real, not a proven profitable setup.")


def format_alert(symbol: str, fno: bool, z: dict, impulse_time) -> str:
    bull = z["direction"] > 0
    return (f"Order block — {symbol} ({'F&O' if fno else 'equity'})\n"
            f"{'Bullish' if bull else 'Bearish'} zone: {z['lo']:.2f} - {z['hi']:.2f}\n"
            f"Impulse: {impulse_time.astimezone(IST):%d %b %H:%M} IST, range {z['range']/z['atr']:.1f}x ATR, break level {z['break_level']:.2f}\n"
            f"{EDGE_NOTE}\n"
            f"{DISCLAIMER}")


def one_pass(db: Session, insts: list[Instrument], fno_set: set[str], send: bool = True) -> int:
    found = 0
    today = datetime.now(IST).date()
    # Same liquidity/tradeability bar the board itself enforces (zone_board.zone_tradeable) - an alert for a
    # zone the board would mark untradeable (too illiquid, too cheap, costs would eat it) isn't meaningful,
    # it's noise. One daily-bars query for the whole watch list, reused across every stock this cycle.
    adtv, _prev_close = _daily_stats(db, [i.id for i in insts], today)
    for inst in insts:
        try:
            frame1 = load_1m(db, inst.id)
            if frame1.empty:
                continue
            c5 = aggregate(frame1, "5m", EQUITY_IN)
            if len(c5) < 20:
                continue
            o = c5["open"].to_numpy(dtype=float); h = c5["high"].to_numpy(dtype=float)
            l = c5["low"].to_numpy(dtype=float); c = c5["close"].to_numpy(dtype=float); v = c5["volume"].to_numpy(dtype=float)
            times = c5["time"]
            last = float(c[-1])
            # live mode: only recent candles (older zones were already handled last cycle). dry run: the whole loaded window, for a full sanity check.
            start = 0 if not send else max(0, len(c) - 30)
            for direction in (1, -1):
                # Only the zone the Zone Board would actually SHOW for this stock/direction right now: the
                # nearest non-mitigated zone, same tie-break as zone_board.analyse_stock, and within the same
                # max_distance_pct cutoff. Alerting on every raw find_zones hit fired on zones price had already
                # moved away from (so they'd never appear on the board at all) - matches the user's own report:
                # "I got messages on SBIN/AXISBANK but neither is shown on the board."
                cand = [z for z in find_zones(o, h, l, c, v, direction, start, CFG) if z["status"] != "mitigated"]
                if not cand:
                    continue
                z = min(cand, key=lambda q: (max(0.0, (last - q["hi"]) if direction > 0 else (q["lo"] - last)), -q["bar"]))
                dist_pct = (max(0.0, (last - z["hi"]) if direction > 0 else (z["lo"] - last)) / last * 100) if last else None
                if dist_pct is None or dist_pct > CFG.max_distance_pct:
                    continue
                tradeable, _reasons = zone_tradeable(z, last, adtv.get(inst.id), CFG)
                if not tradeable:
                    continue
                impulse_time = times.iloc[z["impulse"]]
                # belt-and-suspenders, independent of the dedup table: never alert on a zone formed before
                # today, so a cold-started table (or any dedup gap) can't resurface a multi-day-old zone.
                if impulse_time.astimezone(IST).date() != today:
                    continue
                key = f"{inst.symbol}|{z['direction']}|{impulse_time.isoformat()}"
                if not send:  # dry run: report what would fire, never checks or writes dedup
                    print(f"[dry-run would alert] {key} lo={z['lo']:.2f} hi={z['hi']:.2f} status={z['status']}", flush=True)
                    found += 1
                    continue
                if already_sent(db, inst.symbol, z["direction"], impulse_time):
                    continue
                mark_sent(db, inst.symbol, z["direction"], impulse_time)
                found += 1
                msg = format_alert(inst.symbol, inst.symbol.upper() in fno_set, z, impulse_time)
                ok = telegram.send(msg)
                print(f"{datetime.now(IST):%H:%M:%S} alert sent={ok} {key}", flush=True)
        except Exception as e:  # noqa: BLE001 - one instrument's failure must never stop the rest
            print(f"skip {inst.symbol}: {type(e).__name__}: {e}", flush=True)
            continue
    return found


def market_open_now(now: datetime) -> bool:
    ist = now.astimezone(IST)
    if classify_day(ist.date(), "equity_in") != TRADING:
        return False
    t = ist.time()
    return EQUITY_IN.session_open <= t <= EQUITY_IN.session_close if hasattr(EQUITY_IN, "session_close") else (t.hour, t.minute) <= (15, 30)


def main(dry_run: bool = False) -> None:
    eng = create_engine(settings.database_url)
    with Session(eng) as db:
        cred = db.scalar(select(BrokerCredential).where(BrokerCredential.broker == "dhan"))
        if cred is None:
            sys.exit("no connected Dhan credential: cannot fetch")
        owner_id = cred.user_id
        insts = fno_equity_universe(db)
        fno_set = {i.symbol.upper() for i in insts}
        print(f"watching {len(insts)} F&O-equity symbols, dry_run={dry_run}", flush=True)
        while True:
            now = datetime.now(timezone.utc)
            if not dry_run and not market_open_now(now):
                print(f"{datetime.now(IST):%H:%M:%S} market closed, sleeping 300s", flush=True)
                time.sleep(300)
                continue
            if not dry_run:
                try:
                    refresh_bars(db, insts, owner_id)
                except Exception as e:  # noqa: BLE001
                    print(f"refresh_bars failed: {type(e).__name__}: {e}", flush=True)
            n = one_pass(db, insts, fno_set, send=not dry_run)
            print(f"{datetime.now(IST):%H:%M:%S} cycle done, {n} zones this cycle", flush=True)
            if dry_run:
                break
            time.sleep(seconds_until_next_candle_close(datetime.now(timezone.utc)))


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
