"""Coverage and quality of the stored Delta data, per instrument. Data checks only: no signal, return or result is computed.

    PYTHONPATH=scripts python3 backend/app/alpha_discovery/coverage.py <out.csv>
"""
from __future__ import annotations

import json
import sys
import urllib.request

import numpy as np
import pandas as pd

import market_store as store

START, END = pd.Timestamp("2024-12-01", tz="UTC"), pd.Timestamp("2026-11-26", tz="UTC")
BASE = "https://api.india.delta.exchange/v2/products?contract_types=perpetual_futures&page_size=1000&states="


def products() -> dict:
    out = {}
    for state in ("live", "expired"):
        with urllib.request.urlopen(urllib.request.Request(BASE + state, headers={"User-Agent": "research-reader/1.0"}), timeout=60) as r:
            for p in json.load(r)["result"]:
                if p["symbol"].endswith("USD") and (p.get("quoting_asset") or {}).get("symbol") == "USD":
                    out[p["symbol"]] = {"state": state, "launch": p.get("launch_time"), "settlement": p.get("settlement_time"),
                                        "funding_hours": (p.get("product_specs") or {}).get("rate_exchange_interval", 28800) / 3600}
    return out


def read(symbol: str, name: str) -> pd.DataFrame | None:
    f = store.LOCAL / "delta" / symbol / f"{name}.csv.gz"
    if not f.exists():
        return None
    d = pd.read_csv(f)
    d["t"] = pd.to_datetime(d["t"], utc=True, format="ISO8601")
    return d


def series(d: pd.DataFrame | None, step: str, first: pd.Timestamp | None, last: pd.Timestamp | None, end: pd.Timestamp, prefix: str) -> dict:
    if d is None:
        return {f"{prefix}_bars": 0}
    out = {f"{prefix}_duplicates": int(d.t.duplicated().sum()), f"{prefix}_unsorted": int(not d.t.is_monotonic_increasing),
           f"{prefix}_off_grid": int((d.t != d.t.dt.floor(step)).sum()), f"{prefix}_after_end": int((d.t >= end).sum())}
    x = d.drop_duplicates("t").sort_values("t")
    x = x[(x.t >= START) & (x.t < end)]
    out[f"{prefix}_bars"] = len(x)
    if x.empty:
        return out
    gaps = x.t.diff().dropna()
    span_first, span_last = first or x.t.iloc[0], last or x.t.iloc[-1]
    expected = (span_last - span_first) / pd.Timedelta(step) + 1
    inside = ((x.t >= span_first) & (x.t <= span_last)).sum()
    out.update({f"{prefix}_first": x.t.iloc[0], f"{prefix}_last": x.t.iloc[-1], f"{prefix}_coverage_pct": round(float(100 * inside / expected), 2),
                f"{prefix}_longest_gap_h": round(float(gaps.max() / pd.Timedelta("1h")), 2) if len(gaps) else 0.0,
                f"{prefix}_gaps_over_3": int((gaps > 3 * pd.Timedelta(step)).sum()), f"{prefix}_nonfinite": int((~np.isfinite(x.c.astype(float))).sum())})
    return out


def check(symbol: str, p: dict) -> dict:
    settlement = pd.Timestamp(p["settlement"]) if p["settlement"] else None
    end = min(settlement, END) if settlement is not None else END
    candles = read(symbol, "15m")
    row = {"symbol": symbol, "state": p["state"], "launch": p["launch"], "settlement": p["settlement"], "funding_every_h": p["funding_hours"]}
    cut = None
    if candles is not None:
        c = candles.drop_duplicates("t").sort_values("t")
        c = c[(c.t >= START) & (c.t < end)]
        if (c.v > 0).any():
            cut = c.t[c.v > 0].iloc[-1] + pd.Timedelta("15min")
            row["flat_empty_bars_at_end"] = int((c.t >= cut).sum())
            c = c[c.t < cut]
        row["zero_volume_pct"] = round(float(100 * (c.v == 0).mean()), 2) if len(c) else None
        row["bad_ohlc"] = int(((c.h < c[["o", "c", "l"]].max(axis=1)) | (c.l > c[["o", "c", "h"]].min(axis=1)) | (c[["o", "h", "l", "c"]] <= 0).any(axis=1)).sum())
        row["moves_over_50pct_in_15m"] = int((c.c.pct_change().abs() > 0.5).sum())
    row.update(series(candles, "15min", None, None, min(end, cut) if cut is not None else end, "candles"))
    first, last = row.get("candles_first"), row.get("candles_last")
    for name, prefix in (("funding_1h", "funding"), ("oi_1h", "oi")):
        d = read(symbol, name)
        row.update(series(d, "1h", first.floor("1h") if first is not None else None, last.floor("1h") if last is not None else None, end, prefix))
        if d is not None and prefix == "oi":
            x = d[(d.t >= START) & (d.t < end)].c.astype(float)
            row["oi_zero_or_negative"] = int((x <= 0).sum())
            row["oi_jumps_over_5x"] = int(((x / x.shift()).clip(lower=0) > 5).sum())
    row["days_of_candles"] = round(float((last - first) / pd.Timedelta("1D")), 1) if first is not None else 0
    ok_candles = row["days_of_candles"] >= 31 and (row.get("candles_coverage_pct") or 0) >= 98
    row["usable_price"] = bool(ok_candles)
    row["usable_price_funding_oi"] = bool(ok_candles and (row.get("funding_coverage_pct") or 0) >= 95 and (row.get("oi_coverage_pct") or 0) >= 95)
    return row


def main() -> None:
    rows = [check(s, p) for s, p in sorted(products().items())]
    pd.DataFrame(rows).to_csv(sys.argv[1], index=False)
    print("instruments", len(rows))


if __name__ == "__main__":
    main()
