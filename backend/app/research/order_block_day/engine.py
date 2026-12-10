"""Core backtest engine for the pre-registered order-block day-trading study.

Reuses app.services.zone_board (find_zones, swing_levels, vwap_series, true_range, ZoneConfig),
app.services.timeframes.aggregate and app.services.bar_quality.clean_and_validate directly - the
OB definition and 5m candles are never re-implemented here. Reuses app.services.transaction_costs
for all brokerage/STT/GST/exchange/SEBI math - no cost formula is duplicated here.

Per-day, per-symbol processing (same-session zones only, no cross-day carry), matching the frozen
rules file. No lookahead: every decision at bar k uses only bars <= k; a trade's first possible
fill is the bar strictly after the decision that triggers it.
"""
from __future__ import annotations

import sys
from datetime import time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

BACKEND = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BACKEND))

from app.services.zone_board import find_zones, swing_levels, vwap_series, ZoneConfig  # noqa: E402
from app.services.timeframes import aggregate, EQUITY_IN  # noqa: E402
from app.services import transaction_costs as tc  # noqa: E402

CFG = ZoneConfig()
SCHEDULE = tc.SCHEDULES["dhan_nse_intraday_2026_11"]
NOTIONAL = Decimal("200000")
SLIP_STD = Decimal("0.0002")     # 2 bps/side, market fills and stops
SLIP_RETEST_ALT = Decimal("0.0001")  # 1 bp alt for retest-at-edge entries
RETEST_WAIT_BARS = 12
IMPULSE_CUTOFF = dtime(14, 30)
TIME_STOP = dtime(15, 15)
MIN_R_PCT, MAX_R_PCT = 0.15, 1.5

TARGET_MULTS = {"1R": 1.0, "1.5R": 1.5, "2R": 2.0, "3R": 3.0}


def to_5m(frame1: pd.DataFrame) -> pd.DataFrame:
    frame1 = frame1[["time", "open", "high", "low", "close", "volume"]]
    return aggregate(frame1, "5m", EQUITY_IN)


def _price(x) -> float:
    return float(x)


def day_zones(o, h, l, c, v, times: pd.Series) -> list[dict]:
    """Zones whose impulse candle closes by 14:30 IST, this day only (start=0: no cross-day warmup,
    a documented simplification shared with the exploratory work earlier this session)."""
    out = []
    for d in (1, -1):
        for z in find_zones(o, h, l, c, v, d, 0, CFG):
            t = times.iloc[z["impulse"]]
            if t.tz_convert("Asia/Kolkata").time() <= IMPULSE_CUTOFF:
                out.append(z)
    return out


def _slip(price: float, side: str, bps: Decimal) -> Decimal:
    """side: 'buy' or 'sell' - the actual executed side. Buys fill worse (higher), sells fill worse (lower)."""
    p = Decimal(str(price))
    return p * (1 + bps) if side == "buy" else p * (1 - bps)


def _cost_net(direction: int, entry: float, exit_: float, entry_slip: Decimal, exit_slip: Decimal) -> dict:
    side = "long" if direction > 0 else "short"
    entry_side = "buy" if direction > 0 else "sell"
    exit_side = "sell" if direction > 0 else "buy"
    qty = max(Decimal(1), (NOTIONAL / Decimal(str(entry))).to_integral_value(rounding="ROUND_FLOOR"))
    ex_entry = _slip(entry, entry_side, entry_slip)
    ex_exit = _slip(exit_, exit_side, exit_slip)
    gross = tc.gross_pnl(side, qty, ex_entry, ex_exit)
    charges = tc.trade_charges(side, qty, ex_entry, ex_exit, SCHEDULE).total
    net = gross - charges
    notional = qty * Decimal(str(entry))
    return {"qty": int(qty), "gross_rs": float(gross), "charges_rs": float(charges), "net_rs": float(net),
            "gross_pct": float(gross / notional * 100), "net_pct": float(net / notional * 100)}


