"""V5 regression fixtures are synthetic TEST DATA and are never used by runtime paths."""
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


GOV_SINCE = date(2020, 1, 1)


def good_company(**kw):
    rows = [year(2022 + i, 1000 * 1.15 ** i, 180 * 1.15 ** i, equity=800 * 1.12 ** i, **kw) for i in range(5)]
    return v5.annual_rows(rows)


def test_rebuilds_ebit_and_ebitda_from_filed_figures_not_a_stored_operating_profit():
    r = v5.annual_rows([year(2025, 1000, 100, pbt=130, interest=10, dep=20)])[0]
    assert r["ebit"] == 130 + 10 - 5 and r["ebitda"] == r["ebit"] + 20 and r["fcf"] == r["cfo"] - 40


def test_mixed_field_basis_is_unknown_to_v5_even_when_row_basis_is_consolidated():
    source = year(2026, 1100.0, 150.0)
    source["source"] = "nse_results"
    source["field_sources"] = {
        "revenue": {"source": "nse_results", "basis": "consolidated"},
        "net_income": {"source": "yfinance", "basis": "standalone"},
        "total_equity": {"source": "yfinance", "basis": "standalone"},
    }
    got = v5.annual_rows([source])[0]
    assert got["revenue"] == 1100.0
    assert got["pat"] is None and got["equity"] is None


def test_quality_business_at_a_low_price_is_a_buy_with_usable_levels():
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)
    assert res["decision"] == "buy_now" and res["label"] in ("Buy", "Strong buy")
    lv = res["levels"]
    assert float(lv["stop"]) < float(lv["planned_entry"]) < float(lv["targets"][0]["price"])
    assert res["quality"] in ("High", "Good") and res["fair_value"]["base"] is not None
    assert res["fair_value"]["assumptions"]["discount_rate_pct"] == 12.0
    assert len(res["fair_value"]["sensitivity"]) == 9
    assert "score" not in str(res["why"]).lower()


def test_same_business_above_the_buy_price_waits_for_price():
    fv = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)["fair_value"]
    res = v5.long_term(good_company(), kind="operating", price=float(fv["base"]) * 1.05, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)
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
    res = v5.long_term(rows, kind="lender", price=100.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)
    assert not res["flags"] and not any("cash" in w for w in res["warnings"])
    assert res["fair_value"] is None or res["fair_value"]["method"] == "justified price to book"


def test_unknown_cash_is_not_zero_for_quality_or_dcf():
    rows = good_company()
    for row in rows:
        row["cash"] = None
    metrics = v5.quality_metrics(rows, "operating")
    assert metrics["returns"] is None and metrics["balance"] is None
    fv = v5.fair_value(rows, "operating", 50.0, 100.0)
    assert fv["status"] == "unavailable" and "cash" in fv["reason"]


def test_yahoo_period_end_without_official_filing_does_not_clear_results_risk():
    q = [{"period_end": date(2026, 9, 30), "basis": "consolidated", "revenue": 100.0, "pat": 10.0,
          "filed_on": None, "filed_on_verified": False}]
    note = v5.results_risk(q, date(2026, 12, 16), 14, None, 10, True)
    assert note and "verified official results filing date" in note


def test_verified_official_quarter_and_basis_can_clear_pending_results_check():
    q = [{"period_end": date(2026, 9, 30), "basis": "consolidated", "revenue": 100.0, "pat": 10.0,
          "filed_on": date(2026, 11, 10), "filed_on_verified": True}]
    assert v5.results_risk(q, date(2026, 12, 16), 1, None, 10, True) is None


def test_assess_keeps_lenders_watch_only_and_special_entities_not_assessable(monkeypatch):
    monkeypatch.setattr(v5, "positional", lambda *a, **k: {"decision": "buy_now", "label": "Buy", "confidence": 80, "levels": {"status": "available"}, "why": ["Trend passed."]})
    monkeypatch.setattr(v5, "swing", lambda *a, **k: {"decision": "buy_on_trigger", "label": "Buy on trigger", "confidence": 80, "levels": {"status": "available"}, "why": ["Setup passed."]})
    lender = v5.assess(annual=[], quarters=[], kind="lender", daily=pd.DataFrame({"close": [100.0]}), bench=None, as_of=AS_OF, shares=None)
    assert all(h["decision"] == "watch" and h["levels"] is None for h in (lender["horizons"]["positional"], lender["horizons"]["swing"]))
    trust = v5.assess(annual=[], quarters=[], kind="trust", daily=pd.DataFrame({"close": [100.0]}), bench=None, as_of=AS_OF, shares=None)
    assert all(h["decision"] == "not_assessable" and h["levels"] is None for h in (trust["horizons"]["positional"], trust["horizons"]["swing"]))


