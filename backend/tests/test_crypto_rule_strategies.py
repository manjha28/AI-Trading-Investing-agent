"""Rule strategies (RC Scalper v3, HF momentum, PivotPulse, FC adaptive momentum, Multi_Trend) and their exit engine. TEST DATA only."""
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.crypto_delta import rule_strategies as rs
from app.crypto_delta.backtest import ContractSpec
from app.crypto_delta.candles import RESOLUTION_SECONDS, Candle
from app.crypto_delta.rule_strategies import RULE_STRATEGIES, Exits, Signals, run_rule_backtest
from app.crypto_delta.strategies import Strategy, resolve_params

D = Decimal
T0 = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
SPEC = ContractSpec("TESTUSD", D("1"), D("0.5"), D("0.001"), D("0.0002"))
MARGIN_SPEC = ContractSpec("MARGUSD", D("1"), D("0.5"), D("0.001"), D("0.0002"), initial_margin_pct=D("1"), maintenance_margin_pct=D("0.5"),
                           liquidation_penalty_factor=D("0.5"), position_size_limit=100000)


def bar(i: int, o, h, l, c, res: str = "15m", v="10") -> Candle:
    return Candle(T0 + timedelta(seconds=RESOLUTION_SECONDS[res] * i), D(str(o)), D(str(h)), D(str(l)), D(str(c)), D(v))


def flat(n: int, price=100, res="15m") -> list[Candle]:
    return [bar(i, price, price + 1, price - 1, price, res) for i in range(n)]


def walk(n: int, res: str = "15m", seed: int = 7) -> list[Candle]:
    rng = random.Random(seed)
    out, price = [], 2000.0
    for i in range(n):
        o = price
        price = max(10.0, price * (1 + rng.gauss(0, 0.004)))
        h, l = max(o, price) * (1 + abs(rng.gauss(0, 0.002))), min(o, price) * (1 - abs(rng.gauss(0, 0.002)))
        out.append(bar(i, f"{o:.2f}", f"{h:.2f}", f"{l:.2f}", f"{price:.2f}", res, v=f"{rng.uniform(5, 30):.2f}"))
    return out


@pytest.fixture
def fake(monkeypatch):
    """A test strategy whose signals and exits each test sets directly."""
    holder: dict = {}
    monkeypatch.setitem(rs.BUILDERS, "fake", lambda candles, p, r: (holder["sig"], holder["ex"]))
    strat = Strategy("fake", "fake", "", [], lambda c, p: [0] * len(c), runner="rules")

    def run(candles, sig, ex, **kw):
        holder["sig"], holder["ex"] = sig, ex
        args = dict(initial_capital=D("10000"), contracts=D("1"), slippage_bps=D("0"))
        args.update(kw)
        return run_rule_backtest(candles, kw.pop("res", "15m") if "res" in kw else _res(candles), strat, {"atr_period": 3}, kw.pop("spec", SPEC), **{k: v for k, v in args.items() if k != "spec"})
    return run


def _res(candles):
    step = int((candles[1].open_time - candles[0].open_time).total_seconds())
    return next(k for k, v in RESOLUTION_SECONDS.items() if v == step)


def sig(n, entries: dict[int, int], exit_long=(), exit_short=()) -> Signals:
    e = [0] * n
    for k, v in entries.items():
        e[k] = v
    return Signals(e, [i in exit_long for i in range(n)], [i in exit_short for i in range(n)])


def test_entry_fills_next_open_and_points_target_is_hit(fake):
    c = flat(10) + [bar(10, 100, 112, 99, 111)] + flat(5, 111)
    c = [bar(i, x.open, x.high, x.low, x.close) for i, x in enumerate(c)]
    r = fake(c, sig(len(c), {9: 1}), Exits("points", D("5"), "points", D("10")))
    t = r["trades"][0]
    assert t["entry_time"] == c[10].open_time.isoformat() and D(t["entry_price"]) == 100
    assert t["exit_reason"] == "target" and D(t["exit_price"]) == 110
    assert D(t["fees"]) == D("0.001") * (D(100) + D(110))


def test_breakeven_moves_stop_to_entry_plus_fees(fake):
    c = flat(5) + [bar(5, 100, 106, 100, 105), bar(6, 105, 105, 99, 99)] + flat(3, 99)
    c = [bar(i, x.open, x.high, x.low, x.close) for i, x in enumerate(c)]
    r = fake(c, sig(len(c), {4: 1}), Exits("points", D("5"), breakeven_r=D("1")))
    t = r["trades"][0]
    assert t["exit_reason"] == "breakeven" and D(t["exit_price"]) == D("100.0")   # 100 * (1 + 2 * 0.001) = 100.2, on the 0.5 tick -> 100.0
    assert D(t["gross_pnl"]) > 0


