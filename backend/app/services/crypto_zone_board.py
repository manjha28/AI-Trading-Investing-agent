"""Order-block zone board for Delta Exchange crypto perpetuals, top 20 by liquidity at any point in time.

Mirrors ``zone_board.py`` (NSE equities) for the detection core only: ``find_zones`` is asset-agnostic
(numpy OHLCV in, zone dicts out) and is reused directly, unmodified. Everything AROUND it is a crypto-
specific rebuild, not an equity copy-paste - see ``CryptoZoneConfig`` for what changed and why, and
``frontend/src/pages/CryptoZoneBoard.tsx`` for the real candlestick chart (same visual language as the
equity Zone Board's ZoneChart.tsx: right-margin label chips, tradeable filter with reason chips, a stated
ranking rule) instead of the old text-only cards.

Decision support, not investment advice. Zones are context, not signals or orders. A rigorous, pre-registered
backtest of this exact mechanism on NSE equities (see reports/2026-12-10-order-block-day-trading.md) found NO
net edge after realistic costs - only a small, real, cost-dwarfed directional bias. This page is a new DISPLAY
surface for the same underlying (weak) signal on a different asset class. It has NOT been separately
backtested for crypto. Its existence is not evidence the signal works better here.
"""
from __future__ import annotations

import threading
import time as _time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto_delta.candles import load_candles, sync_candles, CandleDataError
from app.delta_scanner.universe import fetch_tickers, top_liquid
from app.models.crypto_delta import CryptoCandle
from app.services.zone_board import find_zones, swing_levels, vwap_series, zone_checks, px, pct

DISCLAIMER = ("Decision support, not investment advice. Zones are context, not signals or orders; hypothetical, never real portfolio P&L. "
              "This mechanism was pre-registered and backtested on NSE equities and found to have NO net edge after realistic costs - only a small, "
              "cost-dwarfed directional bias (see reports/2026-12-10-order-block-day-trading.md). It has NOT been separately backtested for crypto; "
              "treat it as unvalidated here.")


@dataclass(frozen=True)
class CryptoZoneConfig:
    """Crypto-specific, NOT the equity ZoneConfig reused unchanged. Each value below is examined on its own
    merits for a 24/7, no-fixed-price-floor, generally-higher-volatility market - some land on the same
    number as equity because the reasoning says they should, not by default.

    impulse_atr/atr_len/break_bars/vol_x: KEPT at the equity values deliberately. ATR already normalises for
    each instrument's own volatility, and 1.5-2.0x ATR displacement over 1-3 impulse bars is the commonly
    published default band for ICT/SMC order-block indicators across forex, crypto AND equities alike (not
    asset-specific) - e.g. community "Auto Order Block" / ICT Order Block indicator defaults use ATR(14) with
    a 1.5-2.0x multiplier regardless of instrument. 1.8 sits in the middle of that band; there is no
    documented reason specific to crypto to move it.
    """
    impulse_atr: float = 1.8
    atr_len: int = 14
    break_bars: int = 5
    back_bars: int = 5
    vol_x: float = 1.5
    bins: int = 26
    min_candles: int = 20            # no trading session to anchor "too early to judge" - a few more warmup candles than equity's 12, cheap on a continuous feed
    max_distance_pct: float = 4.0    # wider than equity's 3.0%: BTC/ETH/SOL routinely move 3-8% in a day vs ~1-2% for a large NSE stock on the same ATR multiple
    level_gap: float = 0.004         # merge S/R within 0.4% (vs equity's 0.25%) - tighter merging double-counts levels in a market with this much noise
    top_n: int = 20
    min_zone_width_atr: float = 0.25
    min_zone_width_pct: float = 0.20     # a bit wider than equity's 0.15%: Delta's own round-trip cost (see round_trip_cost_pct) is itself bigger than equity's ~0.10%
    min_turnover_usd: float = 2_000_000.0  # 24h USD turnover floor; a "top 20 by turnover" coin can still be too thin to fill - no fixed price floor exists for crypto (BTC vs a sub-cent altcoin aren't comparable the way two NSE stocks are)
    between_zones_atr: float = 1.0
    opening_tick_bars: int = 0        # no session open - there is no "opening tick" concept to clip
    opening_tick_atr_mult: float = 3.0
    round_trip_cost_pct: float = 0.118  # Delta India taker 0.05% + 18% GST, both sides, majors tier (confirmed fee schedule, Oct 2026). Thinner alts pay more; not modelled per-coin.


CFG = CryptoZoneConfig()
TOP_N = CFG.top_n
MAX_SPREAD_BPS = Decimal(10)
RESOLUTION = "5m"
LOOKBACK_DAYS = 3
CACHE_SECONDS = 45

_cache: dict[str, Any] = {"at": 0.0, "board": None}
_lock = threading.Lock()


