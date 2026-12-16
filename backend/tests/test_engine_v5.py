from datetime import date

import numpy as np
import pandas as pd

from app.services import engine_v5 as v5

AS_OF = date(2026, 12, 16)


def year(y, revenue, pat, *, cfo=None, equity=1000.0, debt=100.0, cash=50.0, interest=10.0, pbt=None, dep=20.0, capex=40.0, assets=2000.0, basis="consolidated"):
    pbt = pat * 1.3 if pbt is None else pbt
    return {"period_type": "annual", "period_end": date(y, 3, 31), "statement_basis": basis, "revenue": revenue, "net_income": pat,
            "operating_cash_flow": pat * 1.1 if cfo is None else cfo, "total_equity": equity, "total_debt": debt, "total_assets": assets,
            "shares_outstanding": 100.0, "free_cash_flow": None,
            "extra_metrics": {"interest_expense": {"value": str(interest)}, "profit_before_tax": {"value": str(pbt)}, "depreciation": {"value": str(dep)},
                              "cash": {"value": str(cash)}, "capital_expenditure": {"value": str(capex)}, "other_income": {"value": "5"}}}


def good_company(**kw):
    rows = [year(2022 + i, 1000 * 1.15 ** i, 180 * 1.15 ** i, equity=800 * 1.12 ** i, **kw) for i in range(5)]
    return v5.annual_rows(rows)


def test_rebuilds_ebit_and_ebitda_from_filed_figures_not_a_stored_operating_profit():
    r = v5.annual_rows([year(2025, 1000, 100, pbt=130, interest=10, dep=20)])[0]
    assert r["ebit"] == 130 + 10 - 5 and r["ebitda"] == r["ebit"] + 20 and r["fcf"] == r["cfo"] - 40


def test_quality_business_at_a_low_price_is_a_buy_with_usable_levels():
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[])
    assert res["decision"] == "buy_now" and res["label"] in ("Buy", "Strong buy")
    lv = res["levels"]
    assert float(lv["stop"]) < float(lv["planned_entry"]) < float(lv["targets"][0]["price"])
    assert res["quality"] in ("High", "Good") and res["fair_value"]["base"] is not None
    assert "score" not in str(res["why"]).lower()


def test_same_business_above_the_buy_price_waits_for_price():
    fv = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[])["fair_value"]
    res = v5.long_term(good_company(), kind="operating", price=float(fv["base"]) * 1.05, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[])
    assert res["decision"] == "buy_on_trigger" and res["label"] == "Wait for price"
    assert float(res["levels"]["planned_entry"]) == float(fv["buy_below"])


def test_a_red_flag_decides_even_when_data_is_short():
    rows = v5.annual_rows([year(2025, 1000, -50, equity=-10), year(2026, 900, -80, equity=-90)])
    res = v5.long_term(rows, kind="operating", price=10.0, shares=100.0, as_of=AS_OF)
    assert res["decision"] == "avoid" and any("negative" in f for f in res["flags"])


def test_heavy_pledge_is_a_red_flag():
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=35.0, governance_events=[])
    assert res["decision"] == "avoid"


def test_three_years_is_not_enough_for_a_long_term_call():
    rows = good_company()[-3:]
    res = v5.long_term(rows, kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0)
    assert res["decision"] == "not_assessable" and res["confidence"] is None


def test_stale_annual_results_are_not_enough():
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=date(2027, 12, 1), pledge_pct=0.0)
    assert res["decision"] == "not_assessable"


def test_lenders_are_exempt_from_interest_cover_and_cash_conversion():
    rows = v5.annual_rows([year(2022 + i, 1000 * 1.12 ** i, 150 * 1.12 ** i, cfo=-500, interest=900, pbt=200 * 1.12 ** i, equity=1000 * 1.1 ** i, assets=10000 * 1.1 ** i)
                           for i in range(5)])
    res = v5.long_term(rows, kind="lender", price=100.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[])
    assert not res["flags"] and not any("cash" in w for w in res["warnings"])
    assert res["fair_value"] is None or res["fair_value"]["method"] == "justified price to book"


def test_weak_cash_conversion_caps_at_watch_and_is_a_warning_not_a_score():
    res = v5.long_term(good_company(cfo=10.0), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[])
    assert res["decision"] in ("watch", "avoid") and any("cash" in w for w in res["warnings"])


def test_missing_governance_data_is_disclosed_not_assumed_clean():
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=None)
    assert any("not checked" in n for n in res["notes"])