def test_trailing_stop_follows_the_best_price(fake):
    c = flat(5) + [bar(5, 100, 101, 99, 100)] + [bar(6 + k, 100 + 5 * k, 106 + 5 * k, 99 + 5 * k, 105 + 5 * k) for k in range(5)]
    c += [bar(11, 125, 126, 100, 101)] + flat(3, 101)
    c = [bar(i, x.open, x.high, x.low, x.close) for i, x in enumerate(c)]
    r = fake(c, sig(len(c), {4: 1}), Exits("points", D("5"), trail_atr=D("1"), trail_start_r=D("1")))
    t = r["trades"][0]
    assert t["exit_reason"] == "trailing_stop" and D(t["exit_price"]) > D(110)


def test_time_stop_and_signal_exit(fake):
    c = flat(30)
    r = fake(c, sig(30, {2: 1}), Exits("points", D("50"), max_hold_bars=5))
    assert r["trades"][0]["exit_reason"] == "time" and r["trades"][0]["bars_held"] == 5
    r = fake(c, sig(30, {2: 1}, exit_long={6}), Exits("points", D("50")))
    assert r["trades"][0]["exit_reason"] == "signal" and r["trades"][0]["bars_held"] == 4


def test_opposite_signal_closes_and_reverses_at_the_same_open(fake):
    c = flat(20)
    r = fake(c, sig(20, {2: 1, 8: -1}), Exits("points", D("50"), opposite_exit=True))
    first, second = r["trades"][0], r["trades"][1]
    assert first["exit_reason"] == "opposite_signal" and second["side"] == "short"
    assert first["exit_time"] == second["entry_time"] == c[9].open_time.isoformat()


def test_level_stop_on_the_wrong_side_skips_the_entry(fake):
    c = flat(10)
    s = sig(10, {3: 1})
    s.stop_long = [D("150")] * 10
    r = fake(c, s, Exits("level", D("0")))
    assert r["metrics"]["closed_trades"] == 0 and r["metrics"]["skipped_entries_bad_stop"] == 1


def test_daily_loss_halt_blocks_new_entries_that_day(fake):
    c = flat(4) + [bar(4, 100, 100, 80, 85)] + flat(20, 85)
    c = [bar(i, x.open, x.high, x.low, x.close) for i, x in enumerate(c)]
    r = fake(c, sig(len(c), {3: 1, 10: 1}), Exits("points", D("10"), daily_loss_pct=D("1")), sizing_mode="risk_pct", sizing_value=D("2"))
    assert r["metrics"]["closed_trades"] == 1 and r["metrics"]["skipped_entries_daily_loss"] == 1


def test_risk_sizing_and_margin_cap(fake):
    c = flat(10)
    r = fake(c, sig(10, {2: 1}), Exits("points", D("2")), sizing_mode="risk_pct", sizing_value=D("1"), spec=MARGIN_SPEC, leverage=D("10"))
    assert r["trades"][0]["contracts"] == "50"                 # 1% of 10,000 = 100 USD at a 2-point stop
    r = fake(c, sig(10, {2: 1}), Exits("points", D("2"), max_margin_pct=D("1")), sizing_mode="risk_pct", sizing_value=D("1"),
             spec=MARGIN_SPEC, leverage=D("10"))
    assert r["trades"][0]["contracts"] == "10"                 # margin capped at 1% of equity: 100 USD x 10 leverage / 100


@pytest.mark.parametrize("sid,res", [("rc_scalper_v3", "30m"), ("hf_momentum", "1h"), ("pivotpulse", "1m"),
                                     ("fc_adaptive_momentum", "4h"), ("multi_trend", "15m")])
def test_each_strategy_runs_at_its_defaults(sid, res):
    strategy = RULE_STRATEGIES[sid]
    params = resolve_params(strategy, {})
    candles = walk(3000, res)
    result = run_rule_backtest(candles, res, strategy, params, MARGIN_SPEC, initial_capital=D("10000"), contracts=D("1"),
                               slippage_bps=D("1"), leverage=D("5"))
    assert result["hypothetical"] is True and result["metrics"]["closed_trades"] > 0
    for t in result["trades"]:
        assert t["entry_time"] < t["exit_time"] or t["bars_held"] == 0


def test_signals_never_use_later_bars():
    candles = walk(1500, "15m")
    for sid in RULE_STRATEGIES:
        params = resolve_params(RULE_STRATEGIES[sid], {})
        full, _ = rs.BUILDERS[sid](candles, params, "15m")
        cut, _ = rs.BUILDERS[sid](candles[:1200], params, "15m")
        assert full.entry[:1200] == cut.entry, sid