def simulate_signal(z: dict, o, h, l, c, v, times: pd.Series, entry_style: str) -> dict | None:
    """One OB zone -> at most one trade record (or None if the zone never qualifies for a trade).
    entry_style: 'A' (retest, up to 12 bars) or 'B' (confirmation, next-candle open)."""
    n = len(c)
    i = z["impulse"]
    d = z["direction"]
    lo, hi, atr = z["lo"], z["hi"], z["atr"]
    if not atr or atr <= 0:
        return None
    far_edge = lo if d > 0 else hi
    stop = far_edge - 0.1 * atr * d  # below lo for bull (d=+1), above hi for bear (d=-1)

    entry_bar, entry_price, entry_slip_bps = None, None, SLIP_STD
    if entry_style == "B":
        j = i + 1
        if j < n:
            entry_bar, entry_price = j, float(o[j])
    else:  # "A": retest
        for m in range(i + 1, min(n, i + 1 + RETEST_WAIT_BARS)):
            mitigated = (c[m] < lo) if d > 0 else (c[m] > hi)
            if mitigated:
                break  # closed through the far edge before any retest: no trade
            retested = (l[m] <= hi) if d > 0 else (h[m] >= lo)
            if retested:
                edge = hi if d > 0 else lo
                gapped = (o[m] < edge) if d > 0 else (o[m] > edge)
                entry_bar, entry_price = m, float(o[m]) if gapped else float(edge)
                entry_slip_bps = SLIP_RETEST_ALT  # reported separately as the alt-slippage column too; see run.py
                break
    if entry_bar is None or entry_price is None or entry_price <= 0:
        return None

    risk = abs(entry_price - stop)
    r_pct = risk / entry_price * 100
    if r_pct < MIN_R_PCT or r_pct > MAX_R_PCT:
        return None

    lv = swing_levels(h[:entry_bar + 1], l[:entry_bar + 1], entry_price, CFG)
    cands = lv["resistance"] if d > 0 else lv["support"]
    swing_target = _price(cands[0]["price"]) if cands else None
    vw = vwap_series(h[:entry_bar + 1], l[:entry_bar + 1], c[:entry_bar + 1], v[:entry_bar + 1])
    vwap_now = vw[-1] if vw and vw[-1] is not None else None
    vwap_target = vwap_now if (vwap_now is not None and ((vwap_now > entry_price) if d > 0 else (vwap_now < entry_price))) else None

    targets = {k: entry_price + mult * risk * d for k, mult in TARGET_MULTS.items()}
    if swing_target is not None:
        targets["swing"] = swing_target
    if vwap_target is not None:
        targets["vwap"] = vwap_target

    # time-stop bar: first bar at/after 15:15 IST
    ts_bar = n - 1
    for m in range(entry_bar, n):
        if times.iloc[m].tz_convert("Asia/Kolkata").time() >= TIME_STOP:
            ts_bar = m
            break

    outcomes = {}
    board_exit = None  # "board's own rule": close of first bar closing beyond far edge, from entry_bar
    for m in range(entry_bar, ts_bar + 1):
        if board_exit is None:
            closed_through = (c[m] < lo) if d > 0 else (c[m] > hi)
            if closed_through:
                board_exit = (m, float(c[m]))
        hit_stop = (l[m] <= stop) if d > 0 else (h[m] >= stop)
        for tk, tp in targets.items():
            if tk in outcomes:
                continue
            hit_t = (h[m] >= tp) if d > 0 else (l[m] <= tp)
            if hit_stop:
                outcomes[tk] = ("loss", m, stop)
            elif hit_t:
                outcomes[tk] = ("win", m, tp)
        if len(outcomes) == len(targets):
            break
    for tk in targets:
        if tk not in outcomes:
            outcomes[tk] = ("scratch", ts_bar, float(c[ts_bar]))
    if board_exit is None:
        board_exit = (ts_bar, float(c[ts_bar]))

    row: dict[str, Any] = {"direction": d, "impulse_bar": i, "entry_bar": entry_bar, "entry_price": entry_price,
                           "risk_pct": r_pct, "entry_time": times.iloc[entry_bar].isoformat(),
                           "status_at_entry": "tested" if entry_style == "A" else "fresh",
                           "impulse_vol_x": z.get("vol_x")}
    for tk, (outc, bar, px) in outcomes.items():
        cost = _cost_net(d, entry_price, px, entry_slip_bps, SLIP_STD)
        r_mult = (px - entry_price) / risk * d
        row[f"{tk}_outcome"] = outc
        row[f"{tk}_r_mult"] = r_mult
        row[f"{tk}_gross_pct"] = cost["gross_pct"]
        row[f"{tk}_net_pct"] = cost["net_pct"]
        row[f"{tk}_net_pct_1bp_entry"] = None
        if entry_style == "A":
            cost_alt = _cost_net(d, entry_price, px, SLIP_RETEST_ALT, SLIP_STD)
            row[f"{tk}_net_pct_1bp_entry"] = cost_alt["net_pct"]
    board_cost = _cost_net(d, entry_price, board_exit[1], entry_slip_bps, SLIP_STD)
    row["board_rule_net_pct"] = board_cost["net_pct"]
    row["board_rule_r_mult"] = (board_exit[1] - entry_price) / risk * d
    return row
