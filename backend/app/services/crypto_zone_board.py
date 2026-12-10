"""Order-block zone board for Delta Exchange crypto perpetuals, top 20 by liquidity at any point in time.

Mirrors ``zone_board.py`` (NSE equities) for the detection core only: ``find_zones`` is asset-agnostic
(numpy OHLCV in, zone dicts out) and is reused directly, unmodified. Everything AROUND it is different
because crypto trades 24/7: there is no session open/close, no trading calendar, no "today's session" -
this uses a rolling lookback window instead. ZoneConfig's numeric thresholds (impulse ATR multiple,
break_bars, etc.) were written and only ever checked against NSE equity 5-minute candles; they are reused
here unchanged as a starting point, NOT because they have been validated for crypto. They have not.

Decision support, not investment advice. Zones are context, not signals or orders. A rigorous, pre-registered
backtest of this exact mechanism on NSE equities (see reports/2026-12-10-order-block-day-trading.md) found NO
net edge after realistic costs - only a small, real, cost-dwarfed directional bias. This page is a new DISPLAY
surface for the same underlying (weak) signal on a different asset class. It has NOT been separately
backtested for crypto. Its existence is not evidence the signal works better here.
"""
from __future__ import annotations

import threading
import time as _time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto_delta.candles import load_candles, sync_candles, CandleDataError
from app.delta_scanner.universe import fetch_tickers, top_liquid
from app.models.crypto_delta import CryptoCandle
from app.services.zone_board import ZoneConfig, find_zones, swing_levels, vwap_series, px, pct

DISCLAIMER = ("Decision support, not investment advice. Zones are context, not signals or orders; hypothetical, never real portfolio P&L. "
              "This mechanism was pre-registered and backtested on NSE equities and found to have NO net edge after realistic costs - only a small, "
              "cost-dwarfed directional bias (see reports/2026-12-10-order-block-day-trading.md). It has NOT been separately backtested for crypto; "
              "treat it as unvalidated here.")
TOP_N = 20
MAX_SPREAD_BPS = Decimal(10)
RESOLUTION = "5m"
LOOKBACK_DAYS = 3                        # rolling window: enough bars for ATR(14) warmup + a readable zone history
CACHE_SECONDS = 45                       # crypto moves faster than the equity 90s cache
CFG = ZoneConfig()                       # UNVALIDATED for crypto - reused as a starting point only

_cache: dict[str, Any] = {"at": 0.0, "board": None}
_lock = threading.Lock()


def _universe(now: datetime | None = None) -> list[dict[str, Any]]:
    """Top-N USD perpetuals by 24h turnover right now, with a sane spread - re-fetched every call, since
    "most liquid at any point in time" means this set changes; the caller controls how often that is via caching."""
    try:
        tickers = fetch_tickers()
    except Exception:  # noqa: BLE001 - a feed hiccup should not take the whole board down
        return []
    return top_liquid(tickers, n=TOP_N, max_spread_bps=MAX_SPREAD_BPS)


COLD_START_FLOOR = 60      # fewer than this many stored 5m candles in the lookback window: treat as never-tracked, sync the full window


def _refresh_and_load(db: Session, symbol: str, now: datetime) -> list:
    start = now - timedelta(days=LOOKBACK_DAYS)
    stored = db.scalar(select(func.count()).select_from(CryptoCandle).where(
        CryptoCandle.symbol == symbol, CryptoCandle.resolution == RESOLUTION, CryptoCandle.open_time >= start, CryptoCandle.open_time < now)) or 0
    # a symbol synced for the first time (or dropped out of the top-20 for a while) only has whatever a 2-hour
    # top-up gives it, which can never reach the multi-day warmup floor - pull the full window once, then top up.
    sync_start = start if stored < COLD_START_FLOOR else now - timedelta(hours=2)
    try:
        sync_candles(db, symbol, RESOLUTION, sync_start, now, now=now)
    except CandleDataError:
        pass  # fall through to whatever is already stored
    return load_candles(db, symbol, RESOLUTION, start, now, now=now)


