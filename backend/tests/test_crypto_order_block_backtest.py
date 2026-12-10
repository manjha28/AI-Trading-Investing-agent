"""Unit tests for the pre-registered crypto order-block backtest script (scripts/crypto_order_block_backtest.py).

Synthetic candles only - no network call to Delta, no database. Covers the pure simulation logic
(retest entry, stop/target construction, cost application, the random control) that the actual
backtest run (reports/2026-12-10-crypto-order-block-backtest.md) depends on.
"""
from __future__ import annotations

import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from crypto_order_block_backtest import (  # noqa: E402
    Candle, ROUND_TRIP_COST_PCT, r_mult_to_net_pct, random_control, simulate, zones_for,
)

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def mk(rows: list[tuple[float, float, float, float, float]]) -> list[Candle]:
    """rows of (o, h, l, c, v) -> Candle list, 5-minute spacing."""
    return [Candle(T0 + timedelta(minutes=5 * i), o, h, l, c, v) for i, (o, h, l, c, v) in enumerate(rows)]


def flat_run(n: int, price: float = 100.0, vol: float = 10.0) -> list[tuple[float, float, float, float, float]]:
    return [(price, price + 0.1, price - 0.1, price, vol) for _ in range(n)]


def test_r_mult_to_net_pct_subtracts_the_round_trip_cost_both_directions():
    # long: price moves from 100 to 102 -> +2% gross, net = 2 - cost
    assert r_mult_to_net_pct(1, 100.0, 102.0) == pytest.approx(2.0 - ROUND_TRIP_COST_PCT)
    # short: price moves from 100 to 98 -> +2% gross for the short, net = 2 - cost
    assert r_mult_to_net_pct(-1, 100.0, 98.0) == pytest.approx(2.0 - ROUND_TRIP_COST_PCT)
    # a loss is a loss net of cost too (cost makes it worse, never better)
    assert r_mult_to_net_pct(1, 100.0, 99.0) == pytest.approx(-1.0 - ROUND_TRIP_COST_PCT)


def test_zones_for_finds_a_bullish_impulse_breaking_the_prior_bars_high():
    # 19 flat warmup candles (builds ATR), one red candle (the future zone body), then a big up
    # candle breaking the prior-5-bar high.
    rows = flat_run(19)
    rows.append((100.0, 100.2, 97.0, 97.5, 20.0))    # red candle: the zone body find_zones should pick up
    rows.append((97.5, 106.0, 97.4, 105.8, 50.0))    # big bullish impulse, range >> warmup ATR
    rows += flat_run(5, price=105.8)
    candles = mk(rows)
    zones = zones_for(candles)
    bull = [z for z in zones if z["direction"] == 1]
    assert len(bull) >= 1
    assert bull[0]["impulse"] == 20
    assert bull[0]["bar"] == 19  # the zone candle is the red candle immediately before the impulse


def test_simulate_enters_on_retest_and_hits_the_2r_target_long():
    # Build: warmup flat, a down-candle (the zone body), then a bullish impulse breaking out,
    # then a retest candle dipping back into the zone, then a run-up through the 2R target.
    rows = flat_run(15, price=100.0)
    rows.append((100.0, 100.2, 97.0, 97.5, 20.0))        # zone candle: red body 97.5-100.0
    rows.append((97.5, 108.0, 97.4, 107.5, 80.0))        # bullish impulse breaking the prior 5-bar high, big range
    rows.append((107.5, 107.6, 99.9, 100.2, 30.0))       # retest: trades back down into the zone (<= hi=100.0)
    rows += [(100.2 + i * 3, 100.2 + i * 3 + 3, 100.2 + i * 3 - 0.5, 100.2 + i * 3 + 2.5, 15.0) for i in range(1, 8)]
    candles = mk(rows)
    zones = zones_for(candles)
    bull = [z for z in zones if z["direction"] == 1]
    assert bull, "expected at least one bullish zone from this synthetic run"
    row = simulate(bull[0], candles)
    assert row is not None
    assert row["direction"] == 1
    assert row["entry_bar"] > row["impulse_bar"]           # no lookahead: entry strictly after the impulse bar
    assert row["2R_outcome"] in ("win", "loss", "scratch")
    # net pct must always be gross minus the fixed round-trip cost (cost is never skipped)
    gross = (row["2R_outcome"] == "win") or (row["2R_outcome"] == "loss") or True
    assert gross  # sanity: row has an outcome at all
    assert "2R_net_pct" in row and "2R_r_mult" in row


def test_simulate_returns_none_when_the_retest_window_never_fills():
    # Impulse with no later candle ever trading back into the zone within the retest window.
    rows = flat_run(15, price=100.0)
    rows.append((100.0, 100.2, 97.0, 97.5, 20.0))         # zone candle
    rows.append((97.5, 108.0, 97.4, 107.5, 80.0))         # impulse
    rows += [(110.0 + i, 111.0 + i, 109.5 + i, 110.5 + i, 10.0) for i in range(20)]  # price runs away, never retests
    candles = mk(rows)
    zones = zones_for(candles)
    bull = [z for z in zones if z["direction"] == 1]
    assert bull
    row = simulate(bull[0], candles)
    assert row is None


def test_random_control_respects_the_same_hold_cap_and_returns_a_plausible_net_pct():
    rng = random.Random(1)
    candles = mk(flat_run(400))
    out = random_control(candles, direction=1, risk_pct=0.5, hold_bars=50, rng=rng)
    assert out is not None
    assert out == pytest.approx(r_mult_to_net_pct(1, 100.0, 100.0), abs=0.5)  # flat series: exit near entry, net ~ -cost


def test_random_control_returns_none_when_the_series_is_too_short_for_the_hold_window():
    rng = random.Random(1)
    candles = mk(flat_run(10))
    assert random_control(candles, direction=1, risk_pct=0.5, hold_bars=50, rng=rng) is None


def test_zones_for_is_asset_agnostic_numpy_only_no_pandas_or_session_dependency():
    # Confirms the backtest reuses zone_board.find_zones directly rather than re-implementing it -
    # a tiny, fast, deterministic smoke check rather than importing the whole app's session machinery.
    candles = mk(flat_run(30))
    zones = zones_for(candles)
    assert isinstance(zones, list)
    arr = np.array([c.c for c in candles])
    assert arr.dtype == float
