"""Back test of five public crypto strategies on Delta Exchange India perpetuals (owner request, 18 Dec 2026).

Research only. Hypothetical. Decision support, not investment advice. Nothing here places an order, writes to the database or
touches a live table. Output goes to diagnostics/crypto_strategy_study/ (gitignored), not to reports/.

Strategies (rules as the owner supplied them; where the source does not disclose a rule, the proxy chosen here is written in
RULES below and in the report, and was fixed before any result was read):
  rc_scalper     RC Crypto Scalper v3, 30m: paths A (momentum), B (mean reversion), C (VWAP flow), alone and combined.
                 Stop 0.7 x ATR14, 6R ceiling, breakeven (entry + fees) at 0.7R, ATR trail once 1R, 50-bar time stop,
                 2% risk, position value at most 50% of equity, 5% daily loss halt.
  hf_momentum    Donchian 20 breakout + volume 1.3x + close beyond SMA20 (the public proxy), 4h and 1h:
                 (a) published exits: stop SMA20 -/+ 0.5 ATR, target 4 ATR; (b) fixed 1.76% stop with a small fixed target chosen
                 on the in-sample part only; (c) the alternative trigger, 3-bar momentum > 2% + volume 1.5x, same exits as (b).
  pivotpulse     PivotPulse Scalper proxy, BTC 1m: 5/5 bar pivots scored on 5 equal-weight checks, enter at the next open when the
                 score reaches the threshold (chosen on the in-sample part as the one whose win rate is nearest 60%), 1:1 fixed
                 250-point stop and target, or the source's ATR mode (stop 5 ATR, target 8 ATR); an opposite signal closes the trade.
  fc_momentum    FC BTC Adaptive Momentum 4H proxy (no public rules): ATR-normalised 10-bar momentum crossing its rolling 80th (20th)
                 percentile with price above (below) EMA100; stop 2 ATR, 3 ATR chandelier trail. Low confidence.
  multi_trend    Multi_Trend ETH 15m proxy (no public rules): EMA20 > EMA50 on 15m, 1h EMA50 rising, 4h close above its EMA50,
                 entered when all three first agree; stop 2 ATR, 3 ATR trail, exit when 15m EMA20 crosses back. Notional cap 4x.

Costs: the taker fee from Delta's own product data (+18% GST) on both fills, 1 bp slippage on market fills and 3 bps on stop exits,
take-profit fills at the level. Funding from Delta's own FUNDING:<symbol> hourly series (the hourly value is the 8-hour rate in percent,
so each held hour costs rate/8; a long pays a positive rate). If that series is empty, funding is reported as not modelled.
Fills: signal at a bar's close, fill at the next bar's open; stops and targets checked against each bar's high/low including the entry
bar; both inside one bar = stop first; a gap through a level fills at the open. Breakeven and trailing moves are judged at a bar's close
and apply from the next bar. Split: first 70% of the window in-sample, last 30% out-of-sample, by entry time; one continuous equity.

Run on a machine that can reach api.india.delta.exchange:  python scripts/crypto_strategy_study.py [--refresh]
(set CRYPTO_STUDY_DIR to write the cache and report somewhere other than diagnostics/crypto_strategy_study)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

OUT_DIR = Path(os.environ.get("CRYPTO_STUDY_DIR") or BACKEND.parent / "diagnostics" / "crypto_strategy_study")
GST = 0.18
FALLBACK_TAKER = 0.0005          # used only if Delta's product data cannot be read; the report says so
SLIP_BPS = 1.0
STOP_SLIP_BPS = 3.0
TRAIN_FRACTION = 0.70
DAYS_5M = 1100                   # asks for ~3 years; the report states what Delta actually returned
DAYS_1M = 365
START_EQUITY = 10_000.0

RULES = {
    "rc_scalper": "Trend: EMA9>EMA21>EMA50 (down: reverse). A: on the bar where trend + RSI14 in 50-70 (30-50 short) + volume > 20-bar average first all hold. "
                  "B: ADX14 < 20 (ranging), the prior bar touched the outer Bollinger band (20, 2) at a 20-bar extreme while RSI made a "
                  "higher low (lower high), and this bar closes beyond the prior bar's high (low). C: close crosses the UTC-day VWAP with "
                  "volume > 1.5x average and EMA21 vs EMA50 agreeing. Trail: once the best price is 1R ahead, stop trails 1 ATR behind it.",
    "hf_momentum": "Donchian channel = prior 20 bars' high/low. Variant (b) target chosen on in-sample from 0.75/1/1.5/2% by profit factor (min 30 trades).",
    "pivotpulse": "Score points: RSI14 at the pivot <= 35 (>= 65); EMA21 rising (falling) at confirmation; pivot-bar volume > 20-bar average; "
                  "confirmation bar body >= 0.3 ATR in the trade's direction; pivot at least 1 ATR beyond EMA50. Thresholds tried 3, 4, 5.",
    "fc_momentum": "Momentum = (close - close 10 bars ago) / ATR14; thresholds = its 80th/20th percentile over the prior 200 bars.",
    "multi_trend": "Higher-timeframe values are used only once that 1h/4h bar has closed. 1h EMA50 rising = above its value 3 hours earlier.",
}


# ---------------------------------------------------------------- data
def _fetch(symbol: str, resolution: str, days: int, refresh: bool) -> pd.DataFrame:
    from app.delta_lab.data import RES_SECONDS, fetch_candles

    cache = OUT_DIR / "data" / f"{symbol.replace(':', '_')}_{resolution}_{days}d.pkl"
    if cache.exists() and not refresh:
        return pd.read_pickle(cache)
    end = int(time.time()) // 60 * 60
    df = fetch_candles(symbol, resolution, end - days * 86400, end)
    if len(df):
        df = df.astype({"time": "int64", "open": float, "high": float, "low": float, "close": float, "volume": float})
        df = df[df.time + RES_SECONDS[resolution] <= end].reset_index(drop=True)      # completed candles only
    cache.parent.mkdir(parents=True, exist_ok=True)
    df.to_pickle(cache)
    return df


def resample(df: pd.DataFrame, base: int, seconds: int) -> pd.DataFrame:
    """Aggregate base-resolution candles into complete UTC-aligned bars (a bar missing any base candle is dropped)."""
    g = df.time // seconds * seconds
    out = df.groupby(g).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                            volume=("volume", "sum"), n=("time", "size"))
    out = out[out.n == seconds // base].drop(columns="n").reset_index().rename(columns={"index": "time"})
    out.columns = ["time", "open", "high", "low", "close", "volume"]
    return out.reset_index(drop=True)


def taker_fee(symbol: str) -> tuple[float, str]:
    try:
        from app.delta_lab.data import product_spec
        rate = float(product_spec(symbol)["taker_commission_rate"])
        if 0 < rate < 0.01:
            return rate, "Delta product data"
    except Exception:
        pass
    return FALLBACK_TAKER, "fallback 0.05% (product data unreadable)"


def funding_series(symbol: str, days: int, refresh: bool) -> tuple[np.ndarray, np.ndarray]:
    try:
        f = _fetch(f"FUNDING:{symbol}", "1h", days, refresh)
    except Exception:
        f = pd.DataFrame()
    if f is None or f.empty:
        return np.array([], dtype=np.int64), np.array([], dtype=float)
    return f.time.to_numpy(np.int64), f.close.to_numpy(float) / 100.0


# ---------------------------------------------------------------- indicators (float; research transforms only)
def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - pc).abs(), (df.low - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up, dn = df.high.diff(), -df.low.diff()
    plus = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    a = atr(df, n)
    pdi = 100 * plus.ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / a
    mdi = 100 * minus.ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def day_vwap(df: pd.DataFrame) -> pd.Series:
    day = df.time // 86400
    tp = (df.high + df.low + df.close) / 3
    pv = (tp * df.volume).groupby(day).cumsum()
    vv = df.volume.groupby(day).cumsum()
    return pv / vv.replace(0, np.nan)


def vol_avg(df: pd.DataFrame, n: int = 20) -> pd.Series:
    return df.volume.rolling(n).mean().shift(1)        # average of the prior n bars


def align_higher(base_time: np.ndarray, base_sec: int, hi_time: np.ndarray, hi_sec: int, values: np.ndarray) -> np.ndarray:
    """For each base bar, the latest higher-timeframe value whose bar had CLOSED by the base bar's close (no look-ahead)."""
    hi_close = hi_time + hi_sec
    k = np.searchsorted(hi_close, base_time + base_sec, side="right") - 1
    out = np.full(len(base_time), np.nan)
    ok = k >= 0
    out[ok] = values[k[ok]]
    return out