def test_weak_cash_conversion_caps_at_watch_and_is_a_warning_not_a_score():
    res = v5.long_term(good_company(cfo=10.0), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)
    assert res["decision"] in ("watch", "avoid") and any("cash" in w for w in res["warnings"])


def test_missing_governance_or_pledge_data_caps_long_term_at_watch():
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=None)
    assert res["decision"] == "watch" and any("could not be checked" in x for x in res["warnings"])
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=None, governance_events=[], governance_since=GOV_SINCE)
    assert res["decision"] == "watch" and any("pledge" in x for x in res["warnings"])
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=35.0, governance_events=None)
    assert res["decision"] == "avoid"                      # a known red flag still decides when other evidence is missing


def test_yearly_and_quarterly_comparisons_never_mix_statement_bases():
    rows = good_company()
    mixed = [dict(r) for r in rows]
    mixed[-2]["basis"] = "standalone"
    assert len(v5.last_years(mixed, 5)) == 1
    unknown = [dict(r) for r in rows]
    unknown[-1]["basis"] = None
    assert v5.last_years(unknown, 5) == []
    q = [{"period_end": date(2025, 6, 30), "basis": "consolidated", "revenue": 10.0, "pat": 1.0},
         {"period_end": date(2026, 6, 30), "basis": "standalone", "revenue": 12.0, "pat": 2.0}]
    assert v5.quarterly_growth(q)["comparisons"] == 0
    q[1]["basis"] = "consolidated"
    assert v5.quarterly_growth(q)["comparisons"] == 0          # not four consecutive quarters: nothing compared
    q4 = [{"period_end": d, "basis": "consolidated", "revenue": 10.0 + i, "pat": None if i == 7 else 1.0 + i}
          for i, d in enumerate([date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31),
                                 date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30), date(2026, 12, 31)])]
    got = v5.quarterly_growth(q4)
    assert got["revenue_comparisons"] == 4 and got["profit_comparisons"] == 3 and got["comparisons"] == 3   # a missing profit is unknown, not a fall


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


def test_a_long_term_sell_trigger_on_a_holding_becomes_a_review(monkeypatch):
    from app.config import settings
    from app.services import research_report as rr
    monkeypatch.setattr(settings, "verdict_engine", "v5")
    res = v5.assess(annual=good_company(), quarters=[], kind="operating", daily=_daily(), bench=None, as_of=AS_OF, shares=100.0, pledge_pct=0.0,
                    governance_events=[], governance_since=GOV_SINCE)
    res["horizons"]["long_term"]["sell_triggers"] = ["Sales have fallen two years in a row."]
    held = rr._engine_v5({"engine_v5": res}, held=True, stale=False)["engine"]["horizons"]["long_term"]
    assert held["decision"] == "review_exit" and held["why"][0].startswith("Sales have fallen")
    assert rr._engine_v5({"engine_v5": res}, held=False, stale=False)["engine"]["horizons"]["long_term"]["decision"] != "review_exit"


def test_a_watch_never_shows_a_buy_like_confidence():
    res = v5.positional(_daily(drift=0.003), rs_pct=95.0, quarters=[], long_term_decision="watch", results_in_sessions=None)
    if res["decision"] == "watch":
        assert res["confidence"] <= v5.WATCH_MAX_CONFIDENCE


# ───────────── audit fixes (owner, 17 Dec 2026) ─────────────
def test_a_missing_other_income_is_unknown_not_zero():
    raw = year(2025, 1000, 100)
    raw["extra_metrics"] = {k: v for k, v in raw["extra_metrics"].items() if k != "other_income"}
    assert v5.annual_rows([raw])[0]["ebit"] is None
    raw["extra_metrics"]["ebit"] = {"value": "150"}
    assert v5.annual_rows([raw])[0]["ebit"] == 150.0


def test_debt_is_needed_in_every_one_of_the_five_years():
    rows = good_company()
    rows[0]["debt"] = None
    res = v5.long_term(rows, kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)
    assert res["decision"] == "not_assessable" and "debt" in " ".join(res["why"])


def test_a_pledge_that_rose_to_a_significant_level_is_a_red_flag_a_small_rise_a_warning():
    big = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=12.0, pledge_history=[8.0, 12.0], governance_events=[])
    assert big["decision"] == "avoid" and any("pledge" in f for f in big["flags"])
    small = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=2.0, pledge_history=[1.0, 2.0], governance_events=[])
    assert small["decision"] != "avoid" and any("pledge" in w for w in small["warnings"])


