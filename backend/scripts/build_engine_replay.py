"""Replay the recommendation engine on past sessions (app.research.engine_replay.replay) over the history that scripts/build_engine_history_nse.py built.

Run from backend/ (deploy/vm/build-engine-replay.sh runs it on the server):
    python scripts/build_engine_replay.py --history /work/engine --out /work/replay [--fundamentals /work/csv] [--workers 4] [--every 10] [--universe 500]

Every sampled date (every --every sessions from 2012) reads the --universe most traded stocks of that day exactly as the engine reads them live: the chart read and its trade plan
(entry, stop, targets, reward to risk, setup grade), the chart lens, liquidity, the factor-rank inputs across that day's universe, the delivery share, the yearly results known by
that date (from the multibagger history, when --fundamentals points at it) and the market regime. Then it records what happened next: the 15, 60 and 250 session return and the card
trade's result. One file per year in --out (rows-YYYY.csv.gz); a year already written is skipped on the next run, except the last two (their outcomes are still filling in).
Reads only files; touches no database, calls no one."""
import argparse
import logging
import multiprocessing as mp
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
import pandas as pd  # noqa: E402

from app.research.engine_replay import replay as R  # noqa: E402

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
ap = argparse.ArgumentParser()
ap.add_argument("--history", required=True, help="folder with prices.csv.gz and nifty50.csv")
ap.add_argument("--out", required=True)
ap.add_argument("--fundamentals", default="", help="the multibagger history folder (fundamentals.csv, prices.csv, splits.csv); left out = no results inputs")
ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
ap.add_argument("--every", type=int, default=10)
ap.add_argument("--universe", type=int, default=500)
ap.add_argument("--first", default="2012-01-01")
ap.add_argument("--years", default="", help="only these years, comma separated (for a quick look)")
a = ap.parse_args()

hist_dir, out = Path(a.history), Path(a.out)
out.mkdir(parents=True, exist_ok=True)
t0 = time.time()
prices = pd.read_csv(hist_dir / "prices.csv.gz", dtype={"symbol": str})
FR = R.frames(prices)
del prices


def _series(path: Path) -> pd.Series | None:
    if not path.exists():
        return None
    s = pd.read_csv(path, parse_dates=["date"]).set_index("date")["close"].sort_index()
    return s if len(s) else None


NIFTY = _series(hist_dir / "nifty50.csv")
FUND = None
if a.fundamentals:
    from app.research.multibagger_ml import history as MH
    FUND = R.Fundamentals(MH.load_csv(a.fundamentals))
CFG = R.ReplayConfig(sample_every=a.every, universe=a.universe, first=pd.Timestamp(a.first).date())
sessions = pd.DatetimeIndex(sorted({d for df in FR.values() for d in df.index}))
dates = R.sample_dates(sessions, CFG)
print(f"loaded {len(FR)} companies, {len(sessions)} sessions to {sessions[-1].date()}, {len(dates)} sampled dates; NIFTY 50 {'yes' if NIFTY is not None else 'missing'};"
      f" results {'yes' if FUND is not None else 'not used'}; {time.time() - t0:.0f}s", flush=True)


def one(day: pd.Timestamp) -> list[dict]:
    return R.replay_day(day, FR, NIFTY, NIFTY, FUND, CFG)


years = sorted({d.year for d in dates})
if a.years:
    years = [y for y in years if str(y) in {x.strip() for x in a.years.split(",")}]
redo = set(years[-2:])
ctx = mp.get_context("fork")
for y in years:
    path = out / f"rows-{y}.csv.gz"
    if path.exists() and y not in redo:
        print(f"{y}: already built", flush=True)
        continue
    ds = [d for d in dates if d.year == y]
    t = time.time()
    with ctx.Pool(a.workers) as pool:
        rows = [r for chunk in pool.imap(one, ds) for r in chunk]
    df = R.label(pd.DataFrame(rows)) if rows else pd.DataFrame()
    df.to_csv(path, index=False, float_format="%.6g", compression="gzip")
    print(f"{y}: {len(ds)} dates, {len(df)} rows, {time.time() - t:.0f}s", flush=True)
print(f"done in {(time.time() - t0) / 60:.0f} min", flush=True)
