"""A buy call is kept only when the stock's own history pays off at its levels; the odds never leave the server. Test data: hand-made level dicts."""
from app.services.call_tracker import strip_odds
from app.services.stock_verdict import ODDS_REASON, favourable_odds, gate_on_own_odds


def _levels(p_target, p_stop, entry=100.0, stop=95.0, t1=110.0):
    return {"planned_entry": entry, "stop": stop, "targets": [{"price": t1}],
            "timing": {"target": {"chance_pct": p_target, "sessions": 9, "by": "2026-12-28"}, "stop": {"chance_pct": p_stop, "sessions": 4, "by": "2026-12-19"},
                       "neither_pct": 100 - p_target - p_stop, "window_sessions": 15, "sample": 480, "basis": "x"}}


def test_a_call_whose_history_favours_the_stop_becomes_watch_without_figures():
    d = {"verdict": "buy_now", "size": 0.5, "reasons": ["Bullish engine read."], "levels": _levels(1.6, 68.5)}
    gate_on_own_odds(d)
    assert d["verdict"] == "watch" and d["size"] == 0.0 and d["reasons"][0] == ODDS_REASON
    assert not any(ch.isdigit() for ch in ODDS_REASON)


def test_expected_value_uses_reward_and_risk():
    assert favourable_odds(_levels(40, 50)) is True          # 40 x 10 > 50 x 5
    assert favourable_odds(_levels(20, 50)) is False         # 20 x 10 < 50 x 5
    assert favourable_odds({"planned_entry": 100, "stop": 95, "targets": [{"price": 110}]}) is None
    d = {"verdict": "buy_on_trigger", "size": 0.5, "reasons": [], "levels": _levels(40, 50)}
    gate_on_own_odds(d)
    assert d["verdict"] == "buy_on_trigger"


def test_odds_are_stripped_from_every_timing_dict():
    out = strip_odds({"rows": [{"levels": {"swing": _levels(40, 50)}}], "timing": None})
    t = out["rows"][0]["levels"]["swing"]["timing"]
    assert t == {"target": {"sessions": 9, "by": "2026-12-28"}, "stop": {"sessions": 4, "by": "2026-12-19"}, "window_sessions": 15}