def test_auditor_resignations_and_sebi_orders_are_read_from_announcements():
    items = [("Resignation of Statutory Auditors", "Change in Auditors", date(2026, 3, 1)),
             ("Order passed by SEBI under Section 11B", "Action(s) taken or orders passed", date(2026, 5, 1)),
             ("Order passed by GST authority; demand of Rs 2 lakh", "Action(s) taken or orders passed", date(2026, 6, 1)),
             ("Show cause notice from SEBI; reply filed", "Action(s) initiated or orders passed", date(2026, 7, 1)),
             ("Board meeting to consider results", "Board Meeting Intimation", date(2026, 8, 1))]
    ev = v5.governance_events_from(items)
    assert [e["kind"] for e in ev] == ["auditor_resignation", "regulatory_order", "regulatory_order", "regulatory_order"]
    assert [e.get("material") for e in ev[1:]] == [True, False, False]
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=ev[1:2], governance_since=date(2024, 1, 1))
    assert res["decision"] == "avoid" and any("SEBI" in f for f in res["flags"])
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=ev[2:3], governance_since=date(2024, 1, 1))
    assert res["decision"] != "avoid" and not any("could not be checked" in x for x in res["warnings"])
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=date(2026, 9, 1))
    assert res["decision"] == "watch" and any("stored only from" in x for x in res["warnings"])


def test_insurers_and_holding_companies_are_not_assessed_yet():
    res = v5.long_term(good_company(), kind="insurer_or_holding", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)
    assert res["decision"] == "not_assessable" and "Insurers" in res["why"][0]


def test_missing_evidence_never_lets_a_trading_horizon_say_buy():
    for seed in range(12):
        d = _daily(drift=0.002, seed=seed)
        assert v5.swing(d, bench=None, long_term_decision=None, results_in_sessions=None)["decision"] not in v5.BUY      # no index trend
        assert v5.positional(d, rs_pct=None, quarters=[], long_term_decision=None, results_in_sessions=None)["decision"] not in v5.BUY    # no strength rank


