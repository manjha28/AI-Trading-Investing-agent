"""Paper forward test of the frozen failed-breakout SHORT (price rejection alone, 3R). PAPER ONLY.

Nothing here imports delta_execution: there is no order client, no live switch and no allowlist entry. The rules, eligibility, exits and costs are the
study's own functions (delta_lab.failed_breakout.prepare, signals, walk, net_of). Public candles, open interest and funding only.
Do not change this file or the study file while the test runs: `code_hash()` is shown with the results.
"""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.delta_lab import failed_breakout as study
from app.models.crypto_delta import CryptoForwardTest
from app.models.crypto_paper import CryptoPaperSignal

STRATEGY, SIDE, TARGET_R = "failed_breakout_short", -1, 3
START = datetime(2026, 11, 30, 10, 30, tzinfo=timezone.utc)          # only signal candles from here count
LABEL = "Failed-breakout short, frozen (Unproven)"
FROZEN_ON = "2026-11-30"
MIN_TRADES, REVIEW_AT = 100, 2000
RULE = ("Review at 2,000 closed trades. Keep researching only if gross bps per trade is above zero, gross profit factor above 1 and still above zero without the 5 best. "
        "It is not a candidate for real money unless net after modelled costs is also above zero. Nothing is re-tuned before then.")
BASE_URL = "https://api.india.delta.exchange"
_last_bucket: int | None = None
_products: tuple[str, dict] | None = None


def code_hash() -> str:
    digest = hashlib.sha256()
    for path in (Path(__file__), Path(study.__file__)):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def _get(client: httpx.Client, path: str, params: dict) -> list:
    reply = client.get(f"{BASE_URL}{path}", params=params)
    reply.raise_for_status()
    body = reply.json()
    return body.get("result") or []


def products(client: httpx.Client, day: str) -> dict:
    """Live USD perpetuals with the two details the rules need, re-read once a day."""
    global _products
    if _products is None or _products[0] != day:
        rows = _get(client, "/v2/products", {"contract_types": "perpetual_futures", "states": "live", "page_size": 1000})
        found = {p["symbol"]: {"cv": float(p["contract_value"]), "interval_h": (p.get("product_specs") or {}).get("rate_exchange_interval", 28800) / 3600}
                 for p in rows if p["symbol"].endswith("USD") and (p.get("quoting_asset") or {}).get("symbol") == "USD"}
        _products = (day, found)
    return _products[1]


