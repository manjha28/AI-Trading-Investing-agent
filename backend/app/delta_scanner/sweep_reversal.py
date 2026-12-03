"""Liquidity-sweep (stop-run) reversal with a confluence filter, from the 30 Nov 2026 research (reports/2026-11-30-liquidity-sweep.md). PAPER ONLY.

Rules (same code as app.delta_lab.liquidity_sweep / sweep_confluence, so the scanner and the backtest cannot drift):
  * Stop-cluster levels known from past bars only: swing highs/lows (5-bar pivots), equal highs/lows, round numbers, previous UTC day high/low.
  * Sweep: a wick through the level and a close back inside within 3 candles; a volume spike (>= 1.5x the 20-candle average) on the sweep.
  * Confluence filter (per strategy below): sweep extreme outside the previous day's volume-profile value area, or price stretched > 1.5 ATR from EMA20.
  * Enter at the next candle's open against the sweep; stop 0.1 ATR beyond the spike (skip if closer than 0.25%); target 2R or 3R; exit after 48 candles.
  * Project rule: no longs unless the higher timeframe is bullish (close above EMA50 of 4h for 30m, of 1h for 15m). Shorts always allowed.
  * Taker fee + 18% GST on both fills plus the scanner's slippage. Same-candle stop and target counts as the stop.
Why paper only: the backtest passes appeared only in one 60-day falling market (BTC -29%) on proxy data, ~85% shorts, deflated Sharpe 0.
Live (owner decision 30 Nov 2026 03:41 IST, "Build live, switch off"): on the Delta live allowlist, so a scanner can send orders through the same gate as
5 EMA (deployment flag, owner arming, the scanner's own Live switch which starts OFF, 1 contract, leverage min(25x, exchange max), stop + target attached).
A live order is only ever built for a sweep confirmed on the newest completed candle, with no paper position still open on that contract."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pandas as pd

from app.crypto_delta.candles import RESOLUTION_SECONDS, CandleDataError, load_candles, sync_candles
from app.delta_lab import liquidity_sweep as ls
from app.delta_lab import sweep_confluence as cf

GST = Decimal("1.18")
WARM_DAYS = 14
# key: (resolution, level set, filter, target R)  -- the best 30m and 15m versions in the 30 Nov research
CONFIGS = {
    "sweep_vp_30m": ("30m", "all", "vp_outside", 3.0),
    "sweep_ema_30m": ("30m", "round", "ema_fade", 3.0),
    "sweep_vp_15m": ("15m", "round", "vp_outside", 2.0),
}
KEYS = tuple(CONFIGS)


def frame(candles) -> pd.DataFrame:
    t = pd.to_datetime([c.open_time if c.open_time.tzinfo else c.open_time.replace(tzinfo=timezone.utc) for c in candles], utc=True)
    return pd.DataFrame({k: [float(getattr(c, n)) for c in candles] for k, n in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"), ("v", "volume"))}, index=t)


def positions(d: pd.DataFrame, key: str) -> list[dict[str, Any]]:
    """Entries with exits on a prepared frame: dicts with i (signal bar), a (entry bar), b (exit bar or None while open), side, stop, target, reason."""
    tf, levels, filt, rr = CONFIGS[key]
    o, h, l, c, bias = (d[k].to_numpy() for k in ("o", "h", "l", "c", "bias"))
    out, busy = [], -1
    for e in ls.sweeps(d, levels, 3):
        i, s = e["i"], e["dir"]
        if i + 1 >= len(d) or i + 1 <= busy or e["vol"] < 1.5 or not cf.keep(d, e, filt):
            continue
        if s == 1 and bias[i] <= 0:
            continue
        entry = o[i + 1]
        stop = e["ext"] + 0.1 * e["atr"] if s == -1 else e["ext"] - 0.1 * e["atr"]
        risk = (stop - entry) * -s
        if risk <= 0 or risk / entry < ls.MIN_RISK:
            continue
        target = entry + s * rr * risk
        b, px, why = None, None, None
        for j in range(i + 1, min(i + 1 + ls.MAX_BARS, len(d))):
            if (s == 1 and l[j] <= stop) or (s == -1 and h[j] >= stop):
                b, px, why = j, (min(stop, o[j]) if s == 1 else max(stop, o[j])), "stop"
                break
            if (s == 1 and h[j] >= target) or (s == -1 and l[j] <= target):
                b, px, why = j, (max(target, o[j]) if s == 1 else min(target, o[j])), "target"
                break
        else:
            if i + ls.MAX_BARS < len(d):
                b, px, why = i + ls.MAX_BARS, c[i + ls.MAX_BARS], "time (48 candles)"
        out.append({"i": i, "a": i + 1, "b": b, "side": s, "stop": stop, "target": target, "exit": px, "reason": why, "level": e["level"]})
        busy = b if b is not None else len(d)
    return out


def latest_signal(d: pd.DataFrame, key: str, step: timedelta) -> dict[str, Any] | None:
    """The sweep confirmed on the newest completed candle (the order goes in now, at the next candle's open), or None.
    Uses the last close as the reference price; None while an earlier position on this contract is still open or the stop is too close."""
    tf, levels, filt, rr = CONFIGS[key]
    if any(p["b"] is None for p in positions(d, key)):
        return None
    last = len(d) - 1
    for e in ls.sweeps(d, levels, 3):
        if e["i"] != last or e["vol"] < 1.5 or not cf.keep(d, e, filt):
            continue
        s = e["dir"]
        if s == 1 and d.bias.iat[last] <= 0:
            return None
        ref = d.c.iat[last]
        stop = e["ext"] + 0.1 * e["atr"] if s == -1 else e["ext"] - 0.1 * e["atr"]
        risk = (stop - ref) * -s
        if risk <= 0 or risk / ref < ls.MIN_RISK:
            return None
        q = lambda x: Decimal(str(round(x, 10)))
        return {"side": "buy" if s > 0 else "sell", "reference": q(ref), "stop": q(stop), "target": q(ref + s * rr * risk),
                "signal_time": d.index[last].to_pydatetime(), "candle_close": d.index[last].to_pydatetime() + step}
    return None


def trades(db, key: str, symbol: str, spec, start: datetime, now: datetime, slippage_bps: Decimal, transport=None
           ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    tf = CONFIGS[key][0]
    step = timedelta(seconds=RESOLUTION_SECONDS[tf])
    warm = start - timedelta(days=WARM_DAYS)
    have = load_candles(db, symbol, tf, warm, now, now=now)
    sync_from = warm if not have or have[0].open_time.replace(tzinfo=timezone.utc) > warm + step else max(warm, have[-1].open_time.replace(tzinfo=timezone.utc) - step)
    sync_candles(db, symbol, tf, sync_from, now, now=now, transport=transport)
    candles = load_candles(db, symbol, tf, warm, now, now=now)
    if len(candles) < 300:
        raise CandleDataError(f"Not enough completed {tf} candles yet.")
    d = cf.add_features(ls.prepare(frame(candles), tf))
    t = d.index
    cv, fee, slip = spec.contract_value, spec.taker_fee * GST, slippage_bps / Decimal(10000)
    closed, open_ = [], []
    for p in positions(d, key):
        if t[p["a"]] < start:                 # a forward test never back-dates an entry
            continue
        s = p["side"]
        entry = Decimal(str(d.o.iat[p["a"]])) * (1 + slip * s)
        row = {"symbol": symbol, "side": "buy" if s > 0 else "sell", "signal_time": t[p["i"]].isoformat(), "entry_time": t[p["a"]].isoformat(),
               "entry_fill": str(entry), "stop_initial": str(Decimal(str(round(p["stop"], 10)))), "target": str(Decimal(str(round(p["target"], 10)))),
               "swept_level": str(Decimal(str(round(p["level"], 10))))}
        if p["b"] is None:
            open_.append({**row, "mark": str(d.c.iat[-1])})
            continue
        exit_ = Decimal(str(p["exit"])) * (1 - (0 if p["reason"] == "target" else slip) * s)
        net = (exit_ - entry) * cv * s - (entry + exit_) * cv * fee
        closed.append({**row, "exit_time": t[p["b"]].isoformat(), "exit_fill": str(exit_), "net_pnl": str(net), "exit_reason": p["reason"]})
    return closed, open_, latest_signal(d, key, step)