def zone_tradeable(z: dict[str, Any], last: float, turnover_usd: float | None, cfg: CryptoZoneConfig = CFG) -> tuple[bool, list[str]]:
    """Crypto-appropriate tradeable check: percent zone-width floor (no fixed-price floor - crypto prices span
    sub-cent to six figures) and a 24h USD turnover floor instead of equity's ADTV-in-crore. Unknown turnover
    is treated as untradeable, never a free pass, same discipline as the equity version."""
    reasons: list[str] = []
    width = z["hi"] - z["lo"]
    width_pct = (width / last * 100) if last else 0.0
    min_width = max(cfg.min_zone_width_atr * z["atr"] if z["atr"] else 0.0, cfg.min_zone_width_pct / 100 * last)
    if width < min_width:
        reasons.append(f"Zone {width_pct:.2f}% wide, below costs")
    if turnover_usd is None:
        reasons.append("24h turnover unknown")
    elif turnover_usd < cfg.min_turnover_usd:
        reasons.append(f"24h turnover ${turnover_usd:,.0f}, below ${cfg.min_turnover_usd:,.0f}")
    return (len(reasons) == 0, reasons)


def realistic_reward_risk(z: dict[str, Any], last: float, next_price: float | None, cfg: CryptoZoneConfig = CFG) -> float | None:
    """Same construction as the equity realistic_reward_risk: stop = zone far edge minus 0.1xATR (plus for
    bearish), reward net of a real round-trip cost. Uses Delta's own fee schedule (round_trip_cost_pct), not
    the Dhan equity schedule - a different exchange with different fees, not interchangeable."""
    if next_price is None or not z["atr"]:
        return None
    bull = z["direction"] > 0
    stop = z["lo"] - 0.1 * z["atr"] if bull else z["hi"] + 0.1 * z["atr"]
    risk = abs(last - stop)
    if risk <= 0:
        return None
    cost = last * cfg.round_trip_cost_pct / 100
    reward = abs(next_price - last) - cost
    return round(reward / risk, 1) if reward > 0 else None


RANKING_RULE = "Ranked by: checks, then closeness, then liquidity"


def _rank_key(c: dict[str, Any], direction: str) -> tuple[Any, ...]:
    z = c["zones"][direction]
    passed = z.get("passed") or 0
    dist_atr = z.get("distance_atr")
    turnover = c.get("turnover_usd")
    turnover_f = float(turnover) if turnover is not None else None
    return (0 if z.get("tradeable", True) else 1, -passed, dist_atr if dist_atr is not None else float("inf"),
            -turnover_f if turnover_f is not None else float("inf"), c["symbol"])


def mark_between_zones(live: dict[str, Any], cfg: CryptoZoneConfig = CFG) -> None:
    """Same rule as the equity board's A5 fix: a coin with both a bullish and bearish zone within
    between_zones_atr of price is shown once (the nearer zone, marked untradeable with a shared reason),
    not duplicated across both columns."""
    bull, bear = live.get("bullish"), live.get("bearish")
    if bull is None or bear is None:
        return
    ba, be = bull.get("distance_atr"), bear.get("distance_atr")
    if ba is None or be is None or ba > cfg.between_zones_atr or be > cfg.between_zones_atr:
        return
    keep, drop = ("bullish", "bearish") if ba <= be else ("bearish", "bullish")
    live[keep]["tradeable"] = False
    live[keep]["tradeable_reasons"] = ["Between zones: skip"]
    del live[drop]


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
    sync_start = start if stored < COLD_START_FLOOR else now - timedelta(hours=2)
    try:
        sync_candles(db, symbol, RESOLUTION, sync_start, now, now=now)
    except CandleDataError:
        pass
    return load_candles(db, symbol, RESOLUTION, start, now, now=now)


