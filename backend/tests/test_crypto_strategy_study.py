"""Unit tests for scripts/crypto_strategy_study.py. Synthetic candles only: no network call to Delta, no database."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from crypto_strategy_study import (  # noqa: E402
    GST, Costs, Exits, Sizing, align_higher, pivot_scores, resample, simulate,
)

T0 = 1_767_225_600  # 2026-01-01 00:00 UTC


def frame(rows, step=60, t0=T0):
    return pd.DataFrame([{"time": t0 + i * step, "open": o, "high": h, "low": l, "close": c, "volume": v}
                         for i, (o, h, l, c, v) in enumerate(rows)])


def flat(n, p=100.0):
    return [(p, p + 0.1, p - 0.1, p, 10.0) for _ in range(n)]


NO_COST = Costs(0.0, slip_bps=0.0, stop_slip_bps=0.0)


def atr_ones(n):
    return np.ones(n)


def sig_at(n, i, d=1):
    s = np.zeros(n, dtype=int)
    s[i] = d
    return s


def test_long_fills_next_open_and_hits_target():
    rows = flat(5) + [(100, 100.5, 99.9, 100.4, 10), (100.4, 102.5, 100.3, 102.2, 10)] + flat(3, 102.2)
    df = frame(rows)
    run = simulate(df, 60, sig_at(len(df), 4), Exits("points", 1.0, "points", 2.0), Sizing(1.0, 100.0), NO_COST, atr_ones(len(df)))
    t = run["trades"][0]
    assert t["entry"] == 100 and t["reason"] == "target" and t["exit"] == pytest.approx(102.0)
    assert t["net_bps"] == pytest.approx(200.0)
    # risk 1% of 10,000 with a 1-point stop at 100 -> notional 10,000 -> +200 pnl
    assert t["pnl"] == pytest.approx(200.0)


def test_stop_first_when_both_inside_one_bar():
    rows = flat(5) + [(100, 103, 98, 100, 10)] + flat(2)
    df = frame(rows)
    run = simulate(df, 60, sig_at(len(df), 4), Exits("points", 1.0, "points", 2.0), Sizing(1.0, 100.0), NO_COST, atr_ones(len(df)))
    assert run["trades"][0]["reason"] == "stop" and run["trades"][0]["exit"] == pytest.approx(99.0)


def test_gap_through_stop_fills_at_open():
    rows = flat(5) + [(100, 100.2, 99.5, 100, 10), (97, 97.5, 96, 97, 10)] + flat(2, 97)
    df = frame(rows)
    run = simulate(df, 60, sig_at(len(df), 4), Exits("points", 1.0), Sizing(1.0, 100.0), NO_COST, atr_ones(len(df)))
    assert run["trades"][0]["exit"] == pytest.approx(97.0)


def test_fees_with_gst_on_both_fills():
    rows = flat(5) + [(100, 100.5, 99.9, 100.4, 10), (100.4, 102.5, 100.3, 102.2, 10)] + flat(3, 102.2)
    df = frame(rows)
    costs = Costs(0.0005, slip_bps=0.0, stop_slip_bps=0.0)
    t = simulate(df, 60, sig_at(len(df), 4), Exits("points", 1.0, "points", 2.0), Sizing(1.0, 100.0), costs, atr_ones(len(df)))["trades"][0]
    fee = 0.0005 * (1 + GST)
    assert t["fees_bps"] == pytest.approx(fee * (1 + 1.02) * 1e4)
    assert t["net_bps"] == pytest.approx(200.0 - t["fees_bps"])


def test_breakeven_moves_stop_after_threshold_and_applies_next_bar():
    rows = flat(5) + [(100, 100.8, 99.95, 100.7, 10), (100.7, 100.75, 99.0, 99.2, 10)] + flat(2, 99.2)
    df = frame(rows)
    run = simulate(df, 60, sig_at(len(df), 4), Exits("points", 1.0, breakeven_r=0.7), Sizing(1.0, 100.0), NO_COST, atr_ones(len(df)))
    t = run["trades"][0]
    assert t["reason"] == "breakeven" and t["exit"] == pytest.approx(100.0)


def test_time_stop_exits_at_next_open():
    df = frame(flat(5) + flat(10, 100))
    run = simulate(df, 60, sig_at(len(df), 4), Exits("points", 5.0, time_stop_bars=3), Sizing(1.0, 100.0), NO_COST, atr_ones(len(df)))
    t = run["trades"][0]
    assert t["reason"] == "time" and t["bars"] == 4      # entered bar 5, flagged at bar 7's close, out at bar 8's open


def test_opposite_signal_closes_and_reverses():
    df = frame(flat(12))
    s = np.zeros(len(df), dtype=int)
    s[3], s[6] = 1, -1
    run = simulate(df, 60, s, Exits("points", 5.0, opposite_exit=True), Sizing(1.0, 100.0), NO_COST, atr_ones(len(df)))
    assert [x["reason"] for x in run["trades"]] == ["opposite_signal", "end_of_data"]
    assert [x["dir"] for x in run["trades"]] == [1, -1]


def test_daily_loss_limit_blocks_new_entries_that_day():
    rows = flat(3) + [(100, 100.1, 90, 90, 10)] + flat(6, 90)
    df = frame(rows)
    s = np.zeros(len(df), dtype=int)
    s[2], s[6] = 1, 1
    run = simulate(df, 60, s, Exits("points", 5.0), Sizing(10.0, 100.0, daily_loss_pct=5.0), NO_COST, atr_ones(len(df)))
    assert len(run["trades"]) == 1           # a 10% loss halts the day; the second signal is ignored


def test_funding_long_pays_positive_rate():
    df = frame(flat(5) + flat(10), step=3600)
    ft = df.time.to_numpy(np.int64)
    fv = np.full(len(ft), 0.0008)            # 0.08% per 8 hours
    costs = Costs(0.0, slip_bps=0.0, stop_slip_bps=0.0, fund_t=ft, fund_v=fv)
    t = simulate(df, 3600, sig_at(len(df), 4), Exits("points", 5.0, time_stop_bars=8), Sizing(1.0, 100.0), costs, atr_ones(len(df)))["trades"][0]
    assert t["funding_bps"] == pytest.approx(8 * 0.0008 / 8 * 1e4)


def test_align_higher_uses_only_closed_bars():
    base_t = np.array([T0 + 900 * k for k in range(8)])
    hi_t = np.array([T0, T0 + 3600])
    vals = np.array([1.0, 2.0])
    out = align_higher(base_t, 900, hi_t, 3600, vals)
    # the first hour closes at T0+3600 = close of base bar 3
    assert np.isnan(out[:3]).all() and (out[3:7] == 1.0).all() and out[7] == 2.0


def test_pivot_signal_only_on_confirmation_bar():
    rows = flat(90)
    p = 70
    rows[p] = (100, 100.1, 95, 99, 50.0)
    for k in range(1, 6):
        rows[p + k] = (100, 100.1, 99.5, 100, 10.0)
    rows[p + 5] = (99.6, 101.5, 99.5, 101.4, 10.0)
    score, _ = pivot_scores(frame(rows))
    assert score[p] == 0 and score[p + 5] > 0


def test_resample_drops_incomplete_bars():
    df = frame(flat(7), step=300)
    out = resample(df, 300, 1800)
    assert len(out) == 1 and out.time.iloc[0] == T0
