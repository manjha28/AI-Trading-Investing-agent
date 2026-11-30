"""EPES reporting extras: DIAGNOSTICS ONLY, never used by a verdict. Train and validation only; refuses holdout events.

1. funnel: for each event and timeframe, the furthest entry step reached (why there was no trade).
2. slippage: the same entries priced with volume known by the fill (the 60 minutes of 15m bars closed before it) instead of the whole clock hour.
It calls the frozen functions of epes.py; the only substitution is the slippage function, inside this process.

    PYTHONPATH=. python -m app.delta_lab.epes_extras --work <dir> --out ../reports/epes
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

from . import epes as e

STEPS = ("no usable bar (data or liquidity)", "no lower high, break and retest", "fewer than two exhaustion groups", "score under 70", "blocked by a no-trade rule", "stop not usable", "entered")


def trailing_slippage(x: dict, T: pd.Timestamp, when: pd.Timestamp, order_usd: float) -> float:
    floor = 30.0 if when - T <= 6 * e.H else 10.0
    vol = float(x["usd15"][when - e.H: when - pd.Timedelta("1ns")].sum())          # only bars closed by the fill
    return max(floor, 100 * math.sqrt(order_usd / vol) if vol > 0 else floor * 3) / 1e4


def funnel(x: dict, T: pd.Timestamp, tf: str, btc: pd.Series, key: str) -> str:
    ev = e.Event(x, T, tf)
    best = 0
    for st in ev.walk():
        i = st["i"]
        if i < ev.first or i + 1 >= len(ev.d["c"]) or math.isnan(st["atr"]) or not e.data_ok(x, st["now"]):
            continue
        reached = 1
        structure = ev.entry_state(st, btc)
        if structure is not None:
            sc = ev.score(st, btc)
            nxt = ev.d["o"][i + 1]
            if sc["groups"] < 2:
                reached = 2
            elif sc[key] < 70:
                reached = 3
            elif ev.blocked(st):
                reached = 4
            elif not nxt < structure["stop"] <= nxt * 1.25:
                reached = 5
            else:
                return STEPS[6]
        best = max(best, reached)
    return STEPS[best]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    work, out = Path(a.work), Path(a.out)
    prods = e.products(work)
    events = pickle.loads((work / "events.pkl").read_bytes())
    purged = {p["id"] for p in json.loads((work / "purged_train_val.json").read_text())}
    trades = pd.read_pickle(work / "trades_train_val.pkl")
    btc_x = e.load("BTCUSD", prods["BTCUSD"])
    btc = btc_x["h1"].c / btc_x["h1"].c.reindex(btc_x["h1"].index - 24 * e.H).to_numpy() - 1
    btc.index = btc.index + e.H
    todo: dict = {}
    for name, evs in events.items():
        for event in evs:
            if event["split"] in ("train", "val") and event["id"] not in purged:
                todo.setdefault(event["symbol"], []).append((name, event))
    reasons: collections.Counter = collections.Counter()
    rows = []
    original = e.slippage
    for symbol, items in sorted(todo.items()):
        x = e.load(symbol, prods[symbol])
        for name, event in items:
            assert event["split"] in ("train", "val")
            for tf in e.TFS:
                for key in e.SCORES:
                    reasons[(name, tf, key, event["split"], funnel(x, event["T"], tf, btc, key))] += 1
                mine = trades[(trades["def"] == name) & (trades.tf == tf) & (trades.id == event["id"])] if len(trades) else trades
                if mine.empty:
                    continue
                rng = np.random.default_rng([11, int(event["T"].timestamp()), e.TFS[tf], e.DEFS.index(name), sum(map(ord, symbol))])
                r = e.run_event(x, event["T"], tf, btc, rng)
                for row in mine.itertuples():
                    entry = r["entries"][row.score]
                    e.slippage = original
                    base = e.trade(r["ev"], entry["i"], entry["stop"], entry["level"], row.exit)
                    e.slippage = trailing_slippage
                    alt = e.trade(r["ev"], entry["i"], entry["stop"], entry["level"], row.exit)
                    e.slippage = original
                    assert abs(base["net_pct"] - row.net_pct) < 1e-9, "the stored trade must be reproduced before it is compared"
                    rows.append({"def": name, "tf": tf, "score": row.score, "exit": row.exit, "split": event["split"], "frozen_net_pct": base["net_pct"], "diagnostic_net_pct": alt["net_pct"],
                                 "frozen_slip_pct": base["slip_pct"], "diagnostic_slip_pct": alt["slip_pct"]})
    f = pd.DataFrame([{"def": k[0], "tf": k[1], "score": k[2], "split": k[3], "step": k[4], "events": v} for k, v in reasons.items()])
    f.to_csv(out / "event_funnel_train_val.csv", index=False)
    d = pd.DataFrame(rows)
    if len(d):
        d.groupby(["def", "tf", "score", "exit", "split"])[["frozen_net_pct", "diagnostic_net_pct", "frozen_slip_pct", "diagnostic_slip_pct"]].mean().round(4).to_csv(out / "slippage_diagnostic_train_val.csv")
    print("funnel rows", len(f), "trades repriced", len(d))


if __name__ == "__main__":
    main()
