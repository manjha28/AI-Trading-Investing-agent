"""Build the engine replay's price history from NSE's public files: every trading day's open, high, low, close, volume and delivery share since 2011, delisted companies
included, adjusted for splits and bonuses, plus the NIFTY 50 and NIFTY 500 history. scripts/build_engine_replay.py then replays the recommendation engine on it.

Run from backend/ (deploy/vm/build-engine-replay.sh runs it on the server):
    python scripts/build_engine_history_nse.py --cache /work/raw --out /work/engine [--start 2011-01-01]

Two files per trading day (the equity bhavcopy and the security-wise delivery file), so about 8,000 requests from 2011: about 5 hours at NSE's polite pace. Polite by construction
(app.services.nse_data.PoliteNse: one request at a time, at least 2.2 s apart, stops after 5 failures in a row). Every download is kept in --cache, so a stopped run carries on where
it left off. A day with no delivery file keeps its prices with the delivery share unknown. No sign-in, no account, no key. Needs NSE_RESULTS_ENABLED=true (the wrapper sets it for
this one run). Writes only the --out folder; touches no database."""
import argparse
import csv
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, ".")
import pandas as pd  # noqa: E402

from app.config import settings  # noqa: E402
from app.research.engine_replay import ohlcv as O  # noqa: E402
from app.research.multibagger_ml import nse_history as H  # noqa: E402
from app.services import nse_data  # noqa: E402

LONG_TTL = 24 * 365 * 10

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
ap = argparse.ArgumentParser()
ap.add_argument("--cache", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--start", default="2011-01-01")
ap.add_argument("--end", default="", help="last trading day (default: yesterday)")
ap.add_argument("--no-delivery", action="store_true", help="skip the delivery files (halves the requests; the delivery inputs are then unknown)")
a = ap.parse_args()

if not settings.nse_results_enabled:
    sys.exit("NSE_RESULTS_ENABLED is not true: this script calls NSE only with the owner's flag on (the wrapper deploy/vm/build-engine-replay.sh sets it for this run).")

start = date.fromisoformat(a.start)
end = date.fromisoformat(a.end) if a.end else date.today() - timedelta(days=1)
cache, out = Path(a.cache), Path(a.out)
for sub in ("ohlcv", "deliv"):
    (cache / sub).mkdir(parents=True, exist_ok=True)
out.mkdir(parents=True, exist_ok=True)
client = nse_data.PoliteNse(cache, min_interval=max(2.2, settings.nse_min_interval_seconds))
now = datetime.now(timezone.utc)
stopped = None


def _download(fn) -> str | None:
    def get() -> str:
        p = fn()
        try:
            return Path(p).read_text(encoding="utf-8", errors="replace")
        finally:
            Path(p).unlink(missing_ok=True)
    try:
        return client._guarded(get)
    except nse_data.NseDocumentUnavailable:
        return None


def cached(kind: str, d: date, fetch, parse, columns) -> pd.DataFrame | None:
    path, none = cache / kind / f"{d:%Y%m%d}.csv", cache / kind / f"{d:%Y%m%d}.none"
    if none.exists():
        return None
    if path.exists():
        return pd.read_csv(path, dtype={"symbol": str, "series": str, "isin": str})
    text = _download(fetch)
    if text is None:
        none.touch()
        return None
    df = pd.DataFrame(parse(text), columns=columns)
    df.to_csv(path, index=False)
    return df


DELIV_COLS = ["symbol", "series", "deliv_qty", "deliv_per"]
days, d, seen = [], start, 0
try:
    while d <= end:
        if d.weekday() < 5:
            px = cached("ohlcv", d, lambda d=d: client._api().equity_bhavcopy(d), O.parse_bhav_ohlcv, list(O.COLUMNS))
            if px is not None and not px.empty:
                dl = None if a.no_delivery else cached("deliv", d, lambda d=d: client._api().delivery_bhavcopy(d), O.parse_delivery, DELIV_COLS)
                rows = list(px.itertuples(index=False, name=None))
                days.append(O.day_frame(d, rows, None if dl is None else list(dl.itertuples(index=False, name=None))))
            seen += 1
            if seen % 250 == 0:
                print(f"through {d}: {len(days)} trading days, {client.requests} requests", flush=True)
        d += timedelta(days=1)
except nse_data.NseBlocked as exc:
    stopped = f"stopped at {d}: {exc}"
    print("STOPPED:", stopped, "- run again later to carry on", flush=True)

built = O.build_panel(days)
prices = built["prices"]
prices.to_csv(out / "prices.csv.gz", index=False, float_format="%.4f", compression="gzip")
with (out / "splits.csv").open("w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["symbol", "ex_date", "ratio"])
    w.writerows((s, dt.isoformat(), r) for s, dt, r in built["splits"])
with (out / "delistings.csv").open("w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["symbol", "date", "outcome", "exit_price"])
    w.writerows((s, dt.isoformat(), o, p) for s, dt, o, p in built["delistings"])
share = float(prices["deliv_per"].notna().mean()) if len(prices) else 0.0
print(f"prices: {prices['symbol'].nunique() if len(prices) else 0} companies, {len(prices)} rows to {built['data_end']}; delivery known on {share:.0%} of rows;"
      f" {len(built['splits'])} split/bonus factors; {len(built['delistings'])} companies that left the exchange", flush=True)

for name in ("NIFTY 50", "NIFTY 500"):
    if stopped:
        break
    pts: list[tuple[date, float]] = []
    try:
        for y in range(start.year, end.year + 1):
            y0, y1 = date(y, 1, 1), min(date(y, 12, 31), end)
            ttl = 20.0 if y1 >= end - timedelta(days=7) else LONG_TTL
            rows = client.json_call(f"index_{name}_{y}", lambda y0=y0, y1=y1, name=name: client._api().fetch_historical_index_data(name, y0, y1), ttl_hours=ttl, now=now)
            pts += H.parse_index_history(rows)
    except nse_data.NseBlocked as exc:
        stopped = f"{name}: {exc}"
    except Exception as exc:  # noqa: BLE001 - an index is optional; the replay runs without it (relative strength and the market regime are then unknown)
        print(f"{name} not fetched:", type(exc).__name__, str(exc)[:120], flush=True)
    if pts:
        fname = "nifty50.csv" if name == "NIFTY 50" else "nifty500.csv"
        with (out / fname).open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "close"])
            w.writerows((dt.isoformat(), c) for dt, c in sorted(set(pts)))
        print(f"{name}: {len(set(pts))} days", flush=True)

if stopped:
    sys.exit(f"STOPPED ({stopped}); run again later to carry on")
print("done", flush=True)
