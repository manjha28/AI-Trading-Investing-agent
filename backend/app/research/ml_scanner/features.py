"""Point-in-time technical features from daily OHLCV. Every value at row T uses ONLY bars with
timestamp <= T - no look-ahead. A feature that cannot be computed yet (insufficient trailing
history) is NaN and stays NaN - never imputed to zero or a neutral value.

See docs/ml-stock-scanner-methodology.md for why this is a technical-only feature set (the
fundamentals/governance tiers designed there are not built here - too little point-in-time
history to validate honestly yet).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

FEATURE_COLUMNS = ["ret_21d", "ret_63d", "ret_126d", "ret_252d", "vol_21d", "vol_63d",
                    "pct_of_252d_high", "pct_above_252d_low", "vol_trend_21_126", "rel_strength_63d", "rel_strength_126d"]


def build_features(bars: pd.DataFrame) -> pd.DataFrame:
    """bars: columns [symbol, d, close, volume], one row per instrument per trading day, sorted by (symbol, d).
    Returns the same frame with FEATURE_COLUMNS appended, computed per-symbol so one instrument's history never
    leaks into another's."""
    out = bars.sort_values(["symbol", "d"]).reset_index(drop=True).copy()
    g = out.groupby("symbol", sort=False)
    logret = np.log(out["close"] / g["close"].shift(1))
    out["_logret"] = logret

    for days, col in ((21, "ret_21d"), (63, "ret_63d"), (126, "ret_126d"), (252, "ret_252d")):
        out[col] = g["close"].transform(lambda s, d=days: s / s.shift(d) - 1.0)
    for days, col in ((21, "vol_21d"), (63, "vol_63d")):
        out[col] = out.groupby("symbol", sort=False)["_logret"].transform(lambda s, d=days: s.rolling(d).std())

    roll_high_252 = out.groupby("symbol", sort=False)["close"].transform(lambda s: s.rolling(252).max())
    roll_low_252 = out.groupby("symbol", sort=False)["close"].transform(lambda s: s.rolling(252).min())
    out["pct_of_252d_high"] = out["close"] / roll_high_252
    out["pct_above_252d_low"] = out["close"] / roll_low_252

    vol_21 = out.groupby("symbol", sort=False)["volume"].transform(lambda s: s.rolling(21).mean())
    vol_126 = out.groupby("symbol", sort=False)["volume"].transform(lambda s: s.rolling(126).mean())
    out["vol_trend_21_126"] = vol_21 / vol_126

    # relative strength: this stock's trailing return minus the equal-weighted universe's own return over the
    # same window, on the SAME day - no index series is stored (confirmed this session for the order-block
    # work too), so the tracked universe's own mean return is the established substitute regime proxy.
    for days, col in (("ret_63d", "rel_strength_63d"), ("ret_126d", "rel_strength_126d")):
        universe_mean = out.groupby("d")[days].transform("mean")
        out[col] = out[days] - universe_mean
        if days == "ret_63d":
            # Observable-at-signal-time, equal-weighted tracked-universe proxy.
            # This is not a substitute for a point-in-time index series; label it
            # explicitly so regime breakdowns are not mistaken for benchmark alpha.
            out["market_return_63d_proxy"] = universe_mean
            out["market_regime"] = np.where(universe_mean >= 0, "up", "down")

    return out.drop(columns=["_logret"])


def label_forward_return(bars: pd.DataFrame, horizon_days: int, threshold: float, label_col: str) -> pd.DataFrame:
    """bars must already be sorted by (symbol, d). label_col = 1 if close(T+horizon)/close(T)-1 >= threshold,
    else 0; NaN (dropped by the caller) when the forward window runs past the last stored bar for that symbol -
    never imputed, a row with an unresolved label is not a row with a known outcome."""
    out = bars.copy()
    g = out.groupby("symbol", sort=False)
    fwd_close = g["close"].shift(-horizon_days)
    # Keep the actual per-symbol date on which the forward outcome resolves.
    # Calendar-date split purging must use this, not a fixed calendar-day offset:
    # exchange holidays and symbol-specific missing sessions make that unsafe.
    out["label_end_d"] = g["d"].shift(-horizon_days)
    fwd_ret = fwd_close / out["close"] - 1.0
    out[label_col] = np.where(fwd_close.isna(), np.nan, (fwd_ret >= threshold).astype(float))
    return out
