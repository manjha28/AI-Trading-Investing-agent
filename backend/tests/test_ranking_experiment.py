"""Ranking experiment: point-in-time inputs, like-for-like results, no look-ahead in announcement scores, and a walk-forward that finds a planted signal
and rejects noise. Synthetic frames live only in these tests."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from app.services import ranking_experiment as rx


def _fund(basis_switch=False):
    rows = []
    for k in range(12):
        pe = pd.Timestamp(2022, 3, 31) + pd.offsets.QuarterEnd(k)
        rows.append({"instrument_id": "A", "period_end": pe.date(), "filed_on": (pe + pd.Timedelta(days=40)).date(),
                     "basis": "standalone" if basis_switch and k == 11 else "consolidated", "revenue": 100.0 + 5 * k, "net_income": 10.0 + k + (k % 3),
                     "eps": 1.0 + 0.1 * k + 0.05 * (k % 3)})
    return pd.DataFrame(rows)


def test_results_are_known_only_from_the_session_after_filing():
    res = rx.result_rows(_fund())
    assert (res["known_from"] > pd.to_datetime(_fund()["filed_on"]).reset_index(drop=True)).all()
    assert res["sue"].notna().sum() >= 1 and res["rev_yoy"].notna().sum() == 8
    last = res.iloc[-1]
    rows = pd.DataFrame({"instrument_id": ["A", "A"], "d": [last["known_from"] - pd.Timedelta(days=1), last["known_from"]], "close": [50.0, 50.0]})
    got = rx.attach_results(rows, res)
    assert got.loc[1, "days_since_result"] == 0 and got.loc[0, "days_since_result"] > 0     # the day before it was known, the older result is used


def test_a_quarter_on_another_statement_basis_is_not_compared():
    res = rx.result_rows(_fund(basis_switch=True))
    assert pd.isna(res.iloc[-1]["rev_yoy"]) and pd.isna(res.iloc[-1]["sue"]) and pd.isna(res.iloc[-1]["eps_ttm"])


def test_stale_results_are_unknown():
    res = rx.result_rows(_fund())
    rows = pd.DataFrame({"instrument_id": ["A"], "d": [res["known_from"].max() + pd.Timedelta(days=rx.RESULT_STALE_DAYS + 5)], "close": [50.0]})
    assert rx.attach_results(rows, res)[["sue", "rev_yoy", "ep"]].isna().all(axis=None)


def _bars(n_stocks=40, n_days=300, seed=0):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2023-01-02", periods=n_days)
    out = []
    for s in range(n_stocks):
        close = 100 * np.cumprod(1 + rng.normal(0, 0.01, n_days))
        out.append(pd.DataFrame({"instrument_id": f"S{s}", "d": days, "close": close}))
    return pd.concat(out, ignore_index=True)


def test_announcement_scores_use_only_earlier_announcements():
    bars = _bars()
    days = bars["d"].drop_duplicates().sort_values().to_numpy()
    ev = pd.DataFrame([{"instrument_id": f"S{i % 40}", "published": days[5 + i], "category": "order win"} for i in range(200)])
    reacts = rx.event_reactions(ev, bars)
    assert (reacts["known"] > reacts["t0"]).all() and (reacts["t0"] > pd.to_datetime(ev["published"]).min()).all()
    scored = rx.category_scores(reacts)
    first = scored.sort_values("t0").iloc[: rx.EVENT_MIN_COUNT]
    assert first["score"].isna().all()                  # too few earlier announcements of the type
    for _, r in scored.dropna(subset=["score"]).sample(10, random_state=1).iterrows():
        earlier = reacts[(reacts["category"] == r["category"]) & (reacts["known"] < r["t0"])]
        assert r["score"] == pytest.approx(earlier["reaction"].mean())
    rows = pd.DataFrame({"instrument_id": ["S1"], "d": [days[150]]})
    got = rx.attach_events(rows, scored, bars, lookback=10)
    assert got.loc[0, "event_count"] >= 0


def _panel(signal: float, years=5, n_stocks=60, seed=3):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2020-01-06", periods=52 * years, freq="W-MON")
    rows = []
    for d in days:
        x = rng.uniform(size=n_stocks)
        fwd = signal * (x - 0.5) * 0.1 + rng.normal(0, 0.05, n_stocks)
        for s in range(n_stocks):
            rows.append({"symbol": f"S{s}", "d": d, "finish": d + pd.Timedelta(days=21), "fwd_ret": fwd[s], "x_pct": x[s], "noise_pct": rng.uniform(),
                         "mom_12_1_pct": rng.uniform(), "vol_63d_pct": rng.uniform()})
    df = pd.DataFrame(rows)
    df["fwd_rank"] = df.groupby("d")["fwd_ret"].rank(pct=True)
    return df


@pytest.mark.parametrize("kind", ["ridge", "trees"])
def test_walk_forward_finds_a_planted_signal_and_rejects_noise(kind):
    pytest.importorskip("sklearn")
    strong = rx.walk_forward(_panel(3.0), "swing", ["x_pct", "noise_pct"], kind)
    assert strong["ic"] > 0.1 and min(strong["years"]) >= 2022 and rx.meets_bar(strong)
    assert not rx.passes(strong, None)                   # no baseline to beat: fails closed
    noise = rx.walk_forward(_panel(0.0), "swing", ["x_pct", "noise_pct"], kind)
    assert not rx.meets_bar(noise)


def test_training_never_sees_an_outcome_from_the_test_year():
    df = _panel(1.0, years=4)
    seen = []
    orig = rx.fit_predict

    def spy(train, test, cols, kind, seeds=(0,)):
        seen.append((train["finish"].max(), test["d"].min()))
        return orig(train, test, cols, kind, seeds)
    rx.fit_predict = spy
    try:
        rx.walk_forward(df, "swing", ["x_pct"], "ridge")
    finally:
        rx.fit_predict = orig
    assert seen and all(last_known < first_test - pd.Timedelta(days=rx.EMBARGO_DAYS["swing"]) for last_known, first_test in seen)


def test_reducing_the_risk_lean_keeps_the_signal():
    df = _panel(3.0, years=1)
    pred = df["x_pct"].to_numpy() + 0.5 * df["mom_12_1_pct"].to_numpy()
    out = rx.neutralise(pred, df)
    lean = lambda p: np.corrcoef(p, df["mom_12_1_pct"])[0, 1]  # noqa: E731
    assert abs(lean(out)) < abs(lean(pred)) and np.corrcoef(out, df["x_pct"])[0, 1] > 0.8


def test_survivorship_counts_stocks_that_stopped_early():
    bars = pd.DataFrame({"symbol": ["A", "A", "B"], "d": pd.to_datetime([date(2026, 1, 1), date(2026, 6, 1), date(2026, 1, 1)])})
    assert rx.survivorship(bars) == {"stocks": 2, "stopped_early": 1}


def test_a_quarters_surprise_history_never_mixes_bases_or_measures():
    f = _fund()
    f.loc[f.index[:6], "basis"] = "standalone"            # the first six quarters on another basis: none of them counts toward the consolidated history
    got = rx.result_rows(f)
    # consolidated quarters 6..11: year-ago comparisons start at quarter 10, so four prior changes are never reached inside the consolidated run
    assert got["sue"].isna().all()
    assert got["eps_ttm"].iloc[6:9].isna().all() and got["eps_ttm"].iloc[9:].notna().all()


def test_trades_enter_at_the_next_sessions_close():
    days = pd.bdate_range("2024-01-01", periods=40)
    feat = pd.DataFrame({"symbol": "A", "d": days, "close": np.arange(100.0, 140.0), "_jump": 0})
    for c in rx.w.RANKED:
        feat[c] = 0.5
    rows = rx.labelled_next(feat, "swing")
    n = rx.w.HORIZON_DAYS["swing"]
    first = rows.iloc[0]
    assert first["entry_close"] == 101.0 and first["fwd_close"] == 101.0 + n and first["finish"] == days[n + 1]
    assert first["fwd_ret"] == pytest.approx((101.0 + n) / 101.0 - 1.0)


def _card(**kw):
    years = {y: {"ic": 0.05, "top_excess": 0.004, "excess_total": 0.05} for y in (2023, 2024, 2025)}
    return {"ic": 0.05, "t": 3.2, "top_excess": 0.004, "spread": 0.006, "turnover": 0.5, "excess_drawdown": 0.10, "excess_total": 0.16, "years": years} | kw


def test_the_bar_needs_the_money_to_beat_the_baseline_too():
    model = _card()
    base = {"ic": 0.03, "top_excess": 0.003, "spread": 0.005, "turnover": 0.45, "excess_drawdown": 0.08}
    assert rx.passes(model, base)
    assert not rx.passes(model, base | {"top_excess": 0.005})       # better ranking, but the baseline's top fifth earned more
    assert not rx.passes(model, base | {"spread": 0.007})
    # a zero baseline is a number to beat, not a missing one
    assert rx.passes(model, base | {"top_excess": 0.0}) and not rx.passes(model | {"top_excess": -0.001}, base | {"top_excess": 0.0})


def test_the_bar_fails_closed_and_limits_the_fall_and_the_trading():
    base = {"ic": 0.03, "top_excess": 0.003, "spread": 0.005, "turnover": 0.45, "excess_drawdown": 0.08}
    assert not rx.passes(_card(), None) and not rx.passes(_card(), base | {"ic": None}) and not rx.passes(_card(), base | {"turnover": None})
    assert not rx.passes(_card(turnover=None), base) and not rx.passes(_card(excess_drawdown=None), base)
    assert not rx.passes(_card(t=2.5), base)                           # t below 3: several models are tried on the same data
    assert not rx.passes(_card(excess_drawdown=0.35), base | {"excess_drawdown": 0.34})     # deeper than the absolute limit
    assert not rx.passes(_card(excess_drawdown=0.20), base)            # 12 points deeper than the baseline's fall
    assert not rx.passes(_card(turnover=0.70), base)                   # far more trading than the baseline
    two = _card(years={y: {"ic": 0.05, "top_excess": 0.004, "excess_total": 0.05} for y in (2024, 2025)})
    assert not rx.passes(two, base)                                    # too few test years
    bad_year = _card(years={**_card()["years"], 2025: {"ic": 0.05, "top_excess": 0.004, "excess_total": -0.01}})
    assert not rx.passes(bad_year, base)                               # behind the median stock once compounded in one year
    missing = _card(years={**_card()["years"], 2025: {"ic": 0.05, "top_excess": None, "excess_total": 0.05}})
    assert not rx.passes(missing, base)


def test_excess_and_the_worst_fall_are_compounded_against_the_median_stock():
    top, med = [0.10, -0.10, 0.10, -0.10], [0.05, 0.05, -0.05, 0.05]
    days = pd.DataFrame({"d": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"]), "ic": [0.1, 0.2, 0.1, 0.2], "top_ret": top,
                         "med_ret": med, "top_excess": 0.0, "spread": 0.0, "top_set": [frozenset({"A"})] * 4})
    s = rx.summarise(days.assign(d=days["d"]), "swing") if round(rx.w.HORIZON_DAYS["swing"] / rx.w.SAMPLE_EVERY["swing"]) == 3 else None
    rel = np.cumprod(1 + np.array(top)) / np.cumprod(1 + np.array(med))
    curve = rx._curve(pd.Series(top)) / rx._curve(pd.Series(med))
    assert curve.iloc[-1] - 1.0 == pytest.approx(rel[-1] - 1.0)
    assert rx._drawdown(curve) == pytest.approx(float(np.max(1.0 - rel / np.maximum.accumulate(rel))))
    assert rel[-1] - 1.0 != pytest.approx(sum(np.array(top) - np.array(med)))           # compounded, not a simple sum
    if s is not None:                                                                   # every third test day is one holding: days 1 and 4
        r2 = (1.10 * 0.90) / (1.05 * 1.05)
        assert s["excess_total"] == pytest.approx(r2 - 1.0, abs=1e-4) and s["years"][2024]["excess_total"] == pytest.approx(r2 - 1.0, abs=1e-4)


def test_a_surprise_uses_only_quarters_filed_by_its_own_filing_date():
    f = _fund()
    late = (pd.Timestamp(f.loc[f.index[11], "filed_on"]) + pd.Timedelta(days=30)).date()
    f.loc[f.index[7], "filed_on"] = late                 # quarter 7 (the year-ago of quarter 11) restated after quarter 11 was filed
    got = rx.result_rows(f)
    assert pd.isna(got["rev_yoy"].iloc[11]) and pd.isna(got["eps_ttm"].iloc[8:11]).all()
    assert got["rev_yoy"].iloc[10] == pytest.approx((100.0 + 50) / (100.0 + 30) - 1.0)


def test_a_surprise_is_unknown_when_past_changes_do_not_vary():
    f = _fund()
    f["net_income"], f["eps"] = 10.0 + np.arange(12), np.nan             # the same change every year: no spread to judge a surprise by
    assert rx.result_rows(f)["sue"].isna().all()


def test_scorecard_reports_turnover_and_the_worst_fall():
    pytest.importorskip("sklearn")
    s = rx.walk_forward(_panel(3.0), "swing", ["x_pct", "noise_pct"], "ridge")
    assert 0.0 <= s["turnover"] <= 1.0 and s["drawdown"] is not None and s["excess_drawdown"] is not None
    assert all(v["top_return"] is not None and v["excess_total"] is not None for v in s["years"].values())
