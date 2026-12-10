"""Download the predeclared Delta R3 crypto universe and rerun the frozen R3 grid.

This script uses only Delta's public, unauthenticated historical candles and public
product metadata. It writes raw bars outside Git and emits a compact JSON manifest.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from app.delta_lab.data import fetch_candles  # noqa: E402

BASE = "https://api.india.delta.exchange"
DATA_DIR = ROOT / "data" / "delta_1m"
OUT_DIR = ROOT / "research_output" / "delta_r3"
DEFAULT_SYMBOLS = (
    "AIOTUSD", "AKEUSD", "ARIAUSD", "BLESSUSD", "BTCUSD",
    "ETHUSD", "EVAAUSD", "LISTAUSD", "SOLUSD", "XRPUSD",
)
START = int(datetime(2023, 1, 1, tzinfo=timezone.utc).timestamp())


def get_products(client: httpx.Client) -> dict[str, dict]:
    response = client.get("/v2/products", params={"contract_types": "perpetual_futures", "page_size": 100})
    response.raise_for_status()
    payload = response.json()
    if payload.get("success") is False:
        raise RuntimeError(f"Delta product lookup failed: {payload}")
    result = payload.get("result") or []
    return {p["symbol"]: p for p in result if p.get("symbol")}


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    now = int(time.time()) // 60 * 60
    manifest = {
        "source": BASE,
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "start_utc": datetime.fromtimestamp(START, timezone.utc).isoformat(),
        "end_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
        "resolution": "1m",
        "response_limit": 2000,
        "symbols": {},
    }
    with httpx.Client(base_url=BASE, timeout=45, headers={"User-Agent": "FinByteNexus-Research/1.0"}) as client:
        products = get_products(client)
        for symbol in DEFAULT_SYMBOLS:
            product = products.get(symbol)
            if product is None:
                try:
                    response = client.get(f"/v2/products/{symbol}")
                    response.raise_for_status()
                    product = response.json().get("result")
                except (httpx.HTTPError, ValueError):
                    manifest["symbols"][symbol] = {"status": "skipped", "reason": "No public product metadata/spec available"}
                    continue
            if not product:
                manifest["symbols"][symbol] = {"status": "skipped", "reason": "No public product metadata/spec available"}
                continue
            try:
                frame = fetch_candles(symbol, "1m", START, now, client)
                if frame.empty:
                    manifest["symbols"][symbol] = {"status": "skipped", "reason": "Delta returned no historical candles"}
                    continue
                path = DATA_DIR / f"{symbol}_1m.pkl"
                frame.to_pickle(path)
                spec_path = DATA_DIR / f"{symbol}_spec.json"
                spec_path.write_text(json.dumps(product, indent=2, default=str))
                gaps = frame["time"].astype("int64").diff().dropna()
                manifest["symbols"][symbol] = {
                    "status": "downloaded",
                    "bars": int(len(frame)),
                    "first_utc": datetime.fromtimestamp(int(frame.time.min()), timezone.utc).isoformat(),
                    "last_utc": datetime.fromtimestamp(int(frame.time.max()), timezone.utc).isoformat(),
                    "missing_minutes": int(((gaps // 60) - 1).clip(lower=0).sum()),
                    "gaps_over_5m": int((gaps > 300).sum()),
                    "product_spec": str(spec_path.relative_to(ROOT)),
                    "data_file": str(path.relative_to(ROOT)),
                }
                print(f"{symbol}: {len(frame):,} bars", flush=True)
            except Exception as exc:
                manifest["symbols"][symbol] = {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"}
                print(f"{symbol}: FAILED: {exc}", flush=True)
    available = [s for s, v in manifest["symbols"].items() if v.get("status") == "downloaded"]
    manifest["downloaded_symbols"] = available
    manifest_path = OUT_DIR / "download_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2))
    if not available:
        raise RuntimeError("No Delta symbols downloaded successfully; refusing to run a backtest.")
    if len(available) < 2:
        raise RuntimeError(f"Only {len(available)} symbols downloaded; refusing an underpowered R3 rerun.")

    from app.delta_lab import delta_all

    delta_all.DELTA_1M = DATA_DIR
    delta_all.COINS = tuple(available)
    delta_all.OUT = OUT_DIR
    result = delta_all.run_r3()
    (OUT_DIR / "r3_delta_fresh.json").write_text(json.dumps(result, indent=1, default=str))
    print(json.dumps({
        "symbols": available,
        "frozen_r3": result["splits"].get("range=24h|quiet<=10%|target=3R (FROZEN R3)"),
        "report": str((OUT_DIR / "r3_delta_fresh.json").relative_to(ROOT)),
    }, indent=2), flush=True)


if __name__ == "__main__":
    main()