def analyse_coin(db: Session, symbol: str, now: datetime, cfg: ZoneConfig = CFG) -> dict[str, Any] | None:
    """One coin's rolling-window zones. Returns None if there is not enough stored/fetched history yet."""
    candles = _refresh_and_load(db, symbol, now)
    if len(candles) < cfg.min_candles + cfg.atr_len:
        return None
    o = np.array([float(c.open) for c in candles])
    h = np.array([float(c.high) for c in candles])
    l = np.array([float(c.low) for c in candles])
    c = np.array([float(c.close) for c in candles])
    v = np.array([float(c.volume) for c in candles])
    times = [c.open_time for c in candles]
    start = cfg.break_bars + 1
    last = float(c[-1])
    vw = vwap_series(h, l, c, v)
    lv = swing_levels(h, l, last, cfg)
    zones_all = {1: find_zones(o, h, l, c, v, 1, start, cfg), -1: find_zones(o, h, l, c, v, -1, start, cfg)}
    live: dict[str, Any] = {}
    for d, zs in zones_all.items():
        cand = [z for z in zs if z["status"] != "mitigated"]
        if not cand:
            continue
        z = min(cand, key=lambda q: (max(0.0, (last - q["hi"]) if d > 0 else (q["lo"] - last)), -q["bar"]))
        bull = d > 0
        dist = max(0.0, ((last - z["hi"]) if bull else (z["lo"] - last)) / last * 100)
        if dist > cfg.max_distance_pct:
            continue
        nxt = lv["resistance" if bull else "support"]
        risk = abs(last - (z["lo"] if bull else z["hi"]))
        reward = abs(float(nxt[0]["price"]) - last) if nxt else 0.0
        live["bullish" if bull else "bearish"] = {
            "direction": "bullish" if bull else "bearish", "lo": px(z["lo"]), "hi": px(z["hi"]), "status": z["status"],
            "impulse_time": times[z["impulse"]].isoformat(), "zone_time": times[z["bar"]].isoformat(),
            "distance_pct": pct(dist), "invalidation": px(z["lo"] if bull else z["hi"]),
            "atr": px(z["atr"]), "range_x_atr": pct(z["range"] / z["atr"]) if z["atr"] else None,
            "volume_x": pct(z["vol_x"]) if z["vol_x"] is not None else None, "next_level": nxt[0] if nxt else None,
            "reward_risk": round(reward / risk, 1) if risk > 0 and reward > 0 else None,
        }
    return {"symbol": symbol, "last": px(last), "vwap": px(vw[-1]), "zones": live, "bars_used": len(candles),
            "window_start": times[0].isoformat(), "window_end": times[-1].isoformat()}


def build_crypto_board(db: Session, now: datetime | None = None, cfg: ZoneConfig = CFG) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    universe = _universe(now)
    coins: dict[str, Any] = {}
    skipped: list[dict[str, Any]] = []
    for row in universe:
        sym = row["symbol"]
        try:
            res = analyse_coin(db, sym, now, cfg)
        except Exception as e:  # noqa: BLE001 - one coin's data problem must not take the board down
            skipped.append({"symbol": sym, "reason": "error", "detail": f"{type(e).__name__}: {e}"})
            continue
        if res is None:
            skipped.append({"symbol": sym, "reason": "not_enough_history", "detail": "Fewer stored/fetched 5m candles than the warmup needs."})
            continue
        coins[sym] = {**res, "turnover_usd": row["turnover_usd"], "spread_bps": row["spread_bps"], "funding_rate": row["funding_rate"]}
    bullish = sorted((c for c in coins.values() if "bullish" in c["zones"]), key=lambda c: c["zones"]["bullish"]["distance_pct"] or 999)
    bearish = sorted((c for c in coins.values() if "bearish" in c["zones"]), key=lambda c: c["zones"]["bearish"]["distance_pct"] or 999)
    return {"label": DISCLAIMER, "built_at": now.isoformat(), "universe_size": len(universe), "resolution": RESOLUTION,
            "lookback_days": LOOKBACK_DAYS, "params": {"impulse_atr": cfg.impulse_atr, "atr_len": cfg.atr_len, "break_bars": cfg.break_bars,
            "back_bars": cfg.back_bars, "max_distance_pct": cfg.max_distance_pct},
            "coins": coins, "bullish": bullish, "bearish": bearish, "skipped": skipped}


def get_crypto_board(db: Session, now: datetime | None = None) -> dict[str, Any]:
    """Stale-while-revalidate, same pattern as the equity board but a shorter cache window (crypto moves faster, 24/7)."""
    with _lock:
        board, age = _cache["board"], _time.monotonic() - _cache["at"]
        if board is not None and age < CACHE_SECONDS:
            return board
        if board is not None:
            if not _cache.get("building"):
                _cache["building"] = True
                threading.Thread(target=_rebuild, args=(now,), name="crypto-zone-board-rebuild", daemon=True).start()
            return board
        board = build_crypto_board(db, now)
        _cache.update(at=_time.monotonic(), board=board)
        return board


def refresh_now(db: Session, now: datetime | None = None) -> dict[str, Any]:
    board = build_crypto_board(db, now)
    with _lock:
        _cache.update(at=_time.monotonic(), board=board)
    return board


def _rebuild(now: datetime | None) -> None:
    from app.db import engine
    try:
        with Session(engine) as db:
            refresh_now(db, now)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("crypto zone board rebuild failed", exc_info=True)
    finally:
        with _lock:
            _cache["building"] = False