def test_multi_trend_needs_hourly_or_smaller_candles_and_30m_exists():
    with pytest.raises(ValueError):
        rs.BUILDERS["multi_trend"](walk(500, "4h"), resolve_params(RULE_STRATEGIES["multi_trend"], {}), "4h")
    assert RESOLUTION_SECONDS["30m"] == 1800


def test_margin_pct_sizing_uses_that_share_of_equity_times_leverage(fake):
    c = flat(10)
    r = fake(c, sig(10, {2: 1}), Exits("points", D("2")), sizing_mode="margin_pct", sizing_value=D("15"), spec=MARGIN_SPEC,
             leverage=D("25"), initial_capital=D("100"))
    t = r["trades"][0]
    assert t["contracts"] == "3" and D(t["margin_used"]) <= D("15")        # 15% of 100 USD = 15 USD margin -> 375 USD at 25x -> 3 contracts of 100


def test_a_wallet_too_small_for_one_contract_skips_and_says_so(fake):
    c = flat(10, price=90000)
    spec = ContractSpec("BTCLIKE", D("0.001"), D("0.5"), D("0.0005"), D("0.0002"), initial_margin_pct=D("0.5"), maintenance_margin_pct=D("0.25"))
    r = fake(c, sig(10, {2: 1}), Exits("pct", D("1")), sizing_mode="margin_pct", sizing_value=D("20"), spec=spec, leverage=D("25"),
             initial_capital=D("10"))
    assert r["metrics"]["closed_trades"] == 0 and r["metrics"]["skipped_entries_size"] == 1   # one contract needs 3.6 USD margin, 20% of 10 is 2


def test_gst_and_funding_are_charged(fake):
    c = [bar(i, 100, 101, 99, 100, "1h") for i in range(10)]
    funding = {int(x.open_time.timestamp()): D("0.0008") for x in c}       # 0.08% per 8 hours, sampled hourly
    holder_sig, ex = sig(10, {1: 1}), Exits("points", D("50"))
    r = fake(c, holder_sig, ex, funding=funding, fee_multiplier=D("1.18"))
    t = r["trades"][0]
    assert D(t["fees"]) == (D("0.001") * D("1.18") * 200).quantize(D("0.01"))
    assert D(t["funding"]) == D("0.01") * 8 and D(t["net_pnl"]) == -(D(t["fees"]) + D(t["funding"]))   # 8 hours held: 8 x 100 x 0.0008 / 8
    assert r["metrics"]["total_funding"] == "0.08"


def test_entries_from_blocks_positions_before_the_start(fake):
    c = flat(20)
    r = fake(c, sig(20, {2: 1, 10: 1}), Exits("points", D("50"), max_hold_bars=3), entries_from=c[8].open_time)
    assert len(r["trades"]) == 1 and r["trades"][0]["entry_time"] == c[11].open_time.isoformat()


def test_rule_paper_forward_test_uses_the_back_test_engine(monkeypatch):
    from types import SimpleNamespace
    from app.crypto_delta import forward
    candles = walk(800, "4h")
    start = candles[500].open_time
    monkeypatch.setattr(forward, "fetch_spec", lambda symbol, transport=None: forward.Spec(symbol, D("1"), D("0.0005"), D("0.5"), 1, D("1"), D("0.5")))
    monkeypatch.setattr(forward, "sync_candles", lambda *a, **k: {})
    monkeypatch.setattr(forward, "load_candles", lambda db, s, r, a, b, now=None: [c for c in candles if a <= c.open_time < b])
    monkeypatch.setattr(forward, "_funding_map", lambda *a: None)
    params = {"strategy": "fc_adaptive_momentum", "strategy_name": "FC", "strategy_params": {"stop_atr_mult": "2.5", "take_profit_r": "5"},
              "sizing_mode": "margin_pct", "sizing_value": "10", "leverage": "5", "initial_capital": "1000"}
    ft = SimpleNamespace(params=params, resolution="4h", start_time=start, symbol="TESTUSD", contracts=1, slippage_bps=D("2"),
                         snapshot=None, last_error=None, last_run_at=None, updated_at=None, execute_live=False)
    db = SimpleNamespace(commit=lambda: None)
    now = candles[-1].open_time + timedelta(hours=4)
    snap = forward.run_once(db, ft, now)
    assert ft.last_error is None and snap["paper_only"] is True and snap["summary"]["starting_capital"] == "1000"
    for t in snap["trades"] + snap["open_positions"]:
        assert t["entry_time"] >= start.isoformat()
    assert snap["assumptions"]["fee_rate_per_fill"] == "0.000590"
