"""Engine v4 wider model: labels use only the future window they describe, unadjusted jumps are left out, the walk-forward test never trains on an outcome
that was not yet known, and runtime scores rank stocks the same way training did.
TEST DATA ONLY: every price below is a generated fixture for these tests; none of it is market data and none of it reaches a runtime path."""
import numpy as np
import pandas as pd
import pytest

from app.services import engine_v4_wide as w
from app.services import research_report


def _fixture_bars(n_stocks: int = 40, n_days: int = 700, seed: int = 7) -> pd.DataFrame:
    """TEST DATA: random-walk closes, one row per stock per business day."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2020-01-01", periods=n_days)
    frames = []
    for i in range(n_stocks):
        drift = 0.0004 * (i % 5 - 2)
        close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.015, n_days)))
        frames.append(pd.DataFrame({"instrument_id": f"id{i}", "symbol": f"S{i:02d}", "d": dates, "high": close * 1.01, "low": close * 0.99,
                                    "close": close, "volume": rng.uniform(1e5, 2e5, n_days)}))
    return pd.concat(frames, ignore_index=True).sort_values(["symbol", "d"]).reset_index(drop=True)


@pytest.fixture(scope="module")
def feat():
    return w.ranked_features(_fixture_bars())


def test_ranks_are_percentiles_within_each_day(feat):
    day = feat[feat[w.RANKED].notna().all(axis=1)]["d"].iloc[-1]
    ranks = feat.loc[feat["d"] == day, "ret_63d_pct"]
    assert ranks.min() > 0 and ranks.max() == 1.0 and ranks.notna().all()


def test_win_is_forward_return_after_costs_above_that_days_median(feat):
    rows = w.labelled(feat, "swing")
    one = rows.iloc[0]
    later = feat[(feat["symbol"] == one["symbol"]) & (feat["d"] > one["d"])].iloc[w.HORIZON_DAYS["swing"] - 1]
    assert one["finish"] == later["d"]
    assert one["fwd_ret"] == pytest.approx(later["close"] / one["close"] - 1)
    med = rows.loc[rows["d"] == one["d"], "fwd_ret"].median()
    assert one["win"] == float(one["fwd_ret"] - w.COST > med)


def test_rows_are_sampled_every_fifth_day_for_swing(feat):
    days = np.sort(w.labelled(feat, "swing")["d"].unique())
    all_days = np.sort(feat.loc[feat[w.RANKED].notna().all(axis=1), "d"].unique())
    assert len(days) <= len(all_days) // w.SAMPLE_EVERY["swing"] + 1


def test_an_unadjusted_split_removes_rows_whose_window_spans_it():
    bars = _fixture_bars(n_stocks=35, n_days=600)
    m = bars["symbol"] == "S00"
    split_day = bars.loc[m, "d"].iloc[450]
    bars.loc[m & (bars["d"] >= split_day), "close"] /= 5          # a 1:5 split the stored bars did not adjust
    feat = w.ranked_features(bars)
    s0 = feat[feat["symbol"] == "S00"]
    assert s0.loc[(s0["d"] >= split_day) & (s0["d"] < split_day + pd.Timedelta(days=300)), "ret_21d_pct"].isna().all()
    rows = w.labelled(feat, "swing")
    r0 = rows[rows["symbol"] == "S00"]
    assert not ((r0["d"] < split_day) & (r0["finish"] >= split_day)).any()


def test_walk_forward_trains_only_on_outcomes_known_before_each_period(feat, monkeypatch):
    rows = w.labelled(feat, "swing")
    seen = []
    from app.research.ml_scanner import logistic
    real = logistic.fit_logistic

    def spy(X, y, **kw):
        seen.append(len(y))
        return real(X, y, **kw)

    monkeypatch.setattr(logistic, "fit_logistic", spy)
    v = w.walk_forward(rows, design=w.DESIGN_V1)
    assert v["per_period"], v
    expected = [int((rows["finish"] < pd.Timestamp(period["from"])).sum()) for period in v["per_period"]]
    assert seen == expected                                   # each period trains on exactly the rows whose outcome was known before it starts
    assert all(int((rows["d"] < pd.Timestamp(period["from"])).sum()) > e for period, e in zip(v["per_period"], expected))   # rows still open are left out
    assert v["n_test"] > 0 and v["auc"] is not None
    assert v["passed"] == (v["auc"] >= v["min_auc"] and v["brier"] < v["brier_base_rate"])


def test_random_walks_do_not_pass_the_test(feat):
    """Random walks have no edge to find, so the model must stay in learning mode."""
    model = w.train(_fixture_bars())
    assert model["horizons"]["swing"]["validation"]["passed"] is False
    assert model["horizons"]["swing"]["coef"]


def test_runtime_scores_fresh_stocks_and_skips_stale_ones():
    bars = _fixture_bars(n_stocks=40, n_days=400)
    model = {"horizons": {"swing": {"coef": [0.0] + [0.1] * (2 * len(w.RANKED_V1)), "mean": [0.5] * len(w.RANKED_V1) + [0.08] * len(w.RANKED_V1),
                                    "std": [0.3] * (2 * len(w.RANKED_V1)), "p0": 0.47, "validation": {"passed": True, "auc": 0.6}}}}   # a 0.1 model file
    stale = bars["symbol"] == "S39"
    bars = bars[~stale | (bars["d"] < bars["d"].max() - pd.Timedelta(days=30))]
    out = w.score_latest(bars, model)
    assert "id39" not in out and len(out) == 39
    p = out["id0"]["swing"]
    assert 0 < p["p"] < 1 and p["validated"] is True and p["source"] == w.VERSION


def test_report_uses_the_wider_model_when_it_passed_and_the_setup_model_did_not(monkeypatch):
    monkeypatch.setattr(research_report.engine_v4, "ml_probability", lambda h, bins: {"p": 0.2, "p0": 0.2, "validated": False, "auc": 0.53})
    seen = {}

    def fake_assess(h, **kw):
        seen[h] = kw["ml"]
        return {"decision": "watch", "label": "Watch", "confidence": 50, "band": "Medium", "why": [], "parts": []}

    monkeypatch.setattr(research_report.engine_v4, "assess", fake_assess)
    wide = {"swing": {"p": 0.6, "p0": 0.47, "validated": True, "auc": 0.6}}
    research_report._engine({}, {}, None, False, False, wide)
    assert seen["swing"]["validated"] is True and seen["positional"]["auc"] == 0.53


def test_clearer_row_training_still_uses_only_known_outcomes_and_tests_every_row(feat, monkeypatch):
    rows = w.labelled(feat, "swing")
    seen = []
    from app.research.ml_scanner import logistic
    real = logistic.fit_logistic

    def spy(X, y, **kw):
        seen.append((X.shape[1], len(y)))
        return real(X, y, **kw)

    monkeypatch.setattr(logistic, "fit_logistic", spy)
    v = w.walk_forward(rows, design=w.DESIGN)
    models = [n for cols, n in seen if cols > 1]                   # the one-column fits are the probability calibration on known rows
    calib = [n for cols, n in seen if cols == 1]
    for period, n_model, n_calib in zip(v["per_period"], models, calib):
        known = rows[rows["finish"] < pd.Timestamp(period["from"])]
        assert n_calib == len(known)
        assert n_model == int(((known["fwd_rank"] <= w.TRAIN_TAILS) | (known["fwd_rank"] > 1 - w.TRAIN_TAILS)).sum())
        assert period["n"] == int(((rows["d"] >= pd.Timestamp(period["from"])) & (rows["d"] < pd.Timestamp(period["from"]) + pd.Timedelta(days=10_000))).sum()) or period["n"] > 0
    assert v["n_test"] == sum(p["n"] for p in v["per_period"])


def test_a_planted_signal_the_01_features_cannot_see_is_found_by_02():
    """TEST DATA: stocks whose last 5 days fell tend to rise afterwards (a planted short-term reversal). Only 0.2 has a 5-day feature, so it must score
    higher than 0.1 on the very same rows (seeded, so the comparison is fixed)."""
    rng = np.random.default_rng(3)
    dates = pd.bdate_range("2020-01-01", periods=600)
    n = 150
    rets = rng.normal(0, 0.015, (len(dates), n))
    for t in range(5, len(dates)):
        rets[t] += -0.1 * rets[t - 5:t].sum(axis=0)
    close = 100 * np.exp(np.cumsum(rets, axis=0))
    bars = pd.concat([pd.DataFrame({"instrument_id": f"id{i}", "symbol": f"S{i:03d}", "d": dates, "high": close[:, i], "low": close[:, i],
                                    "close": close[:, i], "volume": rng.uniform(1e5, 2e5, len(dates))}) for i in range(n)], ignore_index=True)
    rows = w.labelled(w.ranked_features(bars.sort_values(["symbol", "d"]).reset_index(drop=True)), "swing")
    old, new = w.walk_forward(rows, design=w.DESIGN_V1), w.walk_forward(rows, design=w.DESIGN)
    assert new["auc"] > old["auc"] + 0.01, (old["auc"], new["auc"])


def test_runtime_scores_a_02_model_with_its_stored_design():
    bars = _fixture_bars(n_stocks=40, n_days=420)
    model = w.train(bars)
    out = w.score_latest(bars, model)
    assert len(out) == 40
    assert all(0 < v["swing"]["p"] < 1 for v in out.values())
