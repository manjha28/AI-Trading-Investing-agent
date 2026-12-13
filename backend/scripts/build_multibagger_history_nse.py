"""Build the multibagger scanner's long history from NSE's public files, then train with scripts/train_multibagger_ml.py --csv OUT.

Run from backend/ (deploy/vm/build-multibagger-history.sh runs it on the server):
    python scripts/build_multibagger_history_nse.py --cache /work/raw --out /work/csv [--start 2011-01-01] [--symbols A,B] [--max-companies N] [--prices-only]

Polite by construction (app.services.nse_data.PoliteNse): one request at a time, at least nse_min_interval_seconds (2.2 s) apart, backoff on errors, and it STOPS after 5 failures in a row.
Every download is kept in --cache, so a stopped or interrupted run continues where it left off when run again; nothing already downloaded is asked for twice. No sign-in, no account, no
key. Needs the owner's flag NSE_RESULTS_ENABLED=true (the wrapper sets it for this one run). Writes only the CSV folder; reads and writes nothing in the database.

Roughly: prices about 4,000 requests (2.5 hours from 2011), statements about 15 requests per company (a day or more for every company). See
app/research/multibagger_ml/nse_history.py for how splits, renames and delistings are worked out."""
import argparse
import csv
import json
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, ".")
import pandas as pd  # noqa: E402

from app.config import settings  # noqa: E402
from app.research.multibagger_ml import nse_history as H  # noqa: E402
from app.research.multibagger_ml.history import FUND_FIELDS  # noqa: E402
from app.services import nse_data  # noqa: E402

LONG_TTL = 24 * 365 * 10                     # a past filing list or index year does not change; recent ranges are refetched by the --refresh-recent rule below

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
ap = argparse.ArgumentParser()
ap.add_argument("--cache", required=True, help="folder that keeps every NSE download (reuse it on every run)")
ap.add_argument("--out", required=True, help="folder for fundamentals.csv, prices.csv, splits.csv, delistings.csv, benchmark.csv")
ap.add_argument("--start", default="2011-01-01", help="first trading day to fetch (statements on NSE in XBRL start around 2011)")
ap.add_argument("--end", default="", help="last trading day (default: yesterday)")
ap.add_argument("--symbols", default="", help="only these companies' statements (comma separated); prices are always the whole market")
ap.add_argument("--max-companies", type=int, default=0, help="stop fetching statements after this many companies in this run (0 = all)")
ap.add_argument("--min-days", type=int, default=250, help="skip statements for companies with fewer trading days than this (they cannot be labelled)")
ap.add_argument("--prices-only", action="store_true")
ap.add_argument("--benchmark", default="NIFTY 500")
a = ap.parse_args()

if not settings.nse_results_enabled:
    sys.exit("NSE_RESULTS_ENABLED is not true: this script calls NSE only with the owner's flag on (the wrapper deploy/vm/build-multibagger-history.sh sets it for this run).")

start = date.fromisoformat(a.start)
end = date.fromisoformat(a.end) if a.end else date.today() - timedelta(days=1)
cache, out = Path(a.cache), Path(a.out)
(cache / "bhav").mkdir(parents=True, exist_ok=True)
out.mkdir(parents=True, exist_ok=True)
client = nse_data.PoliteNse(cache, min_interval=max(2.2, settings.nse_min_interval_seconds))
now = datetime.now(timezone.utc)
stopped = None


def bhav_day(d: date) -> pd.DataFrame | None:
    """One day's company rows, from the cache or NSE. A day NSE has no file for (holiday) is remembered as such."""
    path, none = cache / "bhav" / f"{d:%Y%m%d}.csv", cache / "bhav" / f"{d:%Y%m%d}.none"
    if none.exists():
        return None
    if path.exists():
        return pd.read_csv(path, dtype={"symbol": str, "series": str, "isin": str}).assign(date=d)

    def get() -> str:
        p = client._api().equity_bhavcopy(d)
        try:
            return Path(p).read_text(encoding="utf-8", errors="replace")
        finally:
            Path(p).unlink(missing_ok=True)
    try:
        text = client._guarded(get)
    except nse_data.NseDocumentUnavailable:
        none.touch()
        return None
    df = H.day_frame(d, H.parse_bhavcopy(text))
    df.drop(columns="date").to_csv(path, index=False)
    return df


# ── prices ──
days, d, fetched = [], start, 0
try:
    while d <= end:
        if d.weekday() < 5:
            df = bhav_day(d)
            if df is not None and not df.empty:
                days.append(df[["date", *H.BHAV_COLUMNS]])
            fetched += 1
            if fetched % 250 == 0:
                print(f"prices: through {d} ({len(days)} trading days, {client.requests} requests)", flush=True)
        d += timedelta(days=1)
except nse_data.NseBlocked as exc:
    stopped = f"prices stopped at {d}: {exc}"
    print("STOPPED:", stopped, "- run again later to continue", flush=True)