def analyse_coin(db: Session, symbol: str, now: datetime, turnover_usd: float | None, cfg: CryptoZoneConfig = CFG) -> dict[str, Any] | None:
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
    all_zones = []
    for d, zs in zones_all.items():
        bull = d > 0
        for z in zs:
            dist_atr_z = pct(max(0.0, (last - z["hi"]) if bull else (z["lo"] - last)) / z["atr"], 1) if z["atr"] else None
            all_zones.append({
                "direction": "bullish" if bull else "bearish", "lo": px(z["lo"]), "hi": px(z["hi"]), "status": z["status"],
                "zone_index": z["bar"] - start, "impulse_index": z["impulse"] - start, "touch_index": None if z["touch"] is None else z["touch"] - start,
                "impulse_time": times[z["impulse"]].isoformat(), "zone_time": times[z["bar"]].isoformat(),
                "touch_time": None if z["touch"] is None else times[z["touch"]].isoformat(), "age_candles": len(c) - 1 - z["bar"],
                "invalidation": px(z["lo"] if bull else z["hi"]), "atr": px(z["atr"]), "impulse_range": px(z["range"]),
                "range_x_atr": pct(z["range"] / z["atr"]) if z["atr"] else None, "break_level": px(z["break_level"]),
                "volume_x": pct(z["vol_x"]) if z["vol_x"] is not None else None, "distance_atr": dist_atr_z,
            })
        cand = [z for z in zs if z["status"] != "mitigated"]
        if not cand:
            continue
        z = min(cand, key=lambda q: (max(0.0, (last - q["hi"]) if bull else (q["lo"] - last)), -q["bar"]))
        dist_pct = pct(max(0.0, ((last - z["hi"]) if bull else (z["lo"] - last)) / last * 100))
        if dist_pct is not None and dist_pct > cfg.max_distance_pct:
            continue
        nxt = lv["resistance" if bull else "support"]
        next_price = float(nxt[0]["price"]) if nxt else None
        checks = zone_checks(z, last, vw[-1], None, cfg)
        tradeable, reasons = zone_tradeable(z, last, turnover_usd, cfg)
        dist_atr = pct(max(0.0, (last - z["hi"]) if bull else (z["lo"] - last)) / z["atr"], 1) if z["atr"] else None
        live["bullish" if bull else "bearish"] = {
            "direction": "bullish" if bull else "bearish", "lo": px(z["lo"]), "hi": px(z["hi"]), "status": z["status"],
            "zone_index": z["bar"] - start, "impulse_index": z["impulse"] - start,
            "impulse_time": times[z["impulse"]].isoformat(), "zone_time": times[z["bar"]].isoformat(),
            "distance_pct": dist_pct, "distance_atr": dist_atr, "invalidation": px(z["lo"] if bull else z["hi"]),
            "atr": px(z["atr"]), "range_x_atr": pct(z["range"] / z["atr"]) if z["atr"] else None,
            "volume_x": pct(z["vol_x"]) if z["vol_x"] is not None else None, "next_level": nxt[0] if nxt else None,
            "reward_risk": realistic_reward_risk(z, last, next_price, cfg), "checks": checks,
            "passed": sum(1 for x in checks if x["pass"]), "tradeable": tradeable, "tradeable_reasons": reasons,
            "break_level": px(z["break_level"]),
        }
    mark_between_zones(live, cfg)
    # 24h-ago reference (the universal crypto convention - Binance/Delta/CoinMarketCap all quote "24h change"
    # this way; there is no session open to anchor to the way equity does).
    day_ago = now - timedelta(hours=24)
    ref_candidates = [float(c[i]) for i, t in enumerate(times) if t <= day_ago]
    ref_price = ref_candidates[-1] if ref_candidates else float(c[0])
    change_24h_pct = pct((last / ref_price - 1) * 100) if ref_price else None
    path = [{"t": t.isoformat(), "pct": pct((float(cl) / ref_price - 1) * 100, 3) if ref_price else None} for t, cl in zip(times, c) if t > day_ago]
    return {"symbol": symbol, "last": px(last), "vwap": px(vw[-1]), "zones": live, "bars_used": len(candles),
            "window_start": times[0].isoformat(), "window_end": times[-1].isoformat(), "change_24h_pct": change_24h_pct,
            "path_24h": path, "_detail": {"candles": [{"t": times[i].isoformat(), "o": px(o[i]), "h": px(h[i]), "l": px(l[i]), "c": px(c[i]), "v": float(v[i])} for i in range(len(c))],
                                          "vwap_series": [px(x) for x in vw], "zones": all_zones, "levels": lv}}


def build_crypto_board(db: Session, now: datetime | None = None, cfg: CryptoZoneConfig = CFG) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    universe = _universe(now)
    coins: dict[str, Any] = {}
    skipped: list[dict[str, Any]] = []
    for row in universe:
        sym = row["symbol"]
        try:
            res = analyse_coin(db, sym, now, float(row["turnover_usd"]), cfg)
        except Exception as e:  # noqa: BLE001 - one coin's data problem must not take the board down
            skipped.append({"symbol": sym, "reason": "error", "detail": f"{type(e).__name__}: {e}"})
            continue
        if res is None:
            skipped.append({"symbol": sym, "reason": "not_enough_history", "detail": "Fewer stored/fetched 5m candles than the warmup needs."})
            continue
        coins[sym] = {**res, "turnover_usd": row["turnover_usd"], "spread_bps": row["spread_bps"], "funding_rate": row["funding_rate"]}
    bullish = sorted((c for c in coins.values() if "bullish" in c["zones"]), key=lambda c: _rank_key(c, "bullish"))
    bearish = sorted((c for c in coins.values() if "bearish" in c["zones"]), key=lambda c: _rank_key(c, "bearish"))
    leaders = sorted((c for c in coins.values() if c.get("change_24h_pct") is not None), key=lambda c: -c["change_24h_pct"])
    return {"label": DISCLAIMER, "built_at": now.isoformat(), "universe_size": len(universe), "resolution": RESOLUTION,
            "lookback_days": LOOKBACK_DAYS, "ranking_rule": RANKING_RULE,
            "params": {"impulse_atr": cfg.impulse_atr, "atr_len": cfg.atr_len, "break_bars": cfg.break_bars, "back_bars": cfg.back_bars,
                       "max_distance_pct": cfg.max_distance_pct, "min_turnover_usd": cfg.min_turnover_usd, "round_trip_cost_pct": cfg.round_trip_cost_pct},
            "coins": coins, "bullish": bullish, "bearish": bearish, "leaders": leaders[:10], "laggards": leaders[-10:][::-1] if len(leaders) > 10 else [],
            "skipped": skipped}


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