def test_unknown_odds_block_a_positional_buy(monkeypatch):
    monkeypatch.setattr(v5, "_odds", lambda *a, **k: (None, None))
    q = [{"period_end": date(2025 + (m // 4), 3 * (m % 4) + 1, 28), "revenue": 100.0 * 1.05 ** m, "pat": 10.0 * 1.05 ** m} for m in range(8)]
    for seed in range(12):
        res = v5.positional(_daily(drift=0.003, seed=seed), rs_pct=95.0, quarters=q, long_term_decision="watch", results_in_sessions=None)
        assert res["decision"] not in v5.BUY


def test_swing_waits_for_results_inside_its_hold_and_positional_on_a_stale_calendar(monkeypatch):
    monkeypatch.setattr(v5, "_odds", lambda *a, **k: (True, None))
    for seed in range(12):
        d = _daily(drift=0.002, seed=seed)
        bench = d["close"] * 0 + np.linspace(100, 120, len(d))
        assert v5.swing(d, bench=bench, long_term_decision=None, results_in_sessions=12)["decision"] not in v5.BUY
        assert v5.positional(d, rs_pct=95.0, quarters=[], long_term_decision=None, results_in_sessions=None, event_feed_stale=True)["decision"] not in v5.BUY


def test_v5_levels_say_how_the_entry_fills():
    lv = v5._levels(100.0, 95.0, 2.0, 3.0, 99.0, 100.0, 99.0, trigger="a close above the high")
    assert lv["entry_status"] == "BUY_STOP" and v5._levels(100.0, 95.0, 2.0, 3.0, 99.0, 100.0, 100.0)["entry_status"] == "ENTER_NOW"


def _snap(quarter_end, pledged, promoter=50.0, source="nse_shp"):
    from types import SimpleNamespace
    return SimpleNamespace(source=source, quarter_end=quarter_end, captured_on=quarter_end, promoter_pct=promoter, pledged_pct_of_promoter=pledged)


def test_only_the_latest_fresh_shareholding_filing_gives_the_pledge():
    q3, q2 = date(2026, 9, 30), date(2026, 6, 30)
    assert v5.pledge_state([_snap(q2, 4.0), _snap(q3, 6.0)], AS_OF)[:2] == (6.0, [4.0, 6.0])
    now, hist, why = v5.pledge_state([_snap(q2, 4.0), _snap(q3, None)], AS_OF)          # the newest filing leaves it blank: unknown, not the older 4%
    assert now is None and hist == [4.0] and "does not state" in why
    now, _, why = v5.pledge_state([_snap(date(2026, 3, 31), 0.0)], AS_OF)                # older than two quarters and the filing lag
    assert now is None and "too old" in why
    assert v5.pledge_state([_snap(q3, None, promoter=0.0)], AS_OF)[0] == 0.0               # no promoter group: nothing can be pledged
    assert v5.pledge_state([_snap(q3, None, source="dhan")], AS_OF)[0] is None             # a source that never reports the pledge is not read
    res = v5.long_term(good_company(), kind="operating", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=None, pledge_history=[4.0],
                       pledge_note=why, governance_events=[], governance_since=GOV_SINCE)
    assert res["decision"] == "watch" and why in res["warnings"]


def test_quarterly_growth_picks_the_latest_basis_first():
    q = [{"period_end": date(2025, m, 28 if m == 2 else 30), "basis": "consolidated", "revenue": 10.0, "pat": 1.0} for m in (6, 9)]
    q += [{"period_end": date(2025, 12, 31), "basis": "consolidated", "revenue": 10.0, "pat": 1.0},
          {"period_end": date(2026, 3, 31), "basis": "consolidated", "revenue": 10.0, "pat": 1.0},
          {"period_end": date(2026, 6, 30), "basis": "consolidated", "revenue": 12.0, "pat": 2.0},
          {"period_end": date(2026, 9, 30), "basis": "standalone", "revenue": 12.0, "pat": 2.0}]
    # the latest quarter is standalone and has no standalone year-ago quarter: nothing is compared, rather than four consolidated comparisons
    assert v5.quarterly_growth(q)["comparisons"] == 0
    q[-1]["basis"] = None
    assert v5.quarterly_growth(q)["comparisons"] == 0


def test_reits_and_invits_are_not_assessed_yet():
    assert v5.entity_kind("Real Estate Investment Trusts", False) == "trust"
    assert v5.entity_kind("Power", False, "IndiGrid Infrastructure InvIT") == "trust"
    assert v5.entity_kind("Realty", False, "Embassy Office Parks REIT") == "trust"
    assert v5.entity_kind("Realty", False, "Reitzel Developers") == "operating"
    res = v5.long_term(good_company(), kind="trust", price=50.0, shares=100.0, as_of=AS_OF, pledge_pct=0.0, governance_events=[], governance_since=GOV_SINCE)
    assert res["decision"] == "not_assessable" and "REIT" in res["why"][0]


def test_governance_counts_only_the_unbroken_run_of_fetched_feed_windows():
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.db import Base
    from app.models import Instrument, NewsItem
    from app.services.nse_coverage import ANNOUNCEMENTS, covered_since, open_gaps, record_window
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    try:
        with Session(eng) as db:
            inst = Instrument(symbol="AAA", display_name="AAA", asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata", created_at=now)
            db.add(inst)
            db.commit()
            assert v5._governance(db, inst, AS_OF)[:2] == (None, None)                   # nothing fetched: unknown
            start = date(2024, 1, 1)
            day = start
            while day <= AS_OF:
                end = min(day + timedelta(days=6), AS_OF)
                record_window(db, ANNOUNCEMENTS, day, end, ok=not (date(2025, 5, 1) <= day <= date(2025, 5, 7)))
                day = end + timedelta(days=1)
            assert covered_since(db, ANNOUNCEMENTS, AS_OF) > date(2025, 5, 1)             # the failed week breaks the run
            assert len(open_gaps(db, ANNOUNCEMENTS, start, AS_OF)) == 1
            assert "ISIN" in v5._governance(db, inst, AS_OF)[2]                          # ISIN not known: filings can't be confirmed as matched
            inst.isin = "INE000A01011"
            db.commit()
            assert v5._governance(db, inst, AS_OF)[:2] == (None, None)                   # covered, but nothing linked to this stock: unknown
            db.add(NewsItem(external_id="nse:x", source="nse", instrument_id=inst.id, published_at=now - timedelta(days=30), retrieved_at=now,
                            category="Change in Auditors", headline="Resignation of Statutory Auditors", raw_payload={}))
            db.commit()
            ev, since, note = v5._governance(db, inst, AS_OF)
            assert since > date(2025, 5, 1) and [e["kind"] for e in ev] == ["auditor_resignation"] and note is None
            db.add(NewsItem(external_id="nse:y", source="nse", isin="INE000A01029", published_at=now - timedelta(days=3), retrieved_at=now,
                            category="Updates", headline="Unmatched filing", raw_payload={}))
            db.commit()
            assert "could not be matched" in v5._governance(db, inst, AS_OF)[2]          # an unmatched filing with its issuer key: unknown
            record_window(db, ANNOUNCEMENTS, date(2025, 4, 28), date(2025, 5, 14), ok=True)  # a later fetch of the failed dates closes the gap
            assert covered_since(db, ANNOUNCEMENTS, AS_OF) == start and open_gaps(db, ANNOUNCEMENTS, start, AS_OF) == []
    finally:
        Base.metadata.drop_all(eng)
        eng.dispose()


