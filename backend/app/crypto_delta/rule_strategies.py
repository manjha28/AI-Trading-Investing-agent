"""Rule-based crypto strategies with their own exits (breakeven, trailing ATR stop, time stop, opposite-signal exit).

Five strategies Prachi asked for (19 Dec 2026), written from her notes; where a published strategy gives no exact rules the
strategy's description says so and what stands in for it:
  rc_scalper_v3        RC Crypto Scalper v3 (momentum / mean reversion / VWAP flow paths, 0.7 ATR stop, 6R ceiling, trail, 50-bar stop)
  hf_momentum          HF momentum proxy (Donchian breakout + volume + MA filter, or 3-bar momentum; MA-band or fixed % stop)
  pivotpulse           PivotPulse Scalper (scored pivot highs/lows, fixed points or ATR stop/target, optional breakeven)
  fc_adaptive_momentum FC Adaptive Momentum proxy (volatility-adjusted momentum vs its own recent percentiles, ATR stop + trail)
  multi_trend          Multi_Trend proxy (EMA 20/50 with 1h and 4h trend filters built from the same candles, ATR stop + trail)

Signals use float indicators (pandas) on completed bars only; a signal at bar i's close fills at bar i+1's open. Every price,
stop, target and P&L in the engine is Decimal, and the result has the same shape as backtest.run_backtest (same fees, slippage,
isolated margin, liquidation and sizing rules), so the Crypto Lab page shows it like any other strategy. Hypothetical only.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Callable

import numpy as np
import pandas as pd

from app.crypto_delta.backtest import (CENT, EQUITY_POINTS, MAX_BARS, ZERO, ContractSpec, _money, _plain, funding_rate_in_bar,
                                       sizing_contracts)
from app.crypto_delta.candles import RESOLUTION_SECONDS, Candle
from app.crypto_delta.indicators import atr_series
from app.crypto_delta.strategies import ParamSpec, Strategy

D = Decimal


# ---------------------------------------------------------------- signal + exit description
@dataclass
class Signals:
    entry: list[int]                                   # +1 / -1 decided at this bar's close, 0 = nothing
    exit_long: list[bool]                              # close a long at the next open
    exit_short: list[bool]
    stop_long: list[Decimal | None] | None = None      # for stop_kind "level": the stop a long entry signalled here would use
    stop_short: list[Decimal | None] | None = None


@dataclass(frozen=True)
class Exits:
    stop_kind: str                  # atr | pct | points | level
    stop_value: Decimal             # ATR multiple, percent of entry, or price points
    target_kind: str = "none"       # none | r | pct | atr | points
    target_value: Decimal = ZERO
    breakeven_r: Decimal = ZERO     # move the stop to entry + round-trip fees once price has gone this many R ahead (0 = off)
    trail_atr: Decimal = ZERO       # trail the stop this many ATR behind the best price (0 = off)
    trail_start_r: Decimal = ZERO   # ... once price has gone this many R ahead
    max_hold_bars: int = 0          # close at the next open after this many bars (0 = off)
    opposite_exit: bool = False     # an opposite entry signal closes the trade and opens the other side
    max_margin_pct: Decimal = ZERO  # cap the margin per trade at this % of equity (0 = no cap)
    daily_loss_pct: Decimal = ZERO  # no new entries for the rest of the UTC day once the day's realised loss reaches this % (0 = off)


Builder = Callable[[list[Candle], dict[str, Any], str], tuple[Signals, Exits]]


# ---------------------------------------------------------------- float indicators (signals only)
def _frame(candles: list[Candle]) -> pd.DataFrame:
    return pd.DataFrame({
        "time": [int(c.open_time.timestamp()) for c in candles],
        "open": [float(c.open) for c in candles], "high": [float(c.high) for c in candles],
        "low": [float(c.low) for c in candles], "close": [float(c.close) for c in candles],
        "volume": [float(c.volume) for c in candles],
    })


def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _rsi(c: pd.Series, n: int) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def _atr(df: pd.DataFrame, n: int) -> pd.Series:
    pc = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - pc).abs(), (df.low - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def _adx(df: pd.DataFrame, n: int) -> pd.Series:
    up, dn = df.high.diff(), -df.low.diff()
    plus = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    minus = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    a = _atr(df, n)
    pdi = 100 * plus.ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / a
    mdi = 100 * minus.ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def _vol_avg(df: pd.DataFrame, n: int = 20) -> pd.Series:
    return df.volume.rolling(n).mean().shift(1)           # average of the prior n bars


def _day_vwap(df: pd.DataFrame) -> pd.Series:
    day = df.time // 86400
    tp = (df.high + df.low + df.close) / 3
    return (tp * df.volume).groupby(day).cumsum() / df.volume.groupby(day).cumsum().replace(0, np.nan)


def _first(cond: pd.Series) -> pd.Series:
    cond = cond.fillna(False).astype(bool)
    return cond & ~cond.shift(1, fill_value=False)


def _entries(longs: pd.Series, shorts: pd.Series, allow_short: bool) -> list[int]:
    L, S = longs.fillna(False).astype(bool).to_numpy(), shorts.fillna(False).astype(bool).to_numpy()
    if not allow_short:
        S = np.zeros_like(S)
    return np.where(L & ~S, 1, np.where(S & ~L, -1, 0)).astype(int).tolist()


def _resample(df: pd.DataFrame, base: int, seconds: int) -> pd.DataFrame:
    """Complete UTC-aligned higher-timeframe bars built from the run's own candles (a bar missing any candle is dropped)."""
    g = df.time // seconds * seconds
    out = df.groupby(g).agg(close=("close", "last"), n=("time", "size"))
    out = out[out.n == seconds // base].drop(columns="n")
    out.index.name = "time"
    return out.reset_index()


def _align_higher(base_time: np.ndarray, base_sec: int, hi_time: np.ndarray, hi_sec: int, values: np.ndarray) -> np.ndarray:
    """For each base bar, the latest higher-timeframe value whose bar had CLOSED by the base bar's close (no look-ahead)."""
    k = np.searchsorted(hi_time + hi_sec, base_time + base_sec, side="right") - 1
    out = np.full(len(base_time), np.nan)
    ok = k >= 0
    out[ok] = values[k[ok]]
    return out


def _sma_dec(values: list[Decimal], n: int) -> list[Decimal | None]:
    out: list[Decimal | None] = [None] * len(values)
    total = ZERO
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / D(n)
    return out


def _none_flags(n: int) -> list[bool]:
    return [False] * n


# ---------------------------------------------------------------- the five strategies
def _rc_scalper(candles: list[Candle], p: dict[str, Any], resolution: str) -> tuple[Signals, Exits]:
    if not p["ema_fast"] < p["ema_mid"] < p["ema_slow"]:
        raise ValueError("RC Scalper needs fast EMA < middle EMA < slow EMA.")
    if not (p["use_momentum"] or p["use_mean_reversion"] or p["use_vwap"]):
        raise ValueError("Switch on at least one of the momentum, mean reversion and VWAP paths.")
    df = _frame(candles)
    c = df.close
    e1, e2, e3 = _ema(c, p["ema_fast"]), _ema(c, p["ema_mid"]), _ema(c, p["ema_slow"])
    r = _rsi(c, p["rsi_period"])
    va = _vol_avg(df)
    up, dn = (e1 > e2) & (e2 > e3), (e1 < e2) & (e2 < e3)
    no = pd.Series(False, index=df.index)
    longs, shorts = no.copy(), no.copy()
    if p["use_momentum"]:          # A: trend + RSI in its band + above-average volume, on the bar these first line up
        longs |= _first(up & (r > 50) & (r < 70) & (df.volume > va))
        shorts |= _first(dn & (r < 50) & (r > 30) & (df.volume > va))
    if p["use_mean_reversion"]:    # B: ranging market, prior bar at the outer band and a 20-bar extreme with RSI divergence, then a reversal close
        bb, k = p["bb_period"], float(p["bb_std"])
        mid, sd = c.rolling(bb).mean(), c.rolling(bb).std(ddof=0)
        lower, upper = mid - k * sd, mid + k * sd
        ranging = _adx(df, 14) < float(p["adx_max"])
        low_n, high_n = df.low.rolling(bb).min(), df.high.rolling(bb).max()
        rmin, rmax = r.shift(2).rolling(bb - 2).min(), r.shift(2).rolling(bb - 2).max()
        longs |= (ranging & (df.low.shift(1) <= lower.shift(1)) & (df.low.shift(1) <= low_n.shift(1)) & (r.shift(1) > rmin) & (c > df.high.shift(1))).fillna(False)
        shorts |= (ranging & (df.high.shift(1) >= upper.shift(1)) & (df.high.shift(1) >= high_n.shift(1)) & (r.shift(1) < rmax) & (c < df.low.shift(1))).fillna(False)
    if p["use_vwap"]:              # C: close crosses the UTC-day VWAP on heavy volume with the middle/slow EMAs agreeing
        vw = _day_vwap(df)
        same_day = (df.time // 86400) == (df.time.shift(1) // 86400)
        heavy = df.volume > float(p["vwap_volume_mult"]) * va
        longs |= (same_day & (c > vw) & (c.shift(1) <= vw.shift(1)) & heavy & (e2 > e3)).fillna(False)
        shorts |= (same_day & (c < vw) & (c.shift(1) >= vw.shift(1)) & heavy & (e2 < e3)).fillna(False)
    n = len(candles)
    sig = Signals(_entries(longs, shorts, p["allow_short"]), _none_flags(n), _none_flags(n))
    return sig, Exits("atr", p["stop_atr_mult"], "r" if p["take_profit_r"] > 0 else "none", p["take_profit_r"],
                      breakeven_r=p["breakeven_r"], trail_atr=p["trail_atr_mult"], trail_start_r=p["trail_start_r"],
                      max_hold_bars=p["max_hold_bars"], max_margin_pct=p["max_margin_pct"], daily_loss_pct=p["daily_loss_pct"])


def _hf_momentum(candles: list[Candle], p: dict[str, Any], resolution: str) -> tuple[Signals, Exits]:
    df = _frame(candles)
    c = df.close
    va = _vol_avg(df)
    if p["trigger_mode"] == 0:     # Donchian breakout of the prior N bars, volume filter, close on the right side of the MA
        sma = c.rolling(p["ma_period"]).mean()
        hi, lo = df.high.rolling(p["channel_period"]).max().shift(1), df.low.rolling(p["channel_period"]).min().shift(1)
        heavy = df.volume > float(p["volume_mult"]) * va
        longs, shorts = (c >= hi) & heavy & (c > sma), (c <= lo) & heavy & (c < sma)
    else:                          # 3-bar momentum beyond ±X% with heavy volume
        mom = c / c.shift(3) - 1
        heavy = df.volume > float(p["momentum_volume_mult"]) * va
        x = float(p["momentum_pct"]) / 100
        longs, shorts = (mom > x) & heavy, (mom < -x) & heavy
    n = len(candles)
    sig = Signals(_entries(longs, shorts, p["allow_short"]), _none_flags(n), _none_flags(n))
    if p["stop_mode"] == 0:        # stop at the MA minus (plus) k ATR, measured at the signal bar
        sma_d = _sma_dec([cd.close for cd in candles], p["ma_period"])
        atr_d = atr_series([cd.high for cd in candles], [cd.low for cd in candles], [cd.close for cd in candles], p["atr_period"])
        k = p["stop_ma_atr"]
        sig.stop_long = [m - k * a if m is not None and a is not None else None for m, a in zip(sma_d, atr_d)]
        sig.stop_short = [m + k * a if m is not None and a is not None else None for m, a in zip(sma_d, atr_d)]
        stop = ("level", ZERO)
    else:
        stop = ("pct", p["stop_pct"])
    target = ("atr", p["target_atr"]) if p["target_mode"] == 0 else ("pct", p["target_pct"])
    if target[1] == 0:
        target = ("none", ZERO)
    return sig, Exits(stop[0], stop[1], target[0], target[1], max_hold_bars=p["max_hold_bars"])


def _pivotpulse(candles: list[Candle], p: dict[str, Any], resolution: str) -> tuple[Signals, Exits]:
    df = _frame(candles)
    left, right = p["left_bars"], p["right_bars"]
    lo, hi = df.low.to_numpy(float), df.high.to_numpy(float)
    c, o, v = df.close.to_numpy(float), df.open.to_numpy(float), df.volume.to_numpy(float)
    r = _rsi(df.close, 14).to_numpy(float)
    e_t = _ema(df.close, p["ema_trend"]).to_numpy(float)
    e_a = _ema(df.close, p["ema_anchor"]).to_numpy(float)
    a = _atr(df, p["atr_period"]).to_numpy(float)
    va = df.volume.rolling(20).mean().shift(1).to_numpy(float)
    n = len(df)
    rsi_lo, rsi_hi, body, stretch = float(p["rsi_low"]), float(p["rsi_high"]), float(p["body_atr"]), float(p["stretch_atr"])
    entry = [0] * n
    for piv in range(left, n - right):
        i = piv + right                      # the pivot is known only once `right` later bars have closed
        is_low = lo[piv] < lo[piv - left:piv].min() and lo[piv] <= lo[piv + 1:i + 1].min()
        is_high = hi[piv] > hi[piv - left:piv].max() and hi[piv] >= hi[piv + 1:i + 1].max()
        if is_low == is_high or not np.isfinite(a[i]) or not np.isfinite(e_a[i]) or i < 1:
            continue
        d = 1 if is_low else -1
        if d < 0 and not p["allow_short"]:
            continue
        pts = int((r[piv] <= rsi_lo) if d > 0 else (r[piv] >= rsi_hi))
        pts += int((e_t[i] > e_t[i - 1]) if d > 0 else (e_t[i] < e_t[i - 1]))
        pts += int(bool(np.isfinite(va[piv]) and v[piv] > va[piv]))
        pts += int(d * (c[i] - o[i]) >= body * a[i])
        pts += int(((e_a[i] - lo[piv]) >= stretch * a[i]) if d > 0 else ((hi[piv] - e_a[i]) >= stretch * a[i]))
        if pts >= p["min_score"]:
            entry[i] = d
    sig = Signals(entry, _none_flags(n), _none_flags(n))
    if p["exit_mode"] == 0:
        stop, target = ("points", p["stop_points"]), ("points", p["target_points"])
        ratio = p["target_points"] / p["stop_points"]
    else:
        stop, target = ("atr", p["stop_atr"]), ("atr", p["target_atr"])
        ratio = p["target_atr"] / p["stop_atr"]
    be = p["breakeven_pct_of_target"] / D(100) * ratio if p["breakeven_pct_of_target"] > 0 else ZERO
    return sig, Exits(stop[0], stop[1], target[0], target[1], breakeven_r=be, opposite_exit=p["opposite_exit"])


def _fc_adaptive(candles: list[Candle], p: dict[str, Any], resolution: str) -> tuple[Signals, Exits]:
    if not p["lower_pct"] < p["upper_pct"]:
        raise ValueError("The lower percentile must be below the upper percentile.")
    df = _frame(candles)
    c = df.close
    nm = (c - c.shift(p["momentum_bars"])) / _atr(df, p["atr_period"])
    hi = nm.shift(1).rolling(p["window"]).quantile(float(p["upper_pct"]) / 100)
    lo = nm.shift(1).rolling(p["window"]).quantile(float(p["lower_pct"]) / 100)
    trend = _ema(c, p["ema_period"])
    longs = (nm > hi) & (nm.shift(1) <= hi.shift(1)) & (c > trend)
    shorts = (nm < lo) & (nm.shift(1) >= lo.shift(1)) & (c < trend)
    n = len(candles)
    sig = Signals(_entries(longs, shorts, p["allow_short"]), _none_flags(n), _none_flags(n))
    return sig, Exits("atr", p["stop_atr_mult"], "r" if p["take_profit_r"] > 0 else "none", p["take_profit_r"],
                      trail_atr=p["trail_atr_mult"], trail_start_r=p["trail_start_r"], max_hold_bars=p["max_hold_bars"])


def _multi_trend(candles: list[Candle], p: dict[str, Any], resolution: str) -> tuple[Signals, Exits]:
    base = RESOLUTION_SECONDS[resolution]
    if base > 3600 or 3600 % base:
        raise ValueError("Multi_Trend builds its 1h and 4h filters from the run's candles, so pick 1h candles or smaller.")
    if not p["ema_fast"] < p["ema_slow"]:
        raise ValueError("Fast EMA must be shorter than the slow EMA.")
    df = _frame(candles)
    t = df.time.to_numpy()
    e_f, e_s = _ema(df.close, p["ema_fast"]), _ema(df.close, p["ema_slow"])
    h1 = _resample(df, base, 3600)
    h1e = _ema(h1.close, p["h1_ema"])
    k = p["h1_slope_bars"]
    h1_up = _align_higher(t, base, h1.time.to_numpy(), 3600, (h1e > h1e.shift(k)).astype(float).where(h1e.shift(k).notna()).to_numpy())
    h1_dn = _align_higher(t, base, h1.time.to_numpy(), 3600, (h1e < h1e.shift(k)).astype(float).where(h1e.shift(k).notna()).to_numpy())
    h4 = _resample(df, base, 14400)
    h4e = _ema(h4.close, p["h4_ema"])
    h4_up = _align_higher(t, base, h4.time.to_numpy(), 14400, (h4.close > h4e).astype(float).where(h4e.notna()).to_numpy())
    h4_dn = _align_higher(t, base, h4.time.to_numpy(), 14400, (h4.close < h4e).astype(float).where(h4e.notna()).to_numpy())
    long_ok = pd.Series((e_f > e_s).to_numpy() & (h1_up == 1) & (h4_up == 1))
    short_ok = pd.Series((e_f < e_s).to_numpy() & (h1_dn == 1) & (h4_dn == 1))
    n = len(candles)
    sig = Signals(_entries(_first(long_ok), _first(short_ok), p["allow_short"]), _none_flags(n), _none_flags(n))
    if p["exit_on_cross"]:
        sig.exit_long = ((e_f < e_s) & (e_f.shift(1) >= e_s.shift(1))).fillna(False).tolist()
        sig.exit_short = ((e_f > e_s) & (e_f.shift(1) <= e_s.shift(1))).fillna(False).tolist()
    return sig, Exits("atr", p["stop_atr_mult"], "r" if p["take_profit_r"] > 0 else "none", p["take_profit_r"],
                      trail_atr=p["trail_atr_mult"], trail_start_r=p["trail_start_r"])


BUILDERS: dict[str, Builder] = {
    "rc_scalper_v3": _rc_scalper, "hf_momentum": _hf_momentum, "pivotpulse": _pivotpulse,
    "fc_adaptive_momentum": _fc_adaptive, "multi_trend": _multi_trend,
}


# ---------------------------------------------------------------- engine
@dataclass
class _Pos:
    direction: int
    entry_price: Decimal
    entry_time: datetime
    entry_index: int
    entry_fee: Decimal
    stop: Decimal
    target: Decimal | None
    risk: Decimal                 # initial stop distance (1R)
    contracts: Decimal
    margin: Decimal
    maintenance: Decimal
    liq_price: Decimal | None
    notional: Decimal
    best: Decimal                 # best price reached since entry
    be_done: bool = False
    trailed: bool = False
    funding: Decimal = ZERO


def run_rule_backtest(
    candles: list[Candle], resolution: str, strategy: Strategy, params: dict[str, Any], spec: ContractSpec, *,
    initial_capital: Decimal, contracts: Decimal, slippage_bps: Decimal,
    leverage: Decimal | None = None, sizing_mode: str = "contracts", sizing_value: Decimal | None = None,
    funding: dict[int, Decimal] | None = None, fee_multiplier: Decimal = D(1), entries_from: datetime | None = None,
) -> dict[str, Any]:
    """entries_from: no position is opened on a bar before this time (a forward test uses earlier bars for indicators only)."""
    if len(candles) > MAX_BARS:
        raise ValueError(f"At most {MAX_BARS} bars per backtest.")
    if sizing_mode not in ("contracts", "notional_usd", "risk_pct", "margin_pct"):
        raise ValueError("sizing_mode must be contracts, notional_usd, risk_pct or margin_pct.")
    if sizing_mode != "contracts" and (sizing_value is None or sizing_value <= 0):
        raise ValueError("A positive sizing value is required.")
    sig, ex = BUILDERS[strategy.id](candles, params, resolution)
    n = len(candles)
    step = timedelta(seconds=RESOLUTION_SECONDS[resolution])
    atr = atr_series([c.high for c in candles], [c.low for c in candles], [c.close for c in candles], params.get("atr_period", 14))
    slip = slippage_bps / D(10000)
    fee_rate, cv = spec.taker_fee * fee_multiplier, spec.contract_value
    margin_model = spec.initial_margin_pct is not None and spec.maintenance_margin_pct is not None
    mm_rate = liq_distance = penalty_factor = ZERO
    if margin_model:
        leverage = leverage if leverage is not None else min(D(10), spec.max_leverage or D(10))
        if leverage < 1 or (spec.max_leverage is not None and leverage > spec.max_leverage):
            raise ValueError(f"Leverage must be between 1 and {_plain(spec.max_leverage) if spec.max_leverage else 1} for {spec.symbol}.")
        mm_rate = spec.maintenance_margin_pct / D(100)
        liq_distance = D(1) / leverage - mm_rate
        if liq_distance <= 0:
            raise ValueError("This leverage leaves no room above the maintenance margin.")
        penalty_factor = spec.liquidation_penalty_factor or ZERO

    def tick(price: Decimal) -> Decimal:
        if not spec.tick_size or spec.tick_size <= 0:
            return price
        return (price / spec.tick_size).quantize(D(1), rounding=ROUND_HALF_EVEN) * spec.tick_size

    def fee_on(price: Decimal, qty: Decimal) -> Decimal:
        return qty * cv * price * fee_rate

    pos: _Pos | None = None
    pending_exit: str | None = None
    pending_entry = 0
    realized = ZERO
    trades: list[dict[str, Any]] = []
    equity: list[tuple[datetime, Decimal]] = []
    counts = dict(in_market=0, no_atr=0, margin=0, size=0, bad_stop=0, liquidations=0, gaps=0, halted=0)
    max_notional = max_margin = ZERO
    day, day_start_equity, day_realized = None, initial_capital, ZERO

    def close(price: Decimal, when: datetime, index: int, reason: str) -> None:
        nonlocal pos, realized, day_realized
        assert pos is not None
        qty = pos.contracts
        gross = pos.direction * (price - pos.entry_price) * qty * cv
        fees = pos.entry_fee + fee_on(price, qty)
        paid_funding = pos.funding
        if reason == "liquidated":
            gross = -(pos.margin - pos.maintenance)
            fees += penalty_factor * pos.maintenance
            counts["liquidations"] += 1
        net = gross - fees - paid_funding
        realized += net
        day_realized += net
        trades.append({
            "side": "long" if pos.direction > 0 else "short",
            "contracts": _plain(qty), "notional_usd": _money(pos.notional), "margin_used": _money(pos.margin) if margin_model else None,
            "leverage": _plain(leverage) if margin_model else None,
            "entry_time": pos.entry_time.isoformat(), "exit_time": when.isoformat(),
            "entry_price": str(tick(pos.entry_price)), "exit_price": str(tick(price)),
            "initial_stop": str(tick(pos.entry_price - pos.direction * pos.risk)),
            "stop_at_exit": str(tick(pos.stop)), "target": str(tick(pos.target)) if pos.target is not None else None,
            "gross_pnl": _money(gross), "fees": _money(fees), "funding": _money(paid_funding), "net_pnl": _money(net),
            "exit_reason": reason, "bars_held": max(index - pos.entry_index, 0), "_net": net,
        })
        pos = None

    def open_position(i: int, side: int) -> None:
        nonlocal pos, max_notional, max_margin
        candle = candles[i]
        price = candle.open * (D(1) + side * slip)
        a = atr[i - 1] if i > 0 else None
        if ex.stop_kind == "atr":
            if a is None:
                counts["no_atr"] += 1
                return
            distance = ex.stop_value * a
        elif ex.stop_kind == "pct":
            distance = price * ex.stop_value / D(100)
        elif ex.stop_kind == "points":
            distance = ex.stop_value
        else:
            levels = sig.stop_long if side > 0 else sig.stop_short
            level = levels[i - 1] if levels is not None and i > 0 else None
            if level is None:
                counts["no_atr"] += 1
                return
            distance = side * (price - level)
        if distance <= 0:
            counts["bad_stop"] += 1          # the stop would sit on the wrong side of the entry price
            return
        tv = ex.target_value
        target_dist = {"r": tv * distance, "pct": price * tv / D(100), "points": tv,
                       "atr": tv * a if a is not None else None}.get(ex.target_kind) if tv > 0 else None
        balance = initial_capital + realized
        blocked = False
        qty = sizing_contracts(sizing_mode, sizing_value, contracts, balance, price, cv, distance, leverage if margin_model else None)
        if ex.max_margin_pct > 0:
            cap_notional = balance * ex.max_margin_pct / D(100) * (leverage if margin_model else D(1))
            qty = min(qty, (cap_notional / (cv * price)).to_integral_value(rounding="ROUND_FLOOR"))
        if margin_model:
            affordable = (balance / (cv * price * (D(1) / leverage + fee_rate))).to_integral_value(rounding="ROUND_FLOOR")
            if qty > affordable:
                if sizing_mode == "contracts" and ex.max_margin_pct <= 0:
                    qty, blocked = ZERO, True
                    counts["margin"] += 1
                else:
                    qty = affordable
            if spec.position_size_limit and qty > spec.position_size_limit:
                qty = D(spec.position_size_limit)
        if qty < 1:
            if not blocked:
                counts["size"] += 1
            return
        notional = qty * cv * price
        margin = notional / leverage if margin_model else ZERO
        pos = _Pos(side, price, candle.open_time, i, fee_on(price, qty), price - side * distance,
                   price + side * target_dist if target_dist else None, distance, qty, margin,
                   notional * mm_rate if margin_model else ZERO,
                   price * (D(1) - side * liq_distance) if margin_model else None, notional, price)
        max_notional, max_margin = max(max_notional, notional), max(max_margin, margin)

    for i, candle in enumerate(candles):
        today = candle.open_time.date()
        if today != day:
            day, day_realized = today, ZERO
            day_start_equity = initial_capital + realized
        if i > 0 and candle.open_time - candles[i - 1].open_time > step:
            if pos is not None:
                close(candles[i - 1].close, candles[i - 1].open_time + step, i - 1, "data_gap")
                counts["gaps"] += 1
            pending_exit, pending_entry = None, 0
        if pending_exit is not None and pos is not None:
            close(candle.open * (D(1) - pos.direction * slip), candle.open_time, i, pending_exit)
        pending_exit = None
        if pending_entry and pos is None and entries_from is not None and candle.open_time < entries_from:
            pending_entry = 0
        if pending_entry and pos is None:
            if ex.daily_loss_pct > 0 and -day_realized >= day_start_equity * ex.daily_loss_pct / D(100):
                counts["halted"] += 1
            else:
                open_position(i, pending_entry)
        pending_entry = 0
        if pos is not None:
            d = pos.direction
            stop_hit = candle.low <= pos.stop if d > 0 else candle.high >= pos.stop
            target_hit = pos.target is not None and (candle.high >= pos.target if d > 0 else candle.low <= pos.target)
            liq_hit = pos.liq_price is not None and (candle.low <= pos.liq_price if d > 0 else candle.high >= pos.liq_price)
            if liq_hit and stop_hit and pos.liq_price is not None:
                stop_first = pos.stop >= pos.liq_price if d > 0 else pos.stop <= pos.liq_price
                liq_hit, stop_hit = (not stop_first), stop_first
            if liq_hit:
                gapped = candle.open <= pos.liq_price if d > 0 else candle.open >= pos.liq_price
                close(candle.open if gapped else pos.liq_price, candle.open_time, i, "liquidated")
            elif stop_hit:
                gapped = candle.open <= pos.stop if d > 0 else candle.open >= pos.stop
                reason = "trailing_stop" if pos.trailed else "breakeven" if pos.be_done else "stop"
                close((candle.open if gapped else pos.stop) * (D(1) - d * slip), candle.open_time, i, reason)
            elif target_hit:
                gapped = candle.open >= pos.target if d > 0 else candle.open <= pos.target
                close(candle.open if gapped else pos.target, candle.open_time, i, "target")
        if pos is not None:              # end-of-bar management, effective from the next bar
            d = pos.direction
            pos.best = max(pos.best, candle.high) if d > 0 else min(pos.best, candle.low)
            run_r = d * (pos.best - pos.entry_price) / pos.risk
            if ex.breakeven_r > 0 and not pos.be_done and run_r >= ex.breakeven_r:
                be = pos.entry_price * (D(1) + d * 2 * fee_rate)          # entry plus the round-trip fees
                if (be - pos.stop) * d > 0:
                    pos.stop = be
                pos.be_done = True
            if ex.trail_atr > 0 and run_r >= ex.trail_start_r and atr[i] is not None:
                trail = pos.best - d * ex.trail_atr * atr[i]
                if (trail - pos.stop) * d > 0:
                    pos.stop, pos.trailed = trail, True
        if pos is not None:
            rate = funding_rate_in_bar(funding, candle.open_time, step)
            if rate:
                pos.funding += pos.direction * pos.contracts * cv * candle.close * rate / D(8)
            counts["in_market"] += 1
            unrealized = pos.direction * (candle.close - pos.entry_price) * pos.contracts * cv
            if margin_model:
                unrealized = max(unrealized, -(pos.margin - pos.maintenance))
            unrealized -= pos.entry_fee + pos.funding
        else:
            unrealized = ZERO
        equity.append((candle.open_time, initial_capital + realized + unrealized))
        if i >= n - 1:
            continue
        signal = sig.entry[i]
        if pos is not None:
            d = pos.direction
            if ex.max_hold_bars and i - pos.entry_index + 1 >= ex.max_hold_bars:
                pending_exit = "time"
            elif (sig.exit_long[i] if d > 0 else sig.exit_short[i]):
                pending_exit = "signal"
            elif ex.opposite_exit and signal == -d:
                pending_exit, pending_entry = "opposite_signal", signal
        elif signal:
            pending_entry = signal
    if pos is not None and n:
        close(candles[-1].close, candles[-1].open_time + step, n - 1, "end_of_data")
        equity[-1] = (equity[-1][0], initial_capital + realized)
    return _result(trades, equity, n, initial_capital, counts, max_notional, max_margin, margin_model, spec, ex,
                   slippage_bps, contracts, sizing_mode, sizing_value, leverage, penalty_factor, fee_rate, fee_multiplier, bool(funding))


def _result(trades, equity, n, initial_capital, counts, max_notional, max_margin, margin_model, spec, ex,
            slippage_bps, contracts, sizing_mode, sizing_value, leverage, penalty_factor, fee_rate, fee_multiplier, has_funding) -> dict[str, Any]:
    nets = [t["_net"] for t in trades]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x < 0]
    peak, max_dd = initial_capital, ZERO
    for _, value in equity:
        peak = max(peak, value)
        max_dd = max(max_dd, peak - value)
    net_total = sum(nets, ZERO)
    gross_profit, gross_loss = sum(wins, ZERO), -sum(losses, ZERO)
    metrics = {
        "closed_trades": len(trades), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": str((D(len(wins)) * 100 / len(nets)).quantize(CENT)) if nets else None,
        "net_pnl": _money(net_total) if nets else None,
        "return_pct": str((net_total * 100 / initial_capital).quantize(CENT)) if nets else None,
        "gross_profit": _money(gross_profit), "gross_loss": _money(gross_loss),
        "profit_factor": str((gross_profit / gross_loss).quantize(CENT)) if gross_loss > 0 else None,
        "expectancy": _money(net_total / len(nets)) if nets else None,
        "avg_win": _money(gross_profit / len(wins)) if wins else None,
        "avg_loss": _money(-gross_loss / len(losses)) if losses else None,
        "max_drawdown": _money(max_dd), "max_drawdown_pct": str((max_dd * 100 / peak).quantize(CENT)) if peak > 0 else None,
        "exposure_pct": str((D(counts["in_market"]) * 100 / n).quantize(CENT)) if n else None,
        "total_fees": _money(sum((D(t["fees"]) for t in trades), ZERO)),
        "total_funding": _money(sum((D(t["funding"]) for t in trades), ZERO)),
        "skipped_entries_no_atr": counts["no_atr"], "data_gap_exits": counts["gaps"],
        "liquidations": counts["liquidations"], "skipped_entries_margin": counts["margin"], "skipped_entries_size": counts["size"],
        "skipped_entries_bad_stop": counts["bad_stop"], "skipped_entries_daily_loss": counts["halted"],
        "max_notional_usd": _money(max_notional), "max_margin_used": _money(max_margin) if margin_model else None,
    }
    stride = max(1, len(equity) // EQUITY_POINTS)
    sampled = equity[::stride]
    if equity and sampled[-1][0] != equity[-1][0]:
        sampled.append(equity[-1])
    for trade in trades:
        del trade["_net"]
    exits = [f"stop: {ex.stop_kind} {_plain(ex.stop_value)}" if ex.stop_kind != "level" else "stop: the strategy's own level"]
    if ex.target_kind != "none":
        exits.append(f"target: {ex.target_kind} {_plain(ex.target_value)}")
    if ex.breakeven_r > 0:
        exits.append(f"stop to entry + fees after {_plain(ex.breakeven_r)}R")
    if ex.trail_atr > 0:
        exits.append(f"trail {_plain(ex.trail_atr)} ATR behind the best price from {_plain(ex.trail_start_r)}R")
    if ex.max_hold_bars:
        exits.append(f"close after {ex.max_hold_bars} bars")
    if ex.opposite_exit:
        exits.append("opposite signal closes and reverses")
    if ex.max_margin_pct > 0:
        exits.append(f"margin per trade capped at {_plain(ex.max_margin_pct)}% of equity")
    if ex.daily_loss_pct > 0:
        exits.append(f"no new entries for the UTC day after a {_plain(ex.daily_loss_pct)}% realised loss")
    return {
        "hypothetical": True,
        "label": "Hypothetical backtest on historical candles. Not a position, an order, or real P&L.",
        "metrics": metrics, "trades": trades,
        "equity": [{"time": when.isoformat(), "equity": _money(value)} for when, value in sampled],
        "assumptions": {
            "venue": "Delta Exchange India, linear USD perpetual",
            "contract_value": str(spec.contract_value), "tick_size": str(spec.tick_size) if spec.tick_size else None,
            "fee_rate_per_fill": str(fee_rate),
            "fee_source": "exchange product data (taker rate applied to every fill)" + (" plus 18% GST" if fee_multiplier != 1 else ""),
            "funding": "Delta's hourly funding series charged while a position is open" if has_funding else "not included (no funding data for this run)",
            "slippage_bps": str(slippage_bps), "contracts_per_trade": _plain(contracts) if sizing_mode == "contracts" else None,
            "sizing_mode": sizing_mode, "sizing_value": _plain(contracts if sizing_mode == "contracts" else sizing_value),
            "units_per_contract": str(spec.contract_value), "initial_capital_usd": str(initial_capital),
            "margin": {
                "model": "isolated margin at the chosen leverage" if margin_model else "none (unit-test spec without margin data)",
                "leverage": _plain(leverage) if margin_model else None, "max_leverage": _plain(spec.max_leverage) if spec.max_leverage else None,
                "initial_margin_pct": _plain(spec.initial_margin_pct) if margin_model else None,
                "maintenance_margin_pct": _plain(spec.maintenance_margin_pct) if margin_model else None,
                "liquidation_penalty_factor": _plain(penalty_factor) if margin_model else None,
                "position_size_limit": spec.position_size_limit, "source": "Delta Exchange product data",
            },
            "exit_rules": exits,
            "fill_model": "signal at bar close, fill at next bar open; stop before target inside a bar; gaps fill at the open; "
                          "breakeven and trailing stops move at a bar's close and apply from the next bar",
            "not_modelled": ["margin scaling with position size", "cross margin", "order-book depth"] + ([] if has_funding else ["funding payments"]),
        },
    }


# ---------------------------------------------------------------- registry
def _p(key: str, label: str, kind: str, default: Any, lo: Any = None, hi: Any = None) -> ParamSpec:
    if kind == "decimal":
        default, lo, hi = D(str(default)), None if lo is None else D(str(lo)), None if hi is None else D(str(hi))
    return ParamSpec(key, label, kind, default, lo, hi)


def _none_targets(candles: list[Candle], p: dict[str, Any]) -> list[int]:
    return [0] * len(candles)


SHORT = _p("allow_short", "Allow short positions", "bool", True)
ATR = _p("atr_period", "ATR period", "int", 14, 2, 100)

RULE_STRATEGIES: dict[str, Strategy] = {
    "rc_scalper_v3": Strategy(
        "rc_scalper_v3", "RC Crypto Scalper v3 (30m)",
        "Three entry paths. Momentum: EMA 9 > 21 > 50 (short: reversed), RSI 50-70 (30-50) and volume above its 20-bar average, on the bar "
        "these first line up. Mean reversion: ADX below the limit, the prior bar touched the outer Bollinger band at a 20-bar extreme with "
        "RSI divergence, and this bar closes beyond the prior bar. VWAP flow: close crosses the day's VWAP (UTC day) on heavy volume with "
        "EMA 21 vs 50 agreeing. Stop 0.7 ATR, 6R ceiling, stop to entry + fees at 0.7R, ATR trail from 1R, 50-bar time stop, daily loss stop. "
        "Built for 30m candles. Size with % risk (the original risks 2%).",
        [SHORT, _p("use_momentum", "Momentum path", "bool", True), _p("use_mean_reversion", "Mean reversion path", "bool", True),
         _p("use_vwap", "VWAP flow path", "bool", True),
         _p("ema_fast", "Fast EMA", "int", 9, 2, 100), _p("ema_mid", "Middle EMA", "int", 21, 3, 200), _p("ema_slow", "Slow EMA", "int", 50, 4, 400),
         _p("rsi_period", "RSI period", "int", 14, 2, 100), _p("bb_period", "Bollinger period", "int", 20, 5, 200),
         _p("bb_std", "Bollinger width (std devs)", "decimal", 2, "0.5", 5), _p("adx_max", "Ranging when ADX below", "decimal", 20, 5, 60),
         _p("vwap_volume_mult", "VWAP path volume (× average)", "decimal", "1.5", 1, 10), ATR,
         _p("stop_atr_mult", "Stop distance (× ATR)", "decimal", "0.7", "0.1", 20), _p("take_profit_r", "Profit ceiling (R, 0 = none)", "decimal", 6, 0, 50),
         _p("breakeven_r", "Stop to entry + fees at (R, 0 = off)", "decimal", "0.7", 0, 20),
         _p("trail_start_r", "Start trailing at (R)", "decimal", 1, 0, 20), _p("trail_atr_mult", "Trail distance (× ATR, 0 = off)", "decimal", 1, 0, 20),
         _p("max_hold_bars", "Close after bars (0 = off)", "int", 50, 0, 10000),
         _p("max_margin_pct", "Max margin per trade (% of equity, 0 = no cap)", "decimal", 50, 0, 100),
         _p("daily_loss_pct", "Stop for the day after loss (% of equity, 0 = off)", "decimal", 5, 0, 100)],
        _none_targets, lambda p: max(p["ema_slow"], p["bb_period"], 30) + 1, runner="rules",
    ),
    "hf_momentum": Strategy(
        "hf_momentum", "HF momentum proxy",
        "Trigger 0: close breaks the prior N-bar high (low) with volume above the multiple of its 20-bar average and the close above (below) "
        "the moving average. Trigger 1: 3-bar move beyond ±X% with heavy volume. Stop 0: moving average minus (plus) k ATR at the signal bar; "
        "stop 1: fixed % (the notes suggest 1.75-1.8%). Target 0: k ATR; target 1: fixed %. A proxy: the original's exact rules are not public.",
        [SHORT, _p("trigger_mode", "Trigger (0 channel breakout, 1 3-bar momentum)", "int", 0, 0, 1),
         _p("channel_period", "Breakout channel (bars)", "int", 20, 3, 400), _p("ma_period", "Moving average (bars)", "int", 20, 2, 400),
         _p("volume_mult", "Breakout volume (× average)", "decimal", "1.3", 0, 10),
         _p("momentum_pct", "3-bar move (%)", "decimal", 2, "0.1", 50), _p("momentum_volume_mult", "Momentum volume (× average)", "decimal", "1.5", 0, 10),
         ATR, _p("stop_mode", "Stop (0 MA ∓ ATR, 1 fixed %)", "int", 0, 0, 1), _p("stop_ma_atr", "Stop beyond the MA (× ATR)", "decimal", "0.5", 0, 10),
         _p("stop_pct", "Fixed stop (%)", "decimal", "1.76", "0.05", 50),
         _p("target_mode", "Target (0 × ATR, 1 fixed %)", "int", 0, 0, 1), _p("target_atr", "Target (× ATR, 0 = none)", "decimal", 4, 0, 50),
         _p("target_pct", "Target (%, 0 = none)", "decimal", "1.5", 0, 100), _p("max_hold_bars", "Close after bars (0 = off)", "int", 0, 0, 10000)],
        _none_targets, lambda p: max(p["channel_period"], p["ma_period"], p["atr_period"], 20) + 2, runner="rules",
    ),
    "pivotpulse": Strategy(
        "pivotpulse", "PivotPulse Scalper (BTC 1m)",
        "A pivot low (high) is confirmed once the right-side bars have closed, then scored 0-5: RSI at the pivot oversold (overbought), trend "
        "EMA rising (falling), pivot volume above average, confirmation bar body in the trade's direction, pivot stretched from the anchor EMA. "
        "Enter at the next open when the score reaches the minimum. Exit 0: fixed points stop and target (250/250 = 1:1); exit 1: ATR stop and "
        "target (5 and 8 ATR). Optional breakeven at a % of the way to target. An opposite signal closes and reverses.",
        [SHORT, _p("left_bars", "Pivot left bars", "int", 5, 1, 50), _p("right_bars", "Pivot right bars", "int", 5, 1, 50),
         _p("min_score", "Minimum score (of 5)", "int", 4, 1, 5), _p("rsi_low", "RSI oversold at pivot", "decimal", 35, 1, 50),
         _p("rsi_high", "RSI overbought at pivot", "decimal", 65, 50, 99), _p("body_atr", "Confirmation body (× ATR)", "decimal", "0.3", 0, 5),
         _p("stretch_atr", "Pivot beyond anchor EMA (× ATR)", "decimal", 1, 0, 10), _p("ema_trend", "Trend EMA", "int", 21, 2, 200),
         _p("ema_anchor", "Anchor EMA", "int", 50, 2, 400), ATR,
         _p("exit_mode", "Exits (0 fixed points, 1 × ATR)", "int", 0, 0, 1),
         _p("stop_points", "Stop (price points)", "decimal", 250, "0.0001", 1000000), _p("target_points", "Target (price points)", "decimal", 250, "0.0001", 1000000),
         _p("stop_atr", "Stop (× ATR)", "decimal", 5, "0.1", 50), _p("target_atr", "Target (× ATR)", "decimal", 8, "0.1", 100),
         _p("breakeven_pct_of_target", "Breakeven at % of the way to target (0 = off)", "decimal", 0, 0, 100),
         _p("opposite_exit", "Opposite signal closes and reverses", "bool", True)],
        _none_targets, lambda p: max(p["ema_anchor"], p["left_bars"] + p["right_bars"] + 20), runner="rules",
    ),
    "fc_adaptive_momentum": Strategy(
        "fc_adaptive_momentum", "FC Adaptive Momentum proxy (BTC 4h)",
        "Momentum = (close - close N bars ago) / ATR. Long when it crosses above its own upper percentile over the prior window and the close is "
        "above the trend EMA; short when it crosses below the lower percentile under the EMA. ATR stop, ATR trailing stop. A proxy: the original's "
        "rules are not published.",
        [SHORT, _p("momentum_bars", "Momentum lookback (bars)", "int", 10, 2, 200), _p("window", "Percentile window (bars)", "int", 200, 20, 2000),
         _p("upper_pct", "Upper percentile", "decimal", 80, 50, 99), _p("lower_pct", "Lower percentile", "decimal", 20, 1, 50),
         _p("ema_period", "Trend EMA", "int", 100, 2, 400), ATR,
         _p("stop_atr_mult", "Stop (× ATR)", "decimal", 2, "0.1", 20), _p("take_profit_r", "Take profit (R, 0 = none)", "decimal", 0, 0, 50),
         _p("trail_start_r", "Start trailing at (R)", "decimal", 0, 0, 20), _p("trail_atr_mult", "Trail distance (× ATR, 0 = off)", "decimal", 3, 0, 20),
         _p("max_hold_bars", "Close after bars (0 = off)", "int", 0, 0, 10000)],
        _none_targets, lambda p: p["window"] + p["momentum_bars"] + p["atr_period"] + 2, runner="rules",
    ),
    "multi_trend": Strategy(
        "multi_trend", "Multi_Trend proxy (ETH 15m)",
        "Long when EMA 20 is above EMA 50, the 1h EMA 50 is higher than 3 hours earlier and the last closed 4h bar is above its EMA 50, on the "
        "bar these first line up (short: all reversed). 1h and 4h bars are built from the run's own candles and used only once closed, so pick "
        "1h candles or smaller. ATR stop and trail, exit when EMA 20 crosses back. The notes run it at 4x leverage. A proxy: rules not published.",
        [SHORT, _p("ema_fast", "Fast EMA", "int", 20, 2, 200), _p("ema_slow", "Slow EMA", "int", 50, 3, 400),
         _p("h1_ema", "1h EMA", "int", 50, 2, 400), _p("h1_slope_bars", "1h EMA rising over (hours)", "int", 3, 1, 48),
         _p("h4_ema", "4h EMA", "int", 50, 2, 400), ATR,
         _p("stop_atr_mult", "Stop (× ATR)", "decimal", 2, "0.1", 20), _p("take_profit_r", "Take profit (R, 0 = none)", "decimal", 0, 0, 50),
         _p("trail_start_r", "Start trailing at (R)", "decimal", 0, 0, 20), _p("trail_atr_mult", "Trail distance (× ATR, 0 = off)", "decimal", 3, 0, 20),
         _p("exit_on_cross", "Exit when the EMAs cross back", "bool", True)],
        _none_targets, lambda p: p["ema_slow"] + 1, runner="rules",
    ),
}
