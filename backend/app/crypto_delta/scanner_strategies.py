"""Backtest versions of the Delta scanner strategies (trend_donchian_4h, momentum_56d, rsi2_daily, ema9_vwap_retest, funding_extreme).

Each is the scanner rule with its constants exposed as parameters; at the default parameters the entries and exits equal the frozen scanner
functions (checked in tests). They produce a target position per completed bar, so they run on the same engine as every other strategy:
decided at a bar's close, filled at the next open, taker fees, slippage, optional ATR stop / take-profit, margin and liquidation.
The scanner's own stop is for sizing only, so the engine stop defaults to 0 (none) here; set it to add one.
Funding history for funding_extreme is supplied by the API through `funding_context` (public Delta data), never invented.
"""
from contextvars import ContextVar
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from app.crypto_delta.candles import Candle
from app.crypto_delta.strategies import RISK_PARAMS, ParamSpec, Strategy
from app.delta_scanner import ema9_vwap
from app.delta_scanner.trend_strategies import _arrays, _rsi

funding_context: ContextVar[pd.DataFrame | None] = ContextVar("funding_context", default=None)   # columns time (epoch s), close (percent per 8 h)

RISK = [ParamSpec("allow_short", "Allow short positions", "bool", True),
        ParamSpec("stop_atr_mult", "Stop distance (× ATR, 0 = none)", "decimal", Decimal("0"), Decimal("0"), Decimal("20")),
        ParamSpec("take_profit_r", "Take profit (× stop distance, 0 = none)", "decimal", Decimal("0"), Decimal("0"), Decimal("20")),
        ParamSpec("atr_period", "ATR period", "int", 14, 2, 100)]
assert [r.key for r in RISK] == [r.key for r in RISK_PARAMS]


def _to_targets(n: int, trades: list[tuple[int, int, int | None]], allow_short: bool) -> list[int]:
    """(entry bar, side, exit bar | None) -> target per bar. The decision for an entry at bar a is made at bar a-1's close."""
    out = [0] * n
    for a, side, b in trades:
        if side < 0 and not allow_short:
            continue
        for j in range(max(a - 1, 0), n if b is None else min(b - 1, n)):
            out[j] = side
    return out


def _donchian(candles: list[Candle], p: dict[str, Any]) -> list[int]:
    _, _, h, lo, c, atr = _arrays(candles)
    n, ne, nx, mult = len(c), p["entry_period"], p["exit_period"], float(p["trail_atr"])
    trades, side, start, best = [], 0, None, 0.0
    for i in range(max(ne, nx, 60), n - 1):
        want = side
        hi_e, lo_e, hi_x, lo_x = h[i - ne:i].max(), lo[i - ne:i].min(), h[i - nx:i].max(), lo[i - nx:i].min()
        if side != 0:
            best = max(best, c[i]) if side > 0 else min(best, c[i])
            trail = best - mult * atr[i] if side > 0 else best + mult * atr[i]
            if (side > 0 and (c[i] < lo_x or c[i] < trail)) or (side < 0 and (c[i] > hi_x or c[i] > trail)):
                want = 0
        if want == 0 and side == 0:
            want = 1 if c[i] > hi_e else -1 if c[i] < lo_e else 0
        if want != side:
            if side != 0 and start is not None:
                trades.append((start, side, i + 1))
            side, start = want, (i + 1 if want != 0 else None)
            best = float(candles[i + 1].open) if want != 0 else 0.0
    if side != 0 and start is not None:
        trades.append((start, side, None))
    return _to_targets(n, trades, p["allow_short"])


def _momentum(candles: list[Candle], p: dict[str, Any]) -> list[int]:
    c = np.array([float(x.close) for x in candles])
    n, k = len(c), p["lookback"]
    trades, side, start = [], 0, None
    for i in range(max(60, k), n - 1):
        want = 1 if c[i] > c[i - k] else -1
        if want != side:
            if side != 0 and start is not None:
                trades.append((start, side, i + 1))
            side, start = want, i + 1
    if side != 0 and start is not None:
        trades.append((start, side, None))
    return _to_targets(n, trades, p["allow_short"])


