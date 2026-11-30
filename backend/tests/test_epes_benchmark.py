"""EPES research checks on SYNTHETIC price series (test data, not market data): the X7 benchmark uses the strategy's breakdown level,
and volume after the signal never changes a decision."""
import numpy as np
import pandas as pd

from app.delta_lab import epes as e


def _series(hours: list[float], extra_volume_after: int | None = None) -> dict:
    t = pd.date_range("2025-03-01", periods=len(hours) * 4, freq="15min", tz="UTC")
    c = np.repeat(np.array(hours, float), 4)
    m15 = pd.DataFrame({"o": c, "h": c * 1.002, "l": c * 0.998, "c": c, "v": 50_000.0}, index=t)
    if extra_volume_after is not None:
        m15.iloc[extra_volume_after:, m15.columns.get_loc("v")] *= 1000
    h1 = e.resample(m15, 60)
    known = h1.index + e.H
    return {"symbol": "TESTUSD", "cv": 1.0, "interval": 8.0, "expired": False, "m15": m15, "h1": h1, "usd1h": h1.v * h1.c, "usd15": m15.v * m15.c,
            "f8": pd.Series(0.01, index=known), "f90": pd.Series(0.01, index=known), "q": pd.Series(1000.0, index=known),
            "tf": {k: e.indicators(e.resample(m15, m)) for k, m in e.TFS.items()}}


# flat, pump to 200, pivot low 160, lower high 185, break to 150, retest 159 closing 155, then falls
SHAPE = [100] * 60 + [120, 150, 180, 200, 185, 170, 160, 170, 178, 185, 176, 170, 165, 150, 152, 155, 158.9, 155, 150, 140, 135] + [130] * 220
T = pd.date_range("2025-03-01", periods=len(SHAPE), freq="1h", tz="UTC")[61]


def _states(x):
    ev = e.Event(x, T, "1h")
    out = []
    for st in ev.walk():
        out.append((st["i"], ev.entry_state(st, pd.Series(dtype=float)), st["lower_high"], e.breakdown_level(ev.d["l"], st["pivots_low"], st["peak"], st["lower_high"])))
    return ev, out


def test_the_x7_benchmark_uses_the_same_breakdown_level_and_exit_as_the_strategy():
    x = _series(SHAPE)
    ev, states = _states(x)
    entries = [(i, s) for i, s, _lh, _lvl in states if s is not None]
    assert entries, "the synthetic shape must produce an EPES structure"
    r = e.run_event(x, T, "1h", pd.Series(dtype=float), np.random.default_rng(1))
    x7 = {i: (stop, level) for i, stop, level in r["bench"]["strict_x7"]}
    for i, structure in entries:
        assert i in x7, "the strategy's signal bar is an eligible X7 benchmark bar"
        assert x7[i] == (structure["stop"], structure["level"])
        ours = e.trade(ev, i, structure["stop"], structure["level"], "X7")
        theirs = e.trade(ev, i, x7[i][0], x7[i][1], "X7")
        assert ours == theirs and ours is not None
    assert all(ev.d["c"][i] < level for i, (_stop, level) in x7.items()), "never a draw whose exit is already triggered at entry"
    by_bar = {i: lvl for i, _s, _lh, lvl in states}
    assert all(level == by_bar[i] for i, (_stop, level) in x7.items())


def test_x7_exits_after_a_close_back_above_the_level():
    hours = SHAPE[:78] + [150, 176, 178] + [130] * 200               # after the retest the price closes back above 160
    x = _series(hours)
    ev, states = _states(x)
    i, structure = next((i, s) for i, s, _lh, _lvl in states if s is not None)
    tr = e.trade(ev, i, structure["stop"], structure["level"], "X7")
    assert tr["reason"] == "signal" and tr["exit"] > structure["level"]


def test_volume_after_the_signal_changes_costs_only_never_a_decision():
    x = _series(SHAPE)
    ev, states = _states(x)
    i, structure = next((i, s) for i, s, _lh, _lvl in states if s is not None)
    now = e.bar_end(ev.d["t"], i, 60)
    cut = int(x["m15"].index.searchsorted(now))
    y = _series(SHAPE, extra_volume_after=cut)
    ev2, states2 = _states(y)
    assert dict((a, b) for a, b, *_ in states2)[i] == structure
    assert e.data_ok(x, now) == e.data_ok(y, now)
    a, b = e.trade(ev, i, structure["stop"], structure["level"], "X1"), e.trade(ev2, i, structure["stop"], structure["level"], "X1")
    assert (a["entry_t"], a["entry"], a["stop"]) == (b["entry_t"], b["entry"], b["stop"])      # the decision is identical
    assert a["slip_pct"] >= b["slip_pct"]                                                       # only the cost of filling depends on that hour's volume