def frame(rows: list, now: int, step: int) -> pd.DataFrame | None:
    """Completed candles only, indexed by UTC bar start, columns o h l c v."""
    got = {int(r["time"]): r for r in rows if int(r["time"]) + step <= now}
    if not got:
        return None
    times = sorted(got)
    out = pd.DataFrame({k: [float(got[t].get(name) or 0) for t in times] for k, name in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume"))},
                       index=pd.to_datetime(times, unit="s", utc=True))
    return out


def might_signal(m: pd.DataFrame, since: pd.Timestamp) -> bool:
    """Cheap screen before fetching positioning data: any price rejection in the new candles."""
    prior = m.h.shift(1).rolling(20, min_periods=20).max()
    hit = (m.h > prior) & (m.c < prior)
    return bool(hit[(m.index >= since) & (m.index < m.index[-1])].any())


def _state(x: dict, k: int, entry: float, stop: float) -> tuple[int, float, bool, str | None]:
    """(exit bar, price, target fill, reason), reason None while the trade is still open."""
    q, price, limit_exit = study.walk(x, k, SIDE, entry, stop, TARGET_R)
    stopped = x["h"][q] >= stop
    if not stopped and not limit_exit and q == len(x["c"]) - 1 and q - k < study.HORIZON - 1:
        return q, price, limit_exit, None
    return q, price, limit_exit, "stop" if stopped and not limit_exit else "target" if limit_exit else "time"


def _closed(x: dict, k: int, entry: float, stop: float, slip: float) -> dict[str, Any]:
    q, price, limit_exit, reason = _state(x, k, entry, stop)
    if reason is None:
        return {"status": "open"}
    gross, _cost, net = study.net_of(x, k, q, SIDE, entry, price, limit_exit, slip)
    return {"status": "closed", "exit_time": int(x["t"][q]), "exit_price": price, "exit_reason": reason, "gross_bps": gross * 1e4, "net_bps": net * 1e4}


def advance(x: dict, open_trade: dict | None, last_exit: int, watermark: int, since: int) -> tuple[dict | None, list[dict]]:
    """Update the open trade, then judge every new signal candle in order. One position per coin, as in the study."""
    update, rows = None, []
    t = x["t"]
    busy = last_exit
    if open_trade is not None:
        k = int(np.searchsorted(t, open_trade["entry_time"]))
        if k >= len(t) or t[k] != open_trade["entry_time"]:
            return None, []                                                  # the entry candle is outside what was read: change nothing
        update = _closed(x, k, open_trade["fill"], open_trade["stop"], open_trade["slip"])
        busy = update["exit_time"] if update["status"] == "closed" else np.inf
    for i in study.signals(x, SIDE)["P"]:
        if t[i] < since or t[i] <= watermark or i + 1 >= len(t):
            continue
        level, stop = float(x["l"][i]), float(x["h"][i]) * 1.0005
        row: dict[str, Any] = {"signal_time": int(t[i]), "entry_level": level, "stop": stop}
        k = i + 1
        if t[i] < busy:
            rows.append(row | {"status": "position_open"})
            continue
        if t[k] - t[i] != 900 or x["l"][k] > level:
            rows.append(row | {"status": "not_triggered"})
            continue
        entry = min(float(x["o"][k]), level)
        if stop <= entry:
            rows.append(row | {"status": "not_triggered"})
            continue
        slip = float(x["slip"][i])
        row |= {"fill": entry, "target": entry - TARGET_R * (stop - entry), "slip": slip, "entry_time": int(t[k])} | _closed(x, k, entry, stop, slip)
        busy = row["exit_time"] if row["status"] == "closed" else np.inf
        rows.append(row)
    return update, rows


def _dec(value: float | None, places: str = "0.00000001") -> Decimal | None:
    return None if value is None else Decimal(repr(float(value))).quantize(Decimal(places))


def _when(value: int | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, timezone.utc)


def _ts(value: datetime | None) -> int:
    if value is None:
        return 0
    return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp())


def _apply(item: CryptoPaperSignal, row: dict) -> None:
    item.status = row["status"]
    if row["status"] == "closed":
        item.exit_time, item.exit_price, item.exit_reason = _when(row["exit_time"]), _dec(row["exit_price"]), row["exit_reason"]
        item.gross_bps, item.net_bps = _dec(row["gross_bps"], "0.000001"), _dec(row["net_bps"], "0.000001")