def _rsi2(candles: list[Candle], p: dict[str, Any]) -> list[int]:
    c = np.array([float(x.close) for x in candles])
    n, trend, ex = len(c), p["trend_ma"], p["exit_ma"]
    ma_t = np.array([c[i - trend + 1:i + 1].mean() if i >= trend - 1 else np.nan for i in range(n)])
    ma_x = np.array([c[max(0, i - ex + 1):i + 1].mean() for i in range(n)])
    r = _rsi(c, p["rsi_period"])
    lo_lvl, hi_lvl = float(p["oversold"]), float(p["overbought"])
    trades, side, start = [], 0, None
    for i in range(60, n - 1):
        if not np.isfinite(ma_t[i]):
            continue
        want = side
        if (side > 0 and c[i] > ma_x[i]) or (side < 0 and c[i] < ma_x[i]):
            want = 0
        elif side == 0:
            want = 1 if (r[i] < lo_lvl and c[i] > ma_t[i]) else -1 if (r[i] > hi_lvl and c[i] < ma_t[i]) else 0
        if want != side:
            if side != 0 and start is not None:
                trades.append((start, side, i + 1))
            side, start = want, (i + 1 if want != 0 else None)
    if side != 0 and start is not None:
        trades.append((start, side, None))
    return _to_targets(n, trades, p["allow_short"])


def _ema9_vwap(candles: list[Candle], p: dict[str, Any]) -> list[int]:
    times = [x.open_time for x in candles]
    o, h, lo, c, v = (np.array([float(getattr(x, k)) for x in candles]) for k in ("open", "high", "low", "close", "volume"))
    e, w = ema9_vwap.ema(c, p["ema_period"]), ema9_vwap.session_vwap(times, h, lo, c, v)
    held = np.sign(e - w)
    for i in range(1, len(held)):
        if held[i] == 0:
            held[i] = held[i - 1]
    cross = np.r_[False, (held[1:] != held[:-1]) & (held[:-1] != 0) & (held[1:] != 0)]
    chop_n, window, n = p["chop_lookback"], p["retest_window"], len(c)
    trades, setup, side, start = [], None, 0, None
    for i in range(chop_n, n - 1):
        if side != 0:
            if (side > 0 and c[i] < e[i]) or (side < 0 and c[i] > e[i]):
                trades.append((start, side, i + 1))
                side, start = 0, None
            continue
        if cross[i]:
            setup = None if bool(cross[i - chop_n:i].any()) else (int(held[i]), i)
            continue
        if setup is None:
            continue
        s, cb = setup
        if i - cb > window or (s > 0 and c[i] < w[i]) or (s < 0 and c[i] > w[i]):
            setup = None
            continue
        touched = lo[i] <= e[i] if s > 0 else h[i] >= e[i]
        through = (c[i] > e[i] and c[i] > w[i]) if s > 0 else (c[i] < e[i] and c[i] < w[i])
        if touched and through:
            side, start, setup = s, i + 1, None
    if side != 0 and start is not None:
        trades.append((start, side, None))
    return _to_targets(n, trades, p["allow_short"])


def _funding(candles: list[Candle], p: dict[str, Any]) -> list[int]:
    fd = funding_context.get()
    if fd is None or len(fd) == 0:
        raise ValueError("Funding history is not available for this window; the funding strategy cannot run without it.")
    from app.delta_lab import round4_d2 as d2
    df = pd.DataFrame({"time": [int(x.open_time.timestamp()) for x in candles], "open": [float(x.open) for x in candles], "high": [float(x.high) for x in candles],
                       "low": [float(x.low) for x in candles], "close": [float(x.close) for x in candles], "volume": [float(x.volume) for x in candles]})
    s = d2.sym_from_frames("", df, fd)
    hold, n = p["hold_bars"], len(candles)
    out, busy = [0] * n, -1
    for e in sorted(d2.f2_funding(s, float(p["funding_percentile"]), p["stall_bars"], hold, 0.0), key=lambda x: x["i"]):
        i = e["i"]
        if i <= busy or (e["side"] < 0 and not p["allow_short"]):
            continue
        for j in range(i, min(i + hold, n)):          # held from the next open through bar i+hold's close, then flat
            out[j] = e["side"]
        busy = i + hold + 1
    return out