def test_industry_peers_replace_fixed_anchors_when_there_are_enough():
    m = v5.quality_metrics(v5.last_years(good_company(), 5), "operating")
    peers = [{k: (val * 0.5 if isinstance(val, float) else val) for k, val in m.items()} for _ in range(8)]
    q = v5.quality_score(m, "operating", peers)
    assert q["basis"] in ("industry", "mixed") and q["score"] is not None


def _daily(n=320, start=100.0, drift=0.002, vol=0.01, volume=2_000_000.0, seed=1):
    rng = np.random.default_rng(seed)
    close = start * np.cumprod(1 + drift + rng.normal(0, vol, n))
    idx = pd.bdate_range(end="2026-12-16", periods=n)
    return pd.DataFrame({"open": close * 0.998, "high": close * 1.01, "low": close * 0.99, "close": close, "volume": volume}, index=idx)


def test_positional_falling_trend_is_avoid_and_rising_trend_is_not():
    down = _daily(drift=-0.003)
    assert v5.positional(down, rs_pct=20.0, quarters=[], long_term_decision="watch", results_in_sessions=None)["decision"] == "avoid"
    up = _daily(drift=0.003)
    res = v5.positional(up, rs_pct=90.0, quarters=[], long_term_decision="watch", results_in_sessions=None)
    assert res["decision"] in ("watch", "buy_now", "buy_on_trigger") and res["exits"]


def test_positional_needs_enough_history():
    assert v5.positional(_daily(n=100), rs_pct=90.0, quarters=[], long_term_decision=None, results_in_sessions=None)["decision"] == "not_assessable"


def test_swing_illiquid_stock_is_avoid():
    thin = _daily(volume=100.0)
    assert v5.swing(thin, bench=None, long_term_decision=None, results_in_sessions=None)["decision"] == "avoid"


def test_swing_and_positional_follow_a_long_term_red_flag():
    up = _daily(drift=0.003)
    assert v5.swing(up, bench=None, long_term_decision="avoid", results_in_sessions=None)["decision"] == "avoid"
    assert v5.positional(up, rs_pct=95.0, quarters=[], long_term_decision="avoid", results_in_sessions=None)["decision"] == "avoid"


def test_buy_levels_are_well_formed_whenever_a_horizon_says_buy():
    for seed in range(12):
        d = _daily(drift=0.002, seed=seed)
        bench = d["close"] * 0 + np.linspace(100, 120, len(d))
        res = v5.assess(annual=good_company(), quarters=[], kind="operating", daily=d, bench=bench, as_of=AS_OF, shares=100.0, pledge_pct=0.0)
        for h, hv in res["horizons"].items():
            assert hv["decision"] in v5.LABELS
            if hv["decision"] in v5.BUY:
                lv = hv["levels"]
                assert float(lv["stop"]) < float(lv["planned_entry"]) < float(lv["targets"][0]["price"]), (seed, h)
                assert float(lv["entry_zone"]["low"]) <= float(lv["entry_zone"]["high"])
        assert res["headline"]["horizon"] in v5.HORIZONS


def test_public_section_hides_internal_scores_and_odds():
    d = _daily(drift=0.002)
    res = v5.assess(annual=good_company(), quarters=[], kind="operating", daily=d, bench=None, as_of=AS_OF, shares=100.0, pledge_pct=0.0)
    out = v5.public(res)
    text = str(out)
    assert "_internal" not in text and "chance_pct" not in text


def test_report_shows_v5_and_keeps_v4_as_background(monkeypatch):
    from app.config import settings
    from app.services import research_report as rr
    monkeypatch.setattr(settings, "verdict_engine", "v5")
    res = v5.assess(annual=good_company(), quarters=[], kind="operating", daily=_daily(), bench=None, as_of=AS_OF, shares=100.0, pledge_pct=0.0)
    got = rr._engine_v5({"engine_v5": res}, held=False, stale=False)
    assert got["engine"]["version"] == v5.VERSION and set(got["engine"]["horizons"]) == set(v5.HORIZONS)
    assert all("_internal" not in hv for hv in got["engine"]["horizons"].values())
    stale = rr._engine_v5({"engine_v5": res}, held=False, stale=True)
    assert all(hv["decision"] == "not_assessable" for hv in stale["engine"]["horizons"].values()) and stale["levels"] == {}
    monkeypatch.setattr(settings, "verdict_engine", "v4")
    assert rr._engine_v5({"engine_v5": res}, held=False, stale=False) is None
    assert rr._engine_v5({}, held=False, stale=False) is None


def test_a_watch_never_shows_a_buy_like_confidence():
    res = v5.positional(_daily(drift=0.003), rs_pct=95.0, quarters=[], long_term_decision="watch", results_in_sessions=None)
    if res["decision"] == "watch":
        assert res["confidence"] <= v5.WATCH_MAX_CONFIDENCE
