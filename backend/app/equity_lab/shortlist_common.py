"""Shared config, metrics and verdicts for the literature shortlist (research only; nothing here can reach an order).

Floats are used: these are research statistics, not account money. A runner emits Result records; shortlist_report turns them into tables.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import date

import numpy as np

from app.equity_lab import index_options_common as c

COSTS = {
    "crypto_taker": 0.0005, "gst": 0.18, "crypto_slippage": 0.0002,          # per side, fraction of notional; 2 bps slippage as in the earlier Delta rounds
    "crypto_option_fee": 0.0001, "crypto_option_fee_cap": 0.035,              # Delta's option rate from its product data; the premium cap is as recalled
    "crypto_option_half_spread": (0.015, 0.03),
    "xs_per_side": 0.0006,                                                    # A3: the brief's 6 bp
    "india_option_half_spread": 0.015,
    "equity_slippage": 0.0004,                                                # B1: per side, "2x spread" taken as 2 x the 2 bps used in the earlier day-trade study
    "equity_brokerage": 0.0003, "equity_stt_sell": 0.00025, "equity_exchange": 0.0000307, "equity_sebi": 0.000001, "equity_stamp_buy": 0.00003,
}
SPLITS = {"india": (date(2023, 12, 31), date(2024, 12, 31)), "crypto": (date(2023, 12, 31), date(2024, 12, 31)),
          "crypto_options": (date(2024, 7, 31), date(2024, 12, 31)),
          "india_c2": (date(2022, 6, 30), date(2022, 12, 31))}                  # the brief asks for a 2023-26 final check on C2          # (last day of train, last day of validation); later days are the final check
OUT = c.REPORTS / "delta_runs"


@dataclass
class Result:
    item: str                      # "A1", "B2", ...
    group: str                     # variants that compete for one validation pick
    variant: str
    market: str                    # key of SPLITS
    unit: str                      # what `net` is measured in
    trades: list                   # [(iso day of entry, net)]
    periods: list | None = None    # portfolio strategies: [(iso day, net per week)]; the interval is then on these
    note: str = ""


def block(days: np.ndarray, weekly: bool) -> np.ndarray:
    if not weekly:
        return days
    return np.array([f"{d.isocalendar()[0]}-{d.isocalendar()[1]:02d}" for d in days])


def metrics(trades: list, periods: list | None, weekly_block: bool) -> dict:
    t_net = np.array([x for _, x in trades], float)
    out: dict = {"trades": int(len(t_net))}
    if len(t_net):
        gains, losses = t_net[t_net > 0].sum(), -t_net[t_net < 0].sum()
        out |= {"win %": round(float((t_net > 0).mean() * 100), 1), "PF": round(float(gains / losses), 2) if losses > 0 else None, "worst": round(float(t_net.min()), 3)}
    base = periods if periods is not None else trades
    if base:
        days = np.array([date.fromisoformat(d) for d, _ in base])
        net = np.array([x for _, x in base], float)
        order = np.argsort(days, kind="stable")
        days, net = days[order], net[order]
        equity = np.cumsum(net)
        out["mean"] = round(float(net.mean()), 4)
        out["max DD"] = round(float((equity - np.maximum.accumulate(np.maximum(equity, 0))).min()), 2)
        keys = block(days, weekly_block or periods is not None)
        if len(np.unique(keys)) >= 10:
            low, high = c.day_bootstrap(keys, net)
            out["low"], out["high"] = round(low, 4), round(high, 4)
    return out


def split_rows(r: Result) -> dict[str, dict]:
    train_end, val_end = SPLITS[r.market]
    weekly = r.market.startswith("crypto")
    out = {}
    for label, lo, hi in (("train", date.min, train_end), ("validation", train_end, val_end), ("final", val_end, date.max), ("all", date.min, date.max)):
        keep = lambda rows: [x for x in rows if (lo < date.fromisoformat(x[0]) <= hi) or (lo == date.min and date.fromisoformat(x[0]) <= hi)]
        out[label] = metrics(keep(r.trades), None if r.periods is None else keep(r.periods), weekly)
    return out


def verdict(m: dict) -> str:
    if "mean" not in m or "low" not in m:
        return "NOT ENOUGH DATA"
    if m["low"] > 0 and m["trades"] >= 100:
        return "PASS"
    if m["mean"] >= 0 and m["high"] >= 0:
        return "COST-TO-COST"
    return "FAIL"


def save(name: str, results: list[Result]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"shortlist_{name}.json").write_text(json.dumps([asdict(r) for r in results]))
    for r in results:
        s = split_rows(r)
        print(r.item, r.variant, "| val", s["validation"].get("mean"), "| final", s["final"], verdict(s["final"]), flush=True)
