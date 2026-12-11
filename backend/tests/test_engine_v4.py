"""Engine v4: one decision and one confidence per horizon, built on v1, v2, v3 and the ML screener; the trained model counts only once validated."""
import random

from app.services import engine_v4 as e

V1_BUY = {"recommendation": "BUY", "score": 72, "scored_weight": 0.9}
V1_AVOID = {"recommendation": "AVOID", "score": 30, "scored_weight": 0.9}


def v3(verdict="buy_now", score=75, grade="A", d=95, cal=40, base=33, n=300, veto=None, l_=60):
    return {"verdict": verdict, "veto": veto, "grade": grade, "evidence": {"score": score, "D": d, "L": l_},
            "confidence": {"calibrated": cal, "base_rate_pct": base, "n_matches": n}}


def test_strong_buy_keeps_its_verdict_with_a_high_confidence():
    out = e.assess("positional", v1=V1_BUY, v3=v3(), factor_pct=85, screener_pct=80)
    assert out["decision"] == "buy_now" and out["label"] == "Buy now"
    assert out["confidence"] >= 70 and out["band"] == "High"
    assert 0 < len(out["why"]) <= 4


def test_a_weak_buy_is_shown_as_watch():
    out = e.assess("positional", v1={"recommendation": "HOLD", "score": 50, "scored_weight": 0.9}, v3=v3(score=35, grade="C", cal=25, base=33), factor_pct=30, screener_pct=20)
    assert out["decision"] == "watch"
    assert out["confidence"] < e.BUY_MIN_CONFIDENCE


def test_avoid_turns_the_score_around_and_a_held_stock_is_reviewed():
    bear = v3(verdict="avoid", score=20, grade=None, cal=20, base=33, veto="event")
    avoid = e.assess("swing", v1=V1_AVOID, v3=bear, factor_pct=15, screener_pct=10)
    assert avoid["decision"] == "avoid" and avoid["confidence"] >= 70
    assert any("Results or a company event" in w for w in avoid["why"])
    held = e.assess("swing", v1=V1_AVOID, v3=bear, factor_pct=15, screener_pct=10, held=True)
    assert held["decision"] == "review_exit" and held["label"] == "Review holding"


def test_stale_or_missing_data_has_no_call_and_no_number():
    assert e.assess("swing", v1=V1_BUY, v3=v3(), stale=True)["confidence"] is None
    none = e.assess("swing", v1=None, v3=None)
    assert none["decision"] == "not_assessable" and none["confidence"] is None and none["band"] is None
    thin = e.assess("swing", v1=V1_BUY, v3=v3(d=30))
    assert thin["decision"] == "not_assessable"


def test_missing_parts_pull_the_score_toward_50_never_up():
    full = e.assess("positional", v1=V1_BUY, v3=v3(), factor_pct=90, screener_pct=90)
    thin = e.assess("positional", v1=V1_BUY, v3={**v3(), "confidence": {}}, factor_pct=None, screener_pct=None)
    assert 50 <= thin["confidence"] < full["confidence"]


def test_the_model_is_left_out_until_it_passes_its_test():
    base = e.assess("positional", v1=V1_BUY, v3=v3(), factor_pct=85, screener_pct=80)
    shadow = e.assess("positional", v1=V1_BUY, v3=v3(), factor_pct=85, screener_pct=80, ml={"p": 0.9, "p0": 0.33, "validated": False, "auc": 0.52})
    assert shadow["confidence"] == base["confidence"]
    ml_row = next(p for p in shadow["parts"] if p["key"] == "ml_model")
    assert not ml_row["used"] and "not used yet" in ml_row["note"]
    used = e.assess("positional", v1=V1_BUY, v3=v3(), factor_pct=85, screener_pct=80, ml={"p": 0.9, "p0": 0.33, "validated": True, "auc": 0.62})
    assert used["confidence"] > base["confidence"]


def test_v1_alone_still_gives_a_call():
    out = e.assess("long_term", v1=V1_BUY, v3=None, factor_pct=70)
    assert out["decision"] in ("buy_on_trigger", "watch") and out["confidence"] is not None


def test_headline_prefers_the_most_actionable_then_the_most_confident():
    hs = {"swing": {"decision": "watch", "label": "Watch", "confidence": 90, "band": "High"},
          "positional": {"decision": "buy_on_trigger", "label": "Buy on trigger", "confidence": 60, "band": "Medium"},
          "long_term": {"decision": "buy_on_trigger", "label": "Buy on trigger", "confidence": 72, "band": "High"}}
    assert e.headline(hs)["horizon"] == "long_term"


def test_screener_percentiles_from_rank():
    assert e.screener_percentiles([("a", 1), ("b", 2), ("c", 3), ("d", None)]) == {"a": 100.0, "b": 50.0, "c": 0.0}


def test_training_validates_walk_forward_and_never_passes_long_term():
    rnd = random.Random(7)
    setups = []
    for i in range(400):
        good = rnd.random() < 0.5
        setups.append({"bins": {"setup": "pullback" if good else "blue_sky", "regime": rnd.choice(["uptrend", "downtrend"])},
                       "win": rnd.random() < (0.7 if good else 0.15), "finish": f"2024-01-{(i % 28) + 1:02d}T{i:04d}"})
    trade = e.train_horizon(setups)
    assert trade["validation"]["passed"] and trade["validation"]["auc"] >= e.ML_MIN_AUC
    lt = e.train_horizon(setups, walk_forward_possible=False)
    assert not lt["validation"]["passed"] and "walk-forward" in lt["validation"]["note"]
    model = {"horizons": {"swing": trade}}
    p_good = e.ml_probability("swing", {"setup": "pullback", "regime": "uptrend"}, model)
    p_bad = e.ml_probability("swing", {"setup": "blue_sky", "regime": "uptrend"}, model)
    assert p_good["p"] > p_bad["p"] and p_good["validated"]
    assert e.ml_probability("swing", None, model) is None


def test_the_shipped_model_loads_and_reports_its_tests():
    m = e.load_model()
    assert set(m["horizons"]) == set(e.HORIZONS)
    for hz in m["horizons"].values():
        assert "auc" in hz["validation"] and "passed" in hz["validation"]


def test_screener_percentiles_rerank_the_stocks_passed_in():
    assert e.screener_percentiles([("a", 4), ("b", 9)]) == {"a": 100.0, "b": 0.0}
