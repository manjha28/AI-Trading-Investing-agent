"""Download only what the market store does not already hold for Delta: hourly funding and open interest, and 15m candles for coins without them.

Public endpoints, no credentials. Run: PYTHONPATH=scripts python3 backend/app/alpha_discovery/fetch.py [--expired]
--expired fetches the delisted perpetuals instead, never past their settlement time (Delta keeps serving bars after it)."""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

import market_store as store

BASE = "https://api.india.delta.exchange/v2"
START, END = pd.Timestamp("2024-12-01", tz="UTC"), pd.Timestamp("2026-11-26", tz="UTC")
SERIES = (("funding_1h", "FUNDING:", "1h", 3600), ("oi_1h", "OI:", "1h", 3600), ("15m", "", "15m", 900))


def get(path: str, **query) -> list:
    url = f"{BASE}{path}?{urllib.parse.urlencode(query)}"
    for attempt in range(7):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-reader/1.0"}), timeout=30) as r:
                return json.load(r).get("result") or []
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            wait = 20 if getattr(error, "code", None) == 429 else 3
            time.sleep(wait * (attempt + 1))
    raise RuntimeError(f"gave up on {url}")


def missing(symbol: str, name: str, prefix: str, resolution: str, step: int, end: pd.Timestamp = END) -> pd.DataFrame | None:
    path = store.LOCAL / "delta" / symbol / f"{name}.csv.gz"
    have = pd.read_csv(path, usecols=["t"]) if path.exists() else None
    start = START
    if have is not None and len(have):
        t = pd.to_datetime(have.t, utc=True, format="ISO8601")
        if name == "15m":
            return None                                  # stored candles are used as they are
        if t.min() <= START + pd.Timedelta("7D"):
            start = max(START, t.max())
    rows, a, last = [], int(start.timestamp()), int(min(end, END).timestamp())
    while a < last:
        b = min(a + 2000 * step, last)
        rows += get("/history/candles", symbol=prefix + symbol, resolution=resolution, start=a, end=b)
        a = b
    if not rows:
        return None
    d = pd.DataFrame(rows).rename(columns={"time": "t", "open": "o", "high": "h", "low": "l", "close": "c", "volume": "v"})
    return d[d.t < last][["t", "o", "h", "l", "c", "v"]]


def main() -> None:
    expired = "--expired" in sys.argv
    products = get("/products", contract_types="perpetual_futures", states="expired" if expired else "live", page_size=1000)
    ends = {p["symbol"]: pd.Timestamp(p["settlement_time"]) for p in products if expired and p.get("settlement_time")}
    symbols = sorted(p["symbol"] for p in products if (p.get("quoting_asset") or {}).get("symbol") == "USD" and p["symbol"].endswith("USD"))
    print("coins", len(symbols), flush=True)
    failed, saved = [], 0
    for n, symbol in enumerate(symbols):
        for name, prefix, resolution, step in SERIES:
            try:
                d = missing(symbol, name, prefix, resolution, step, ends.get(symbol, END))
                if d is not None and len(d):
                    store.save("delta", symbol, name, d)
                    saved += 1
            except Exception as error:  # noqa: BLE001 - reported, the rest still downloads
                failed.append((symbol, name, str(error)[:120]))
        if n % 20 == 19 or n == len(symbols) - 1:
            print(f"{n + 1}/{len(symbols)} coins, series saved {saved}, failed {len(failed)}", flush=True)
    print("failed:", failed[:20], flush=True)
    # upload only what this lab added or extended, not the whole local cache
    files = [str(p.relative_to(store.LOCAL)) for s in symbols for name, *_ in SERIES for p in [store.LOCAL / "delta" / s / f"{name}.csv.gz"] if p.exists()]
    store.push_files(files)
    print("uploaded to the VM:", len(files), flush=True)


if __name__ == "__main__":
    main()