def _spec(base: list[ParamSpec]) -> list[ParamSpec]:
    return [*base, *RISK]


SCANNER_STRATEGIES: dict[str, Strategy] = {
    "trend_donchian_4h": Strategy(
        "trend_donchian_4h", "Trend Donchian (4h scanner rule)",
        "Long when the close breaks the prior N-bar high, short on the low; exit on the opposite shorter channel or an ATR trailing stop from the best close. Built for 4h candles.",
        _spec([ParamSpec("entry_period", "Entry channel (bars)", "int", 50, 5, 400), ParamSpec("exit_period", "Exit channel (bars)", "int", 25, 3, 200),
               ParamSpec("trail_atr", "Trailing stop (× ATR)", "decimal", Decimal("3"), Decimal("0.5"), Decimal("20"))]),
        _donchian, lambda p: max(p["entry_period"], 60)),
    "momentum_56d": Strategy(
        "momentum_56d", "Time-series momentum (56-bar return sign)",
        "Hold long while the close is above the close N bars ago, short while below; switch when the sign flips. Built for daily candles.",
        _spec([ParamSpec("lookback", "Lookback (bars)", "int", 56, 2, 400)]),
        _momentum, lambda p: max(p["lookback"], 60)),
    "rsi2_daily": Strategy(
        "rsi2_daily", "RSI-2 pullback with trend filter",
        "Long when the short RSI is oversold and the close is above its long average, short when overbought and below it; exit when the close crosses the short average. Built for daily candles.",
        _spec([ParamSpec("rsi_period", "RSI period", "int", 2, 2, 30), ParamSpec("oversold", "Oversold below", "decimal", Decimal("5"), Decimal("1"), Decimal("49")),
               ParamSpec("overbought", "Overbought above", "decimal", Decimal("95"), Decimal("51"), Decimal("99")),
               ParamSpec("trend_ma", "Trend average (bars)", "int", 200, 20, 400), ParamSpec("exit_ma", "Exit average (bars)", "int", 5, 2, 50)]),
        _rsi2, lambda p: max(p["trend_ma"], 60)),
    "ema9_vwap_retest": Strategy(
        "ema9_vwap_retest", "9 EMA + VWAP retest",
        "After the EMA crosses the daily-reset VWAP (not in chop), enter when a candle retests the EMA and closes beyond both; exit on the first close back through the EMA. Built for 3m candles.",
        _spec([ParamSpec("ema_period", "EMA period", "int", 9, 2, 100), ParamSpec("chop_lookback", "Chop look-back (bars)", "int", 20, 2, 200),
               ParamSpec("retest_window", "Retest window (bars)", "int", 10, 1, 100)]),
        _ema9_vwap, lambda p: p["chop_lookback"] + 5),
    "funding_extreme": Strategy(
        "funding_extreme", "Funding extreme fade",
        "When the funding rate is in its top (bottom) percentile of the last 90 settlements and price has stalled, short (long) for a fixed number of bars. Built for 1h candles; uses Delta's public funding history.",
        _spec([ParamSpec("funding_percentile", "Funding percentile", "decimal", Decimal("0.9"), Decimal("0.5"), Decimal("0.99")),
               ParamSpec("stall_bars", "Stall look-back (bars)", "int", 12, 1, 200), ParamSpec("hold_bars", "Hold (bars)", "int", 48, 1, 500)]),
        _funding, lambda p: p["stall_bars"] + 24),
}
