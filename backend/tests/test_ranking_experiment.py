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
                     "basis": "standalone" if basis_switch and k == 11 else "consolidated", "revenue": 100.0 + 5 * k, "net_income": 10.0 + k + (k % 2),
                     "eps": 1.0 + 0.1 * k + 0.05 * (k % 2)})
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
    assert strong["ic"] > 0.1 and min(strong["years"]) >= 2022 and rx.passes(strong)
    noise = rx.walk_forward(_panel(0.0), "swing", ["x_pct", "noise_pct"], kind)
    assert not rx.passes(noise)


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


def test_the_bar_needs_the_money_to_beat_the_baseline_too():
    years = {y: {"ic": 0.05, "top_excess": 0.004} for y in (2023, 2024, 2025)}
    model = {"ic": 0.05, "t": 3.0, "top_excess": 0.004, "spread": 0.006, "years": years}
    assert rx.passes(model, {"ic": 0.03, "top_excess": 0.003, "spread": 0.005})
    assert not rx.passes(model, {"ic": 0.03, "top_excess": 0.005, "spread": 0.005})     # better ranking, but the baseline's top fifth earned more
    assert not rx.passes(model, {"ic": 0.03, "top_excess": 0.003, "spread": 0.007})


def test_scorecard_reports_turnover_and_the_worst_fall():
    pytest.importorskip("sklearn")
    s = rx.walk_forward(_panel(3.0), "swing", ["x_pct", "noise_pct"], "ridge")
    assert 0.0 <= s["turnover"] <= 1.0 and s["drawdown"] is not None and s["excess_drawdown"] is not None
    assert all(v["top_return"] is not None and v["excess_total"] is not None for v in s["years"].values())
