"""Post-commit look-ahead audit of epes.py (imported unchanged). Prints no trade and no result: only whether signal values change when the future
is removed or scrambled, and the two failure cases found before the first run. Events are limited to before 2026-05-01.

    PYTHONPATH=. python -m app.delta_lab.epes_audit --work <epes work dir>
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from . import epes as e

LIMIT = pd.Timestamp("2026-05-01", tz="UTC")
FAILURES = (("1000SATSUSD", "2025-05-14 05:45"), ("ACTUSD", "2026-06-30 14:45"))


def rebuild(x: dict, m15: pd.DataFrame, now: pd.Timestamp) -> dict:
    h1 = e.resample(m15, 60)
    return {**x, "m15": m15, "h1": h1, "usd1h": h1.v * x["cv"] * h1.c, "usd15": m15.v * x["cv"] * m15.c, "f8": x["f8"][:now], "f90": x["f90"][:now],
            "q": x["q"][:now], "tf": {k: e.indicators(e.resample(m15, minutes)) for k, minutes in e.TFS.items()}}


def scrambled(x: dict, now: pd.Timestamp, rng: np.random.Generator) -> dict:
    """Same history up to `now`; everything that was not yet known is replaced with noise."""
    m15 = x["m15"].copy()
    later = m15.index >= now
    factor = rng.uniform(0.2, 5.0, size=(later.sum(), 1))
    m15.loc[later, ["o", "h", "l", "c"]] = m15.loc[later, ["o", "h", "l", "c"]].to_numpy() * factor
    m15.loc[later, "v"] = m15.loc[later, "v"].to_numpy() * factor[:, 0] * 7
    h1 = e.resample(m15, 60)
    out = {**x, "m15": m15, "h1": h1, "usd1h": h1.v * x["cv"] * h1.c, "usd15": m15.v * x["cv"] * m15.c,
           "tf": {k: e.indicators(e.resample(m15, minutes)) for k, minutes in e.TFS.items()}}
    for key in ("f8", "f90", "q"):
        s = x[key].copy()
        s[s.index > now] = rng.uniform(-9, 9, size=int((s.index > now).sum()))
        out[key] = s
    return out


def snapshot(ev: e.Event, st: dict, x: dict, btc: pd.Series) -> tuple:
    usd = round(float(x["usd15"][st["now"] - 24 * e.H: st["now"] - pd.Timedelta("1ns")].sum()), 2)
    score = ev.score(st, btc)
    return (st["peak"], st["lower_high"], tuple(sorted(st["fired"])), st["funding_recent"], str(ev.entry_state(st, btc)), score["points"], score["groups"],
            ev.blocked(st), e.data_ok(x, st["now"]), usd)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    work = Path(ap.parse_args().work)
    prods = e.products(work)
    btc_x = e.load("BTCUSD", prods["BTCUSD"])
    btc = btc_x["h1"].c / btc_x["h1"].c.reindex(btc_x["h1"].index - 24 * e.H).to_numpy() - 1
    btc.index = btc.index + e.H

    print("== the two failures found before the first run (liquidity filter, 15m)")
    for symbol, stamp in FAILURES:
        x = e.load(symbol, prods[symbol])
        now = pd.Timestamp(stamp, tz="UTC")
        cut = rebuild(x, x["m15"][x["m15"].index < now], now)
        for label, data in (("full", x), ("future removed", cut)):
            old = float(data["usd1h"][now - 24 * e.H: now - pd.Timedelta("1ns")].sum())
            new = float(data["usd15"][now - 24 * e.H: now - pd.Timedelta("1ns")].sum())
            print(f"{symbol} {stamp} {label}: old rule (whole hours) {old:,.0f} -> pass={old >= 500_000}; committed rule (closed 15m bars) {new:,.0f} -> pass={new >= 500_000}")

    rng = np.random.default_rng(5)
    checked = {tf: 0 for tf in e.TFS}
    differences, liquidity_flags, symbols = 0, set(), 0
    for symbol, p in list(sorted(prods.items()))[3::7]:           # a spread of coins, not the first dozen again
        x = e.load(symbol, p)
        if x is None:
            continue
        events = [v for v in e.detect(x)["P2"] if v["T"] < LIMIT][:2]
        if not events:
            continue
        symbols += 1
        for event in events:
            for tf in e.TFS:
                states = list(e.Event(x, event["T"], tf).walk())
                if len(states) < 40:
                    continue
                for st in states[20::max(len(states) // 4, 1)]:
                    i, now = st["i"], st["now"]
                    # walk() yields live containers (the fired set and pivot list keep growing), so the state must be read at the moment bar i is
                    # reached, exactly as the run itself does; a state kept from a finished walk would show signals from later bars.
                    ev1 = e.Event(x, event["T"], tf)
                    st1 = next(s for s in ev1.walk() if s["i"] == i)
                    full = snapshot(ev1, st1, x, btc)
                    for kind, data in (("removed", rebuild(x, x["m15"][x["m15"].index < now], now)), ("scrambled", scrambled(x, now, rng))):
                        ev2 = e.Event(data, event["T"], tf)
                        st2 = next((s for s in ev2.walk() if s["i"] == i), None)
                        other = None if st2 is None else snapshot(ev2, st2, data, btc)
                        checked[tf] += 1
                        if other != full:
                            differences += 1
                            print("DIFF", symbol, tf, i, kind, [(k, a, b) for k, (a, b) in enumerate(zip(full, other or ())) if a != b][:3])
                    liquidity_flags.add(full[8])
            cut = rebuild(x, x["m15"][x["m15"].index < event["T"]], event["T"])
            a = [v["T"] for v in e.detect(x)["P2"] if v["T"] <= event["T"]]
            for name in e.DEFS:
                full_d = [v["T"] for v in e.detect(x)[name] if v["T"] <= event["T"]]
                cut_d = [v["T"] for v in e.detect(cut)[name]]
                differences += full_d != cut_d
            checked.setdefault("detection", 0)
            checked["detection"] += len(e.DEFS) if a is not None else 0
        if symbols >= 20:
            break
    print("symbols", symbols, "checks", checked, "differences", differences, "data/liquidity filter outcomes seen", sorted(liquidity_flags))


if __name__ == "__main__":
    main()
