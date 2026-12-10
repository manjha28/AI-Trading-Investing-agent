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

Dedup: a JSON file under /opt/nexus/var (outside the git repo, persistent across restarts),
not a new Postgres table - a deliberate simplification given the single-pass build budget.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # backend/

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import settings  # noqa: E402
from app.models import BrokerCredential, Instrument, MarketBar, User  # noqa: E402
from app.models.derivatives import DerivativeInstrument  # noqa: E402
from app.services import intraday_backfill, telegram  # noqa: E402
from app.services.bar_quality import clean_and_validate  # noqa: E402
from app.services.timeframes import EQUITY_IN, aggregate  # noqa: E402
from app.services.trading_calendar import TRADING, classify_day  # noqa: E402
from app.services.zone_board import ZoneConfig, find_zones  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
CFG = ZoneConfig()
STATE_PATH = Path("/opt/nexus/var/order_block_alerts_seen.json")
POLL_SECONDS = 300  # matches MARKET_DATA_REFRESH_SECONDS; no fresher data exists than this cadence anyway
DISCLAIMER = "Decision support, not investment advice. Zones are context, not signals or orders."


def fno_equity_universe(db: Session) -> list[Instrument]:
    syms = {str(s).upper() for s in db.scalars(
        select(DerivativeInstrument.underlying_symbol).where(
            DerivativeInstrument.category == "stock", DerivativeInstrument.has_futures.is_(True), DerivativeInstrument.status == "active"))}
    insts = db.scalars(select(Instrument).where(Instrument.asset_class == "equity", Instrument.country == "IN",
                                                 Instrument.venue == "NSE", Instrument.is_synthetic.is_(False))).all()
    return [i for i in insts if i.symbol.upper() in syms]


def load_seen() -> set[str]:
    if STATE_PATH.exists():
        try:
            return set(json.loads(STATE_PATH.read_text()))
        except (json.JSONDecodeError, OSError):
            return set()
    return set()


def save_seen(seen: set[str]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(sorted(seen)))


def refresh_bars(db: Session, insts: list[Instrument], owner_id, lookback_min: int = 20) -> None:
    now = datetime.now(timezone.utc)
    start = now - timedelta(minutes=lookback_min)
    job = intraday_backfill.new_job(owner_id, insts, start, now)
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


def zone_key(symbol: str, z: dict, impulse_time) -> str:
    """Stable across cycles: the impulse candle's actual timestamp, not its array index (which shifts every time the
    rolling window reloads - using the index caused the same zone to re-key, and re-alert, on every single cycle)."""
    return f"{symbol}|{z['direction']}|{impulse_time.isoformat()}"


def format_alert(symbol: str, fno: bool, z: dict, impulse_time) -> str:
    bull = z["direction"] > 0
    return (f"Order block — {symbol} ({'F&O' if fno else 'equity'})\n"
            f"{'Bullish' if bull else 'Bearish'} zone: {z['lo']:.2f} - {z['hi']:.2f}\n"
            f"Impulse: {impulse_time.astimezone(IST):%d %b %H:%M} IST, range {z['range']/z['atr']:.1f}x ATR, break level {z['break_level']:.2f}\n"
            f"{DISCLAIMER}")


def one_pass(db: Session, insts: list[Instrument], fno_set: set[str], seen: set[str], send: bool = True) -> int:
    found = 0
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
            # live mode: only recent candles (older zones were already handled last cycle). dry run: the whole loaded window, for a full sanity check.
            start = 0 if not send else max(0, len(c) - 30)
            for direction in (1, -1):
                for z in find_zones(o, h, l, c, v, direction, start, CFG):
                    impulse_time = times.iloc[z["impulse"]]
                    key = zone_key(inst.symbol, z, impulse_time)
                    if key in seen:
                        continue
                    seen.add(key)
                    found += 1
                    msg = format_alert(inst.symbol, inst.symbol.upper() in fno_set, z, impulse_time)
                    if send:
                        ok = telegram.send(msg)
                        print(f"{datetime.now(IST):%H:%M:%S} alert sent={ok} {key}", flush=True)
                    else:
                        print(f"[dry-run would alert] {key} lo={z['lo']:.2f} hi={z['hi']:.2f} status={z['status']}", flush=True)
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
        seen = load_seen() if not dry_run else set()  # dry run never persists or skips based on prior alerts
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
            n = one_pass(db, insts, fno_set, seen, send=not dry_run)
            if not dry_run:
                save_seen(seen)
            print(f"{datetime.now(IST):%H:%M:%S} cycle done, {n} zones this cycle", flush=True)
            if dry_run:
                break
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
