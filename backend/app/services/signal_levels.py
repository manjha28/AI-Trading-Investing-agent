"""Deterministic trade plan for a live intraday signal: entry reference, initial stop, target and position-size rule.

Computed at signal time from the strategy definition, the same way the backtester opens a position (``intraday_backtest._Engine.open``),
but from the signal candle's close instead of the next bar's fill (no slippage). Prices are quantised to the market tick (ROUND_HALF_UP).
A level that cannot be computed is ``None`` with a reason, never zero. Money is Decimal, built from strings (never Decimal(float)).
"""
from __future__ import annotations

import math
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal as D
from typing import Any

from app.services.intraday_backtest import DEFAULT_QTY_STEP, DEFAULT_TICK
from app.services.intraday_strategy import StrategyDefinition


def _dec(x: Any) -> D | None:
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else D(repr(f))


def _q(price: D, tick: D) -> D:
    return (price / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick


def _plain(x: D | None) -> str | None:
    return None if x is None else format(x.normalize(), "f")


def _at(series: Any, idx: int) -> D | None:
    if series is None or idx < 0 or idx >= len(series):
        return None
    return _dec(series[idx])


def _distance(rule: Any, price: D, atr: dict, idx: int) -> tuple[D | None, str]:
    if rule.mode == "none" or rule.value <= 0:
        return None, "none set in the strategy"
    if rule.mode == "percent":
        return price * D(str(rule.value)) / 100, f"{rule.value:g}% of entry"
    v = _at((atr or {}).get(rule.atr_length), idx)
    if v is None:
        return None, f"ATR({rule.atr_length}) not available on the signal candle"
    return v * D(str(rule.value)), f"{rule.value:g} x ATR({rule.atr_length})"


def compute(defn: StrategyDefinition, result: Any, idx: int, price: float | D, side: str) -> dict[str, Any]:
    """Trade plan for ``side`` ('long'/'short') on the signal candle ending at 1-minute index ``idx``. Pure; never raises on missing data."""
    tick = DEFAULT_TICK[defn.market]
    step = DEFAULT_QTY_STEP[defn.market]
    entry_raw = _dec(price)
    if entry_raw is None or entry_raw <= 0:
        return {"entry": None, "stop": None, "target": None, "risk_per_unit": None, "reward_risk": None,
                "stop_basis": "unknown", "target_basis": "unknown", "size": None, "note": "no valid reference price"}
    entry = _q(entry_raw, tick)
    sign = 1 if side == "long" else -1
    atr = getattr(result, "atr", None) or {}
    st = defn.stop
    stop_note = None
    sd: D | None = None
    if st.mode == "level":
        level = _at((getattr(result, "stop_levels", None) or {}).get(side), idx)
        if level is None:
            stop_basis, stop_note = "indicator level", "the stop level is not available on the signal candle"
        else:
            buffer = D(str(st.value)) / 100
            lv = level * (1 - buffer if side == "long" else 1 + buffer)
            stop_basis = "signal candle level" + (f" with a {st.value:g}% buffer" if st.value else "")
            if (side == "long" and lv >= entry) or (side == "short" and lv <= entry):
                stop_note = "price is already through the stop level, so the backtest would skip this entry"
            else:
                sd = abs(entry - lv)
    else:
        sd, stop_basis = _distance(st, entry, atr, idx)
    stop = _q(entry - sign * sd, tick) if sd else None
    tr = defn.target
    td: D | None = None
    if tr.mode == "rr":
        if tr.value <= 0:
            target_basis = "none set in the strategy"
        elif sd:
            td, target_basis = sd * D(str(tr.value)), f"{tr.value:g} x the stop distance"
        else:
            target_basis = f"{tr.value:g} x the stop distance (needs a stop)"
    else:
        td, target_basis = _distance(tr, entry, atr, idx)
    target = _q(entry + sign * td, tick) if td else None
    risk = abs(entry - stop) if stop is not None else None
    reward = abs(target - entry) if target is not None else None
    rr = (reward / risk).quantize(D("0.01")) if risk and reward else None
    sz = defn.sizing
    val = D(str(sz.value))
    qty: D | None = None
    if sz.method == "fixed_quantity":
        qty, rule = val, f"fixed {_plain(val)} units"
    elif sz.method == "fixed_notional":
        qty, rule = val / entry, f"fixed {_plain(val)} of capital"
    elif sz.method == "percent_equity":
        rule = f"{_plain(val)}% of capital, so quantity = capital x {_plain(val)}% / entry"
    else:
        rule = f"risk {_plain(val)}% of capital, so quantity = capital x {_plain(val)}% / risk per unit" if risk else \
            f"risk {_plain(val)}% of capital (needs a stop, so no size)"
    if qty is not None:
        qty = (qty / step).to_integral_value(rounding=ROUND_FLOOR) * step
        if qty <= 0:
            qty = None
    return {"entry": _plain(entry), "stop": _plain(stop), "target": _plain(target), "risk_per_unit": _plain(risk), "reward_risk": _plain(rr),
            "stop_basis": stop_basis, "target_basis": target_basis, "tick": _plain(tick),
            "size": {"method": sz.method, "value": _plain(val), "quantity": _plain(qty), "rule": rule}, "note": stop_note}