built = H.build_prices(days)
prices = built["prices"]
prices.to_csv(out / "prices.csv", index=False, float_format="%.4f")
with (out / "splits.csv").open("w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["symbol", "ex_date", "ratio"])
    w.writerows((s, dt.isoformat(), r) for s, dt, r in built["splits"])
with (out / "delistings.csv").open("w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["symbol", "date", "outcome", "exit_price"])
    w.writerows((s, dt.isoformat(), o, p) for s, dt, o, p in built["delistings"])
print(f"prices: {prices['symbol'].nunique() if len(prices) else 0} companies, {len(prices)} rows to {built['data_end']}; {len(built['splits'])} split/bonus factors;"
      f" {len(built['renames'])} renames joined; {len(built['delistings'])} companies that left the exchange", flush=True)

# ── benchmark ──
if not stopped:
    pts: list[tuple[date, float]] = []
    try:
        for y in range(start.year, end.year + 1):
            y0, y1 = date(y, 1, 1), min(date(y, 12, 31), end)
            ttl = 20.0 if y1 >= end - timedelta(days=7) else LONG_TTL
            rows = client.json_call(f"index_{a.benchmark}_{y}", lambda y0=y0, y1=y1: client._api().fetch_historical_index_data(a.benchmark, y0, y1), ttl_hours=ttl, now=now)
            pts += H.parse_index_history(rows)
    except nse_data.NseBlocked as exc:
        stopped = f"benchmark: {exc}"
    except Exception as exc:  # noqa: BLE001 - the benchmark is optional; the run goes on without it
        print("benchmark not fetched:", type(exc).__name__, str(exc)[:120], flush=True)
    if pts:
        with (out / "benchmark.csv").open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "close"])
            w.writerows((dt.isoformat(), c) for dt, c in sorted(set(pts)))
        print(f"benchmark: {a.benchmark}, {len(set(pts))} days", flush=True)
    else:
        print(f"benchmark: none ({a.benchmark} history not read); the model trains without excess-return labels", flush=True)

# ── statements ──
rows: list[dict[str, str]] = []
counts = {"companies": 0, "with_statements": 0, "filings": 0, "unavailable": 0, "unparsed": 0}
if not a.prices_only and len(prices):
    n_days = prices.groupby("symbol").size()
    universe = sorted(s for s, n in n_days.items() if n >= a.min_days)
    if a.symbols:
        want = {s.strip().upper() for s in a.symbols.split(",") if s.strip()}
        universe = [s for s in universe if s in want]
    last_day = prices.groupby("symbol")["date"].max()
    split_end = date(2025, 6, 30)                 # NSE's older results listing runs to mid-2025; the newer one (with XBRL links) from 2025
    for i, sym in enumerate(universe, 1):
        if stopped or (a.max_companies and counts["companies"] >= a.max_companies):
            break
        counts["companies"] += 1
        live = last_day[sym] >= built["data_end"] - timedelta(days=7)
        try:
            old_to = min(split_end, end)
            ttl_old = 20.0 if live and old_to >= end - timedelta(days=200) else LONG_TTL
            old = client.json_call(f"mb_res_old_{sym}_annual_{start}_{old_to}", lambda s=sym, t=old_to: client._api().financial_results(segment="equities", period="annual", symbol=s, from_date=start, to_date=t),
                                   ttl_hours=ttl_old, now=now) or []
            got = H.year_end_filings(nse_data.pick_filings(old, []))
            if len(got) < 3:                          # many companies file the year's figures only with the March quarter
                old += client.json_call(f"mb_res_old_{sym}_quarterly_{start}_{old_to}", lambda s=sym, t=old_to: client._api().financial_results(segment="equities", period="quarterly", symbol=s, from_date=start, to_date=t),
                                        ttl_hours=ttl_old, now=now) or []
            new = []
            if live and end >= date(2025, 1, 1):
                new = client.json_call(f"mb_res_new_{sym}_2025-01-01_{end}", lambda s=sym: [dict(r) for r in client._api().iter_financial_results_with_xbrl(symbol=s, from_date=date(2025, 1, 1), to_date=end)],
                                       ttl_hours=20.0, now=now) or []
            filings = H.year_end_filings(nse_data.pick_filings(old, new))
        except nse_data.NseBlocked as exc:
            stopped = f"statements stopped at {sym}: {exc}"
            break
        except Exception as exc:  # noqa: BLE001 - one company must not stop the run
            print("no filing list for", sym, type(exc).__name__, str(exc)[:100], flush=True)
            continue
        had = False
        for f in filings:
            try:
                doc = client.document(f["xbrl"], now=now)
            except nse_data.NseBlocked as exc:
                stopped = f"statements stopped at {sym}: {exc}"
                break
            except nse_data.NseDocumentUnavailable:
                counts["unavailable"] += 1
                continue
            try:
                res = nse_data.parse_results_xbrl(doc, f["period_end"])
                bal = nse_data.parse_balance_cash_xbrl(doc, f["period_end"])
                extra = H.parse_shares_capex(doc, f["period_end"])
            except Exception:  # noqa: BLE001 - an unreadable filing is skipped
                counts["unparsed"] += 1
                continue
            row = H.annual_row(sym, f["period_end"], f["filed_on"], res, bal, extra)
            if row:
                rows.append(row)
                counts["filings"] += 1
                had = True
        counts["with_statements"] += had
        if i % 25 == 0:
            print(f"statements: {i}/{len(universe)} companies, {counts}, {client.requests} requests", flush=True)

    with (out / "fundamentals.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["symbol", "period_end", "filed_on", *FUND_FIELDS])
        w.writeheader()
        w.writerows(rows)
    print(f"statements: {counts}", flush=True)

client.close()
summary = {"finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "stopped": stopped, "requests": client.requests, "cache_hits": client.cache_hits, "statements": counts,
           "price_companies": int(prices["symbol"].nunique()) if len(prices) else 0, "data_end": str(built["data_end"])}
(out / "build_summary.json").write_text(json.dumps(summary, indent=1))
print(json.dumps(summary, indent=1), flush=True)
if stopped:
    sys.exit(3)                                   # the wrapper does not train on a partial history