# ---------------------------------------------------------------- simulator
@dataclass
class Exits:
    stop_kind: str                  # atr | pct | points | level
    stop_value: float = 0.0
    target_kind: str = "none"       # r | pct | atr | points | none
    target_value: float = 0.0
    breakeven_r: float | None = None
    trail_start_r: float | None = None
    trail_atr: float | None = None
    time_stop_bars: int | None = None
    opposite_exit: bool = False


@dataclass
class Sizing:
    risk_pct: float
    max_notional_x: float
    daily_loss_pct: float | None = None


@dataclass
class Costs:
    taker: float
    slip_bps: float = SLIP_BPS
    stop_slip_bps: float = STOP_SLIP_BPS
    fund_t: np.ndarray = field(default_factory=lambda: np.array([], dtype=np.int64))
    fund_v: np.ndarray = field(default_factory=lambda: np.array([], dtype=float))

    @property
    def fee(self) -> float:
        return self.taker * (1 + GST)


def simulate(df: pd.DataFrame, bar_sec: int, signal: np.ndarray, exits: Exits, sizing: Sizing, costs: Costs, atr_v: np.ndarray, *,
             stop_long: np.ndarray | None = None, stop_short: np.ndarray | None = None,
             exit_long: np.ndarray | None = None, exit_short: np.ndarray | None = None) -> dict[str, Any]:
    t = df.time.to_numpy(np.int64)
    o, h, lo, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n = len(t)
    slip, sslip, fee = costs.slip_bps / 1e4, costs.stop_slip_bps / 1e4, costs.fee
    equity = START_EQUITY
    trades: list[dict[str, Any]] = []
    curve = np.empty(n)
    pos: dict[str, Any] | None = None
    pending = 0
    day, day_start, halted = -1, equity, False
    skipped = 0

    def close(i: int, raw: float, reason: str, slipped: float, when: int) -> None:
        nonlocal pos, equity, day_start, halted
        p = pos
        d = p["dir"]
        px = raw * (1 - d * slipped)
        ret = d * (px - p["entry"]) / p["entry"]
        fees = fee * (1 + px / p["entry"])
        funding = 0.0
        if len(costs.fund_t):
            a, b = np.searchsorted(costs.fund_t, [p["t_in"], when])
            funding = d * float(costs.fund_v[a:b].sum()) / 8
        net = ret - fees - funding
        pnl = p["notional"] * net
        equity = max(equity + pnl, 0.0)
        trades.append({"t_in": p["t_in"], "t_out": when, "dir": d, "entry": p["entry"], "exit": px, "reason": reason, "bars": i - p["i"] + 1,
                       "gross_bps": d * (raw - p["raw"]) / p["raw"] * 1e4, "net_bps": net * 1e4, "fees_bps": fees * 1e4, "funding_bps": funding * 1e4,
                       "slip_bps": (d * (p["raw"] - p["entry"]) / p["entry"] + d * (raw - px) / p["entry"]) * 1e4,
                       "r_gross": d * (raw - p["raw"]) / p["dist"], "pnl": pnl, "equity": equity, "notional_x": p["notional"] / p["eq_in"]})
        pos = None
        if sizing.daily_loss_pct and equity < day_start * (1 - sizing.daily_loss_pct / 100):
            halted = True

    for i in range(n):
        d_now = int(t[i] // 86400)
        if d_now != day:
            day, day_start, halted = d_now, equity, False
        if pos is not None and pos["exit_next"]:
            close(i, o[i], pos["exit_next"], slip, int(t[i]))
        if pending and pos is None and not halted and equity > 0:
            d = pending
            raw = o[i]
            a = atr_v[i - 1]
            if exits.stop_kind == "atr":
                dist = exits.stop_value * a
            elif exits.stop_kind == "pct":
                dist = raw * exits.stop_value / 100
            elif exits.stop_kind == "points":
                dist = exits.stop_value
            else:
                lvl = (stop_long if d > 0 else stop_short)[i - 1]
                dist = d * (raw - lvl)
            if not (dist > 0) or not math.isfinite(dist) or not math.isfinite(a):
                skipped += 1
            else:
                entry = raw * (1 + d * slip)
                stop = raw - d * dist
                tk, tv = exits.target_kind, exits.target_value
                target = {"r": raw + d * tv * dist, "pct": raw * (1 + d * tv / 100), "atr": raw + d * tv * a,
                          "points": raw + d * tv, "none": None}[tk]
                notional = min(equity * sizing.risk_pct / 100 / (dist / raw), equity * sizing.max_notional_x)
                pos = {"dir": d, "raw": raw, "entry": entry, "stop": stop, "target": target, "dist": dist, "i": i, "t_in": int(t[i]),
                       "best": raw, "notional": notional, "eq_in": equity, "exit_next": None, "be": False, "trailing": False}
        pending = 0
        if pos is not None:
            d, stop, target = pos["dir"], pos["stop"], pos["target"]
            stop_hit = lo[i] <= stop if d > 0 else h[i] >= stop
            tgt_hit = target is not None and (h[i] >= target if d > 0 else lo[i] <= target)
            if stop_hit:
                gapped = o[i] <= stop if d > 0 else o[i] >= stop
                why = "trail" if pos["trailing"] else "breakeven" if pos["be"] else "stop"
                close(i, o[i] if gapped else stop, why, sslip, int(t[i]) + bar_sec)
            elif tgt_hit:
                gapped = o[i] >= target if d > 0 else o[i] <= target
                close(i, o[i] if gapped else target, "target", 0.0, int(t[i]) + bar_sec)
        if pos is not None:
            d = pos["dir"]
            pos["best"] = max(pos["best"], h[i]) if d > 0 else min(pos["best"], lo[i])
            run_r = d * (pos["best"] - pos["raw"]) / pos["dist"]
            if exits.breakeven_r is not None and not pos["be"] and run_r >= exits.breakeven_r:
                be = pos["raw"] * (1 + d * 2 * fee)
                pos["stop"] = max(pos["stop"], be) if d > 0 else min(pos["stop"], be)
                pos["be"] = True
            if exits.trail_atr is not None and run_r >= (exits.trail_start_r or 0.0) and math.isfinite(atr_v[i]):
                tr = pos["best"] - d * exits.trail_atr * atr_v[i]
                if (d > 0 and tr > pos["stop"]) or (d < 0 and tr < pos["stop"]):
                    pos["stop"] = tr
                    pos["trailing"] = True
            if exits.time_stop_bars and i - pos["i"] + 1 >= exits.time_stop_bars:
                pos["exit_next"] = "time"
            if exits.opposite_exit and signal[i] == -d:
                pos["exit_next"] = "opposite_signal"
            flag = exit_long if d > 0 else exit_short
            if flag is not None and flag[i]:
                pos["exit_next"] = "trend_exit"
        if signal[i] and i < n - 1 and (pos is None or (pos["exit_next"] and signal[i] != pos["dir"])):
            pending = int(signal[i])
        unreal = 0.0
        if pos is not None:
            unreal = pos["notional"] * pos["dir"] * (c[i] - pos["entry"]) / pos["entry"]
        curve[i] = equity + unreal
    if pos is not None and n:
        close(n - 1, c[-1], "end_of_data", slip, int(t[-1]) + bar_sec)
        curve[-1] = equity
    return {"trades": trades, "curve": curve, "time": t, "skipped": skipped}


# ---------------------------------------------------------------- metrics
def metrics(run: dict[str, Any], lo_t: int, hi_t: int) -> dict[str, Any]:
    tr = [x for x in run["trades"] if lo_t <= x["t_in"] < hi_t]
    t, curve = run["time"], run["curve"]
    m = (t >= lo_t) & (t < hi_t)
    months = max((hi_t - lo_t) / (86400 * 30.44), 1e-9)
    out: dict[str, Any] = {"trades": len(tr), "trades_per_month": round(len(tr) / months, 1)}
    if not tr:
        return out
    net = np.array([x["net_bps"] for x in tr])
    gross = np.array([x["gross_bps"] for x in tr])
    wins, losses = net[net > 0], net[net <= 0]
    seg = curve[m]
    start_eq = seg[0] if len(seg) else START_EQUITY
    peak = np.maximum.accumulate(seg) if len(seg) else np.array([START_EQUITY])
    dd = float(np.max((peak - seg) / peak)) * 100 if len(seg) else 0.0
    ret = (seg[-1] / start_eq - 1) * 100 if len(seg) and start_eq > 0 else 0.0
    years = months / 12
    out.update({
        "win_rate_pct": round(len(wins) / len(net) * 100, 1),
        "profit_factor": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else None,
        "avg_win_over_avg_loss": round(float(wins.mean() / -losses.mean()), 2) if len(wins) and len(losses) and losses.mean() < 0 else None,
        "net_bps_per_trade": round(float(net.mean()), 1),
        "t_stat_net": round(float(net.mean() / (net.std(ddof=1) / math.sqrt(len(net)))), 2) if len(net) > 2 and net.std(ddof=1) > 0 else None,
        "gross_bps_per_trade": round(float(gross.mean()), 1),
        "cost_bps_per_trade": round(float(np.mean([x["fees_bps"] + x["slip_bps"] for x in tr])), 1),
        "funding_bps_per_trade": round(float(np.mean([x["funding_bps"] for x in tr])), 2),
        "return_pct": round(ret, 1),
        "cagr_pct": round(((1 + ret / 100) ** (1 / years) - 1) * 100, 1) if years > 0.2 and ret > -100 else None,
        "max_drawdown_pct": round(dd, 1),
        "avg_bars_held": round(float(np.mean([x["bars"] for x in tr])), 1),
        "avg_notional_x_equity": round(float(np.mean([x["notional_x"] for x in tr])), 2),
        "exits": {k: int(v) for k, v in pd.Series([x["reason"] for x in tr]).value_counts().items()},
    })
    return out


def verdict(ins: dict[str, Any], oos: dict[str, Any]) -> str:
    """Edge = positive after costs in BOTH parts, out-of-sample PF >= 1.1 and the out-of-sample mean at least 2 standard errors above zero
    (on a pure random walk this study's own smoke run threw up PF 1.1-1.7 on ~50 trades, so a positive average alone is not enough)."""
    if oos.get("trades", 0) < 30:
        return "too few trades to judge"
    if oos.get("net_bps_per_trade", 0) <= 0 or (oos.get("profit_factor") or 0) < 1:
        return "no edge after costs"
    if ins.get("net_bps_per_trade", 0) > 0 and (oos.get("profit_factor") or 0) >= 1.1 and (oos.get("t_stat_net") or 0) >= 2:
        return "edge after costs (both parts positive, out-of-sample clear of chance)"
    return "positive but could be chance (not proven)"


# ---------------------------------------------------------------- strategies
def rc_signals(df: pd.DataFrame, path: str) -> np.ndarray:
    c = df.close
    e9, e21, e50 = ema(c, 9), ema(c, 21), ema(c, 50)
    r = rsi(c)
    va = vol_avg(df)
    up, dn = (e9 > e21) & (e21 > e50), (e9 < e21) & (e21 < e50)
    sig = pd.Series(0, index=df.index)
    a_long_ok = up & (r > 50) & (r < 70) & (df.volume > va)
    a_short_ok = dn & (r < 50) & (r > 30) & (df.volume > va)
    a_long = a_long_ok & ~a_long_ok.shift(1, fill_value=False)      # fires when the conditions first line up, not on every bar they hold
    a_short = a_short_ok & ~a_short_ok.shift(1, fill_value=False)
    mid = c.rolling(20).mean()
    sd = c.rolling(20).std(ddof=0)
    lower, upper = mid - 2 * sd, mid + 2 * sd
    rng = adx(df) < 20
    low20, high20 = df.low.rolling(20).min(), df.high.rolling(20).max()
    rmin_prior, rmax_prior = r.shift(2).rolling(18).min(), r.shift(2).rolling(18).max()
    b_long = rng & (df.low.shift(1) <= lower.shift(1)) & (df.low.shift(1) <= low20.shift(1)) & (r.shift(1) > rmin_prior) & (c > df.high.shift(1))
    b_short = rng & (df.high.shift(1) >= upper.shift(1)) & (df.high.shift(1) >= high20.shift(1)) & (r.shift(1) < rmax_prior) & (c < df.low.shift(1))
    vw = day_vwap(df)
    same_day = (df.time // 86400) == (df.time.shift(1) // 86400)
    c_long = same_day & (c > vw) & (c.shift(1) <= vw.shift(1)) & (df.volume > 1.5 * va) & (e21 > e50)
    c_short = same_day & (c < vw) & (c.shift(1) >= vw.shift(1)) & (df.volume > 1.5 * va) & (e21 < e50)
    longs = {"A": a_long, "B": b_long, "C": c_long}
    shorts = {"A": a_short, "B": b_short, "C": c_short}
    keys = list(path)
    L = pd.concat([longs[k] for k in keys], axis=1).fillna(False).any(axis=1)
    S = pd.concat([shorts[k] for k in keys], axis=1).fillna(False).any(axis=1)
    sig[L & ~S] = 1
    sig[S & ~L] = -1
    return sig.to_numpy(int)


def hf_signals(df: pd.DataFrame, trigger: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    c = df.close
    sma = c.rolling(20).mean()
    a = atr(df)
    va = vol_avg(df)
    if trigger == "donchian":
        hi, lo = df.high.rolling(20).max().shift(1), df.low.rolling(20).min().shift(1)
        L = (c >= hi) & (df.volume > 1.3 * va) & (c > sma)
        S = (c <= lo) & (df.volume > 1.3 * va) & (c < sma)
    else:
        mom = c / c.shift(3) - 1
        L = (mom > 0.02) & (df.volume > 1.5 * va)
        S = (mom < -0.02) & (df.volume > 1.5 * va)
    sig = np.where(L.fillna(False), 1, np.where(S.fillna(False), -1, 0))
    return sig, (sma - 0.5 * a).to_numpy(float), (sma + 0.5 * a).to_numpy(float)


def pivot_scores(df: pd.DataFrame, left: int = 5, right: int = 5) -> tuple[np.ndarray, np.ndarray]:
    """Signed score at the CONFIRMATION bar (pivot + right bars): +score for a pivot low (buy), -score for a pivot high (sell)."""
    lo, hi = df.low.to_numpy(float), df.high.to_numpy(float)
    c, o = df.close.to_numpy(float), df.open.to_numpy(float)
    v = df.volume.to_numpy(float)
    r = rsi(df.close).to_numpy(float)
    e21 = ema(df.close, 21).to_numpy(float)
    e50 = ema(df.close, 50).to_numpy(float)
    a = atr(df).to_numpy(float)
    va = df.volume.rolling(20).mean().shift(1).to_numpy(float)
    n = len(df)
    w = left + right + 1
    lo_win = np.lib.stride_tricks.sliding_window_view(lo, w) if n >= w else np.empty((0, w))
    hi_win = np.lib.stride_tricks.sliding_window_view(hi, w) if n >= w else np.empty((0, w))
    score = np.zeros(n)
    for j in range(len(lo_win)):
        p, i = j + left, j + left + right
        is_low = lo[p] < lo_win[j, :left].min() and lo[p] <= lo_win[j, left + 1:].min()
        is_high = hi[p] > hi_win[j, :left].max() and hi[p] >= hi_win[j, left + 1:].max()
        if is_low == is_high or not np.isfinite(a[i]) or not np.isfinite(e50[i]) or i < 1:
            continue
        d = 1 if is_low else -1
        pts = 0
        pts += (r[p] <= 35) if d > 0 else (r[p] >= 65)
        pts += (e21[i] > e21[i - 1]) if d > 0 else (e21[i] < e21[i - 1])
        pts += bool(np.isfinite(va[p]) and v[p] > va[p])
        pts += (d * (c[i] - o[i]) >= 0.3 * a[i])
        pts += ((e50[i] - lo[p]) >= a[i]) if d > 0 else ((hi[p] - e50[i]) >= a[i])
        score[i] = d * pts
    return score, a


def fc_signals(df: pd.DataFrame) -> np.ndarray:
    c = df.close
    a = atr(df)
    nm = (c - c.shift(10)) / a
    q80 = nm.shift(1).rolling(200).quantile(0.8)
    q20 = nm.shift(1).rolling(200).quantile(0.2)
    e100 = ema(c, 100)
    L = (nm > q80) & (nm.shift(1) <= q80.shift(1)) & (c > e100)
    S = (nm < q20) & (nm.shift(1) >= q20.shift(1)) & (c < e100)
    return np.where(L.fillna(False), 1, np.where(S.fillna(False), -1, 0))


def multi_trend_signals(m15: pd.DataFrame, h1: pd.DataFrame, h4: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    e20, e50 = ema(m15.close, 20), ema(m15.close, 50)
    h1e = ema(h1.close, 50)
    h1_up = align_higher(m15.time.to_numpy(), 900, h1.time.to_numpy(), 3600, (h1e > h1e.shift(3)).astype(float).where(h1e.shift(3).notna()).to_numpy())
    h1_dn = align_higher(m15.time.to_numpy(), 900, h1.time.to_numpy(), 3600, (h1e < h1e.shift(3)).astype(float).where(h1e.shift(3).notna()).to_numpy())
    h4e = ema(h4.close, 50)
    h4_up = align_higher(m15.time.to_numpy(), 900, h4.time.to_numpy(), 14400, (h4.close > h4e).astype(float).where(h4e.notna()).to_numpy())
    h4_dn = align_higher(m15.time.to_numpy(), 900, h4.time.to_numpy(), 14400, (h4.close < h4e).astype(float).where(h4e.notna()).to_numpy())
    long_ok = pd.Series((e20 > e50).to_numpy() & (h1_up == 1) & (h4_up == 1))
    short_ok = pd.Series((e20 < e50).to_numpy() & (h1_dn == 1) & (h4_dn == 1))
    L = long_ok & ~long_ok.shift(1, fill_value=False)
    S = short_ok & ~short_ok.shift(1, fill_value=False)
    sig = np.where(L, 1, np.where(S, -1, 0))
    cross_dn = ((e20 < e50) & (e20.shift(1) >= e50.shift(1))).to_numpy()
    cross_up = ((e20 > e50) & (e20.shift(1) <= e50.shift(1))).to_numpy()
    return sig, cross_dn, cross_up


# ---------------------------------------------------------------- study
def split_bounds(df: pd.DataFrame, bar_sec: int) -> tuple[int, int, int]:
    t0, t1 = int(df.time.iloc[0]), int(df.time.iloc[-1]) + bar_sec
    return t0, t0 + int((t1 - t0) * TRAIN_FRACTION), t1


def row(name: str, run: dict[str, Any], bounds: tuple[int, int, int], extra: dict[str, Any] | None = None) -> dict[str, Any]:
    t0, cut, t1 = bounds
    ins, oos = metrics(run, t0, cut), metrics(run, cut, t1)
    return {"variant": name, "in_sample": ins, "out_of_sample": oos, "verdict": verdict(ins, oos), "skipped_entries": run["skipped"], **(extra or {})}


def buy_hold(df: pd.DataFrame, bounds: tuple[int, int, int]) -> dict[str, float]:
    t0, cut, t1 = bounds
    c, t = df.close.to_numpy(float), df.time.to_numpy(np.int64)
    a, b = np.searchsorted(t, [cut, t1 - 1])
    return {"in_sample_pct": round((c[a - 1] / c[0] - 1) * 100, 1), "out_of_sample_pct": round((c[min(b, len(c) - 1)] / c[a] - 1) * 100, 1)}


def run_study(refresh: bool) -> dict[str, Any]:
    result: dict[str, Any] = {"generated_utc": pd.Timestamp.now(tz="UTC").isoformat(), "rules": RULES, "data": {}, "strategies": {}}
    data: dict[str, dict[str, pd.DataFrame]] = {}
    costs: dict[str, Costs] = {}
    for sym in ("BTCUSD", "ETHUSD"):
        m5 = _fetch(sym, "5m", DAYS_5M, refresh)
        data[sym] = {"15m": resample(m5, 300, 900), "30m": resample(m5, 300, 1800), "1h": resample(m5, 300, 3600), "4h": resample(m5, 300, 14400)}
        fee, src = taker_fee(sym)
        ft, fv = funding_series(sym, DAYS_5M, refresh)
        costs[sym] = Costs(fee, fund_t=ft, fund_v=fv)
        gaps = int((np.diff(m5.time.to_numpy()) > 300).sum()) if len(m5) else 0
        result["data"][sym] = {"5m_bars": len(m5), "first": pd.to_datetime(m5.time.iloc[0], unit="s").isoformat() if len(m5) else None,
                               "last": pd.to_datetime(m5.time.iloc[-1], unit="s").isoformat() if len(m5) else None, "5m_gaps": gaps,
                               "taker_fee": fee, "fee_source": src, "fee_per_fill_with_gst_bps": round(fee * (1 + GST) * 1e4, 2),
                               "funding_hours": len(ft), "funding": "modelled" if len(ft) else "NOT modelled (series empty)"}
    btc1 = _fetch("BTCUSD", "1m", DAYS_1M, refresh)
    result["data"]["BTCUSD"]["1m_bars"] = len(btc1)
    result["data"]["BTCUSD"]["1m_first"] = pd.to_datetime(btc1.time.iloc[0], unit="s").isoformat() if len(btc1) else None

    # 1. RC Crypto Scalper v3
    rows = []
    for sym in ("BTCUSD", "ETHUSD"):
        df = data[sym]["30m"]
        a = atr(df).to_numpy(float)
        b = split_bounds(df, 1800)
        for path in ("A", "B", "C", "ABC"):
            ex = Exits("atr", 0.7, "r", 6.0, breakeven_r=0.7, trail_start_r=1.0, trail_atr=1.0, time_stop_bars=50)
            run = simulate(df, 1800, rc_signals(df, path), ex, Sizing(2.0, 0.5, 5.0), costs[sym], a)
            rows.append(row(f"{sym} 30m path {path}", run, b, {"buy_hold": buy_hold(df, b)}))
    result["strategies"]["rc_scalper"] = rows

    # 2. HF momentum proxy
    rows = []
    targets = (0.75, 1.0, 1.5, 2.0)
    for sym in ("BTCUSD", "ETHUSD"):
        for tf, sec in (("4h", 14400), ("1h", 3600)):
            df = data[sym][tf]
            a = atr(df).to_numpy(float)
            b = split_bounds(df, sec)
            sig, sl, ss = hf_signals(df, "donchian")
            run = simulate(df, sec, sig, Exits("level", target_kind="atr", target_value=4.0), Sizing(1.0, 3.0), costs[sym], a, stop_long=sl, stop_short=ss)
            rows.append(row(f"{sym} {tf} (a) published exits", run, b, {"buy_hold": buy_hold(df, b)}))
            for trig, label in (("donchian", "(b) 1.76% stop"), ("momentum3", "(c) 3-bar momentum, 1.76% stop")):
                sig2, _, _ = hf_signals(df, trig)
                cands = []
                for tp in targets:
                    rr = simulate(df, sec, sig2, Exits("pct", 1.76, "pct", tp), Sizing(1.0, 3.0), costs[sym], a)
                    ins = metrics(rr, b[0], b[1])
                    cands.append((tp, rr, ins))
                ok = [x for x in cands if x[2].get("trades", 0) >= 30 and x[2].get("profit_factor") is not None]
                tp, rr, _ = max(ok, key=lambda x: x[2]["profit_factor"]) if ok else cands[1]
                rows.append(row(f"{sym} {tf} {label}, target {tp}%", rr, b, {"chosen_on_in_sample": True,
                                                                                    "all_targets_out_of_sample": {str(x[0]): metrics(x[1], b[1], b[2]) for x in cands}}))
    result["strategies"]["hf_momentum"] = rows

    # 3. PivotPulse proxy, BTC 1m
    rows = []
    if len(btc1) > 1000:
        score, a = pivot_scores(btc1)
        b = split_bounds(btc1, 60)
        for mode, ex in (("fixed 250 points 1:1", Exits("points", 250.0, "points", 250.0, opposite_exit=True)),
                         ("ATR mode stop 5 ATR, target 8 ATR", Exits("atr", 5.0, "atr", 8.0, opposite_exit=True))):
            cands = []
            for th in (3, 4, 5):
                sig = np.where(score >= th, 1, np.where(score <= -th, -1, 0))
                rr = simulate(btc1, 60, sig, ex, Sizing(1.0, 5.0), costs["BTCUSD"], a)
                cands.append((th, rr, metrics(rr, b[0], b[1])))
            ok = [x for x in cands if x[2].get("trades", 0) >= 100]
            th, rr, _ = min(ok, key=lambda x: abs(x[2]["win_rate_pct"] - 60)) if ok else cands[0]
            rows.append(row(f"BTCUSD 1m {mode}, threshold {th}", rr, b, {"chosen_on_in_sample": True, "buy_hold": buy_hold(btc1, b),
                                                                         "all_thresholds_out_of_sample": {str(x[0]): metrics(x[1], b[1], b[2]) for x in cands}}))
    result["strategies"]["pivotpulse"] = rows

    # 4. FC adaptive momentum proxy
    rows = []
    for sym in ("BTCUSD", "ETHUSD"):
        df = data[sym]["4h"]
        a = atr(df).to_numpy(float)
        b = split_bounds(df, 14400)
        run = simulate(df, 14400, fc_signals(df), Exits("atr", 2.0, trail_start_r=0.0, trail_atr=3.0), Sizing(1.0, 10.0), costs[sym], a)
        rows.append(row(f"{sym} 4h proxy", run, b, {"buy_hold": buy_hold(df, b)}))
    result["strategies"]["fc_momentum"] = rows

    # 5. Multi-trend proxy
    rows = []
    for sym in ("ETHUSD", "BTCUSD"):
        m15, h1, h4 = data[sym]["15m"], data[sym]["1h"], data[sym]["4h"]
        a = atr(m15).to_numpy(float)
        b = split_bounds(m15, 900)
        sig, xl, xs = multi_trend_signals(m15, h1, h4)
        run = simulate(m15, 900, sig, Exits("atr", 2.0, trail_start_r=0.0, trail_atr=3.0), Sizing(1.0, 4.0), costs[sym], a, exit_long=xl, exit_short=xs)
        rows.append(row(f"{sym} 15m proxy", run, b, {"buy_hold": buy_hold(m15, b)}))
    result["strategies"]["multi_trend"] = rows
    return result


TITLES = {"rc_scalper": "1. RC Crypto Scalper v3", "hf_momentum": "2. High-frequency momentum (Donchian proxy)",
          "pivotpulse": "3. PivotPulse Scalper (proxy)", "fc_momentum": "4. FC BTC Adaptive Momentum 4H (proxy, low confidence)",
          "multi_trend": "5. Multi_Trend ETH 15m (proxy, low confidence)"}


def render(res: dict[str, Any]) -> str:
    out = ["# Crypto strategy study (Delta Exchange India)", "", "Hypothetical back test on Delta's own historical candles. Not advice, not an order, not real P&L.", "",
           f"Generated {res['generated_utc']}. First 70% of each window in-sample, last 30% out-of-sample.", "", "## Data and costs", ""]
    for sym, d in res["data"].items():
        out.append(f"- {sym}: 5m {d['first']} to {d['last']} ({d['5m_bars']} bars, {d['5m_gaps']} gaps); "
                   f"fee per fill incl. GST {d['fee_per_fill_with_gst_bps']} bps ({d['fee_source']}); funding {d['funding']}"
                   + (f"; 1m bars {d['1m_bars']} from {d['1m_first']}" if "1m_bars" in d else ""))
    out += ["", f"Slippage {SLIP_BPS} bp per market fill, {STOP_SLIP_BPS} bps on stop exits.", ""]
    hdr = "| variant | part | trades | /month | win% | PF | avg win/loss | net bps/trade | t | gross bps/trade | cost bps | return % | max DD % |"
    for key, rows in res["strategies"].items():
        out += [f"## {TITLES[key]}", "", f"Proxy rules: {RULES[key]}", "", hdr, "|" + "---|" * 13]
        for r in rows:
            for part in ("in_sample", "out_of_sample"):
                m = r[part]
                out.append(f"| {r['variant']} | {'IS' if part == 'in_sample' else 'OOS'} | {m.get('trades', 0)} | {m.get('trades_per_month', 0)} | "
                           f"{m.get('win_rate_pct', '-')} | {m.get('profit_factor', '-')} | {m.get('avg_win_over_avg_loss', '-')} | "
                           f"{m.get('net_bps_per_trade', '-')} | {m.get('t_stat_net', '-')} | {m.get('gross_bps_per_trade', '-')} | {m.get('cost_bps_per_trade', '-')} | "
                           f"{m.get('return_pct', '-')} | {m.get('max_drawdown_pct', '-')} |")
        out.append("")
        for r in rows:
            bh = r.get("buy_hold")
            out.append(f"- {r['variant']}: **{r['verdict']}**" + (f" (buy and hold IS {bh['in_sample_pct']}%, OOS {bh['out_of_sample_pct']}%)" if bh else ""))
        out.append("")
    out += ["## Not modelled", "", "Order-book depth and queue position, maker rebates, liquidation tiers, partial fills. "
            "Proxies (strategies 2-5) are approximations of undisclosed rules and cannot reproduce the published results."]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="download candles again instead of using the cache")
    args = ap.parse_args()
    res = run_study(args.refresh)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "results.json").write_text(json.dumps(res, indent=1, default=str))
    md = render(res)
    (OUT_DIR / "report.md").write_text(md)
    print(md)
    print(f"\nSaved {OUT_DIR / 'report.md'} and results.json")


if __name__ == "__main__":
    main()
