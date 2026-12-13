"""Live-signal trade plan: same stop/target rules as the backtester, quantised to the tick, unknown (None) when not computable."""
from types import SimpleNamespace

import numpy as np

from app.services import signal_levels
from app.services.intraday_strategy import StrategyDefinition


def defn(**over):
    base = {"name": "t", "market": "equity_in", "decision_timeframe": "1m"}
    base.update(over)
    return StrategyDefinition.model_validate(base)


def res(atr=None, levels=None):
    return SimpleNamespace(atr=atr or {}, stop_levels=levels or {})


def test_percent_stop_and_rr_target_rounded_to_the_tick():
    d = defn(stop={"mode": "percent", "value": 1}, target={"mode": "rr", "value": 2}, sizing={"method": "fixed_quantity", "value": 5})
    lv = signal_levels.compute(d, res(), 0, 250.03, "long")
    assert lv["entry"] == "250.05" and lv["stop"] == "247.55" and lv["target"] == "255.05"
    assert lv["risk_per_unit"] == "2.5" and lv["reward_risk"] == "2" and lv["size"]["quantity"] == "5"
    short = signal_levels.compute(d, res(), 0, 250.03, "short")
    assert short["stop"] == "252.55" and short["target"] == "245.05"


def test_atr_and_level_stops_use_the_signal_candle():
    atr = {14: np.array([np.nan, 2.0, 3.0])}
    d = defn(stop={"mode": "atr", "value": 1.5, "atr_length": 14}, target={"mode": "atr", "value": 3, "atr_length": 14})
    lv = signal_levels.compute(d, res(atr=atr), 1, 100, "long")
    assert (lv["stop"], lv["target"]) == ("97", "106")
    assert signal_levels.compute(d, res(atr=atr), 0, 100, "long")["stop"] is None          # ATR not ready: unknown, never zero
    lvl = defn(stop={"mode": "level", "value": 0}, target={"mode": "rr", "value": 1})
    ok = signal_levels.compute(lvl, res(levels={"long": np.array([95.0])}), 0, 100, "long")
    assert (ok["stop"], ok["target"]) == ("95", "105")
    through = signal_levels.compute(lvl, res(levels={"long": np.array([101.0])}), 0, 100, "long")
    assert through["stop"] is None and through["target"] is None and "already through" in through["note"]


def test_no_stop_means_no_risk_size_and_capital_based_sizes_give_the_rule():
    d = defn(sizing={"method": "risk_percent", "value": 1})
    lv = signal_levels.compute(d, res(), 0, 100, "long")
    assert lv["stop"] is None and lv["risk_per_unit"] is None and lv["size"]["quantity"] is None and "needs a stop" in lv["size"]["rule"]
    pe = signal_levels.compute(defn(sizing={"method": "percent_equity", "value": 10}), res(), 0, 100, "long")
    assert pe["size"]["quantity"] is None and "10% of capital" in pe["size"]["rule"]
    fn = signal_levels.compute(defn(market="crypto", sizing={"method": "fixed_notional", "value": 1000}), res(), 0, 30000, "long")
    assert fn["size"]["quantity"] == "0.033"