def run_pass(db: Session, now: datetime | None = None, *, transport: httpx.BaseTransport | None = None, force: bool = False) -> int:
    """Once per completed 15-minute candle. Returns the signals recorded."""
    global _last_bucket
    now = now or datetime.now(timezone.utc)
    bucket = int(now.timestamp() - 40) // 900                                # 40 s for Delta to publish the closed candle
    if not force and (bucket == _last_bucket or now < START + timedelta(minutes=30)):
        return 0
    users = list(db.scalars(select(CryptoForwardTest.user_id).distinct()))
    if not users:
        return 0
    stamp = int(now.timestamp())
    owner: UUID = users[0]                                                   # one private user; rows are scoped to them
    open_rows = {r.symbol: r for r in db.scalars(select(CryptoPaperSignal).where(CryptoPaperSignal.user_id == owner, CryptoPaperSignal.strategy == STRATEGY, CryptoPaperSignal.status == "open"))}
    marks = {s: (_ts(a), _ts(b)) for s, a, b in db.execute(select(CryptoPaperSignal.symbol, func.max(CryptoPaperSignal.signal_time), func.max(CryptoPaperSignal.exit_time))
                                                        .where(CryptoPaperSignal.user_id == owner, CryptoPaperSignal.strategy == STRATEGY).group_by(CryptoPaperSignal.symbol))}
    with httpx.Client(timeout=20, transport=transport, headers={"User-Agent": "FinByteNexus/1.0 (research)"}) as client:
        prods = products(client, now.strftime("%Y-%m-%d"))

        def fetch(symbol: str) -> tuple[str, pd.DataFrame | None]:
            held = open_rows.get(symbol)
            first = min(_ts(held.entry_time), stamp) if held else stamp
            try:
                rows = _get(client, "/v2/history/candles", {"symbol": symbol, "resolution": "15m", "start": max(first - 3 * 86400, stamp - 1990 * 900), "end": stamp})
                return symbol, frame(rows, stamp, 900)
            except (httpx.HTTPError, ValueError):
                return symbol, None                                          # nothing is guessed; the next candle tries again

        with ThreadPoolExecutor(6) as pool:
            candles = dict(pool.map(fetch, sorted(set(prods) | set(open_rows))))
        added = 0
        since = int(START.timestamp())
        for symbol, m in candles.items():
            if m is None or len(m) < 130 or symbol not in prods:
                continue
            held = open_rows.get(symbol)
            watermark, last_exit = marks.get(symbol, (0, 0))
            if held is None and not might_signal(m, max(pd.Timestamp(START), pd.Timestamp(watermark + 1, unit="s", tz="UTC"))):
                continue
            try:
                oi = frame(_get(client, "/v2/history/candles", {"symbol": f"OI:{symbol}", "resolution": "1h", "start": stamp - 4 * 86400, "end": stamp}), stamp, 3600)
                fund = frame(_get(client, "/v2/history/candles", {"symbol": f"FUNDING:{symbol}", "resolution": "1h", "start": stamp - 33 * 86400, "end": stamp}), stamp, 3600)
            except (httpx.HTTPError, ValueError):
                continue
            if oi is None or fund is None:
                continue
            x = study.prepare(m, oi, fund, prods[symbol])
            state = None if held is None else {"entry_time": _ts(held.entry_time), "fill": float(held.fill_price), "stop": float(held.stop_price), "slip": float(held.slippage_bps) / 1e4}
            update, rows = advance(x, state, last_exit, watermark, since)
            if held is not None and update is not None:
                _apply(held, update)
            for row in rows:
                item = CryptoPaperSignal(user_id=owner, strategy=STRATEGY, symbol=symbol, signal_time=_when(row["signal_time"]), entry_level=_dec(row["entry_level"]),
                                         stop_price=_dec(row["stop"]), fill_price=_dec(row.get("fill")), target_price=_dec(row.get("target")),
                                         slippage_bps=_dec(None if row.get("slip") is None else row["slip"] * 1e4, "0.000001"), entry_time=_when(row.get("entry_time")), status=row["status"])
                _apply(item, row)
                db.add(item)
                added += 1
            db.commit()
    _last_bucket = bucket
    return added


def summarise(rows: list[CryptoPaperSignal]) -> dict[str, Any]:
    closed = [r for r in rows if r.status == "closed"]
    out: dict[str, Any] = {"signals": len(rows), "closed_trades": len(closed), "open": sum(r.status == "open" for r in rows),
                           "unfilled": sum(r.status in ("not_triggered", "position_open") for r in rows), "coins": len({r.symbol for r in closed}), "enough": len(closed) >= MIN_TRADES}
    if len(closed) < MIN_TRADES:
        return out
    for name, key in (("gross", "gross_bps"), ("net", "net_bps")):
        v = [float(getattr(r, key)) for r in closed]
        loss = -sum(x for x in v if x < 0)
        rest = sorted(v)[: max(0, len(v) - 5)]
        out[name] = {"bps": round(sum(v) / len(v), 3), "profit_factor": round(sum(x for x in v if x > 0) / loss, 3) if loss else None,
                     "win_pct": round(100 * sum(x > 0 for x in v) / len(v), 1), "without_best_5": round(sum(rest) / len(rest), 3) if rest else None}
    return out
