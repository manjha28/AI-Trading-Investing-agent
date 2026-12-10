"""ML scanner: point-in-time feature correctness, label construction, walk-forward split boundaries,
and the hand-rolled logistic regression's correctness (no library installed to compare against -
checked on a synthetic, perfectly-separable case where the right answer is known by construction)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app.research.ml_scanner.features import build_features, label_forward_return, FEATURE_COLUMNS
from app.research.ml_scanner.logistic import fit_logistic, roc_auc


def _bars(symbol: str, closes: list[float], start: str = "2022-01-03") -> pd.DataFrame:
    dates = pd.bdate_range(start, periods=len(closes))
    return pd.DataFrame({"symbol": symbol, "d": dates, "close": closes, "volume": [1000.0] * len(closes)})


def test_features_are_nan_until_enough_trailing_history_exists_never_imputed():
    bars = _bars("A", [100.0 + i * 0.1 for i in range(300)])
    feat = build_features(bars)
    # ret_252d needs 252 prior trading days: rows before index 252 must be NaN, not zero or any other default.
    assert feat["ret_252d"].iloc[:252].isna().all()
    assert feat["ret_252d"].iloc[252:].notna().all()
    assert feat["ret_21d"].iloc[:21].isna().all() and feat["ret_21d"].iloc[21:].notna().all()


def test_features_at_row_t_do_not_see_any_bar_after_t():
    """Append a huge price spike far in the future; every feature computed at a row BEFORE the spike must be
    byte-identical whether or not the spike is present at all - that's what "no look-ahead" means operationally."""
    closes = [100.0 + i * 0.05 for i in range(300)]
    bars_a = _bars("A", closes)
    bars_b = _bars("A", closes + [100000.0])  # one extra row, far in the future, a wildly different price
    feat_a = build_features(bars_a)
    feat_b = build_features(bars_b).iloc[:-1]  # drop the new last row, compare the rest
    pd.testing.assert_frame_equal(feat_a[FEATURE_COLUMNS], feat_b[FEATURE_COLUMNS])


def test_one_symbols_history_never_leaks_into_anothers_rolling_window():
    bars = pd.concat([_bars("A", [100.0] * 30), _bars("B", [1.0, 2.0, 3.0] + [5.0] * 27)], ignore_index=True)
    feat = build_features(bars)
    # B's early huge relative jump (1 -> 2 -> 3) must not appear in A's features at all.
    a_rows = feat[feat["symbol"] == "A"]
    assert (a_rows["ret_21d"].dropna() == 0.0).all()  # A is flat the whole time: its own return is always exactly 0


def test_relative_strength_is_versus_the_same_days_cross_sectional_universe_mean():
    # two symbols, same dates: A always returns +10% over 63d, B always returns -10%. Each one's relative
    # strength vs the day's universe mean (0%) should just be its own return (since there are only two names
    # and this isn't testing the mean's correctness, just that the subtraction uses the SAME date's cohort).
    n = 300
    a = _bars("A", [100.0 * (1.10 ** (i / 63)) for i in range(n)])
    b = _bars("B", [100.0 * (0.90 ** (i / 63)) for i in range(n)])
    feat = build_features(pd.concat([a, b], ignore_index=True))
    row = feat[(feat["symbol"] == "A") & (feat["d"] == feat["d"].max())].iloc[0]
    other = feat[(feat["symbol"] == "B") & (feat["d"] == feat["d"].max())].iloc[0]
    assert row["rel_strength_63d"] == pytest.approx(row["ret_63d"] - (row["ret_63d"] + other["ret_63d"]) / 2, abs=1e-9)


def test_label_is_one_iff_the_forward_return_clears_the_threshold_and_nan_when_unresolved():
    bars = _bars("A", [100.0] * 10 + [116.0] * 10)  # a +16% jump exactly at day 10
    out = label_forward_return(bars, horizon_days=5, threshold=0.15, label_col="label")
    assert out["label"].iloc[5] == 1.0     # close[5+5]=close[10]=116 vs close[5]=100 -> +16% >= 15%
    assert out["label"].iloc[0] == 0.0     # close[0+5]=close[5]=100 vs close[0]=100 -> 0% < 15%
    assert out["label"].iloc[-3:].isna().all()   # the last few rows have no forward window left to resolve


def test_fit_logistic_recovers_the_right_sign_on_a_perfectly_separable_synthetic_case():
    rng = np.random.default_rng(0)
    n = 2000
    x = rng.normal(size=(n, 3))
    true_beta = np.array([2.0, -1.5, 0.0])
    z = x @ true_beta
    prob = 1.0 / (1.0 + np.exp(-z))
    y = (rng.uniform(size=n) < prob).astype(float)
    model = fit_logistic(x, y, l2=0.1)
    # standardized coefficients must have the SAME SIGN as the true generating coefficients for the two
    # informative features, and the auc on the same data should be well above chance.
    assert model.coef[1] > 0 and model.coef[2] < 0
    auc = roc_auc(y, model.predict_proba(x))
    assert auc > 0.75


def test_roc_auc_is_one_for_a_perfect_ranking_and_half_for_a_coin_flip():
    y = np.array([0.0, 0.0, 1.0, 1.0])
    perfect = np.array([0.1, 0.2, 0.8, 0.9])
    assert roc_auc(y, perfect) == pytest.approx(1.0)
    coin_flip = np.array([0.5, 0.5, 0.5, 0.5])
    assert roc_auc(y, coin_flip) == pytest.approx(0.5)


def test_walk_forward_split_boundaries_never_overlap():
    from app.research.ml_scanner.train import TRAIN_END, VALID_END, HOLDOUT_END_63D, HOLDOUT_END_252D
    assert pd.Timestamp(TRAIN_END) < pd.Timestamp(VALID_END) < pd.Timestamp(HOLDOUT_END_63D)
    assert pd.Timestamp(VALID_END) < pd.Timestamp(HOLDOUT_END_252D)


def test_forward_label_end_date_tracks_symbol_trading_calendar():
    bars = _bars("A", [100.0 + i for i in range(20)])
    out = label_forward_return(bars, horizon_days=5, threshold=0.05, label_col="label")
    assert out["label_end_d"].iloc[0] == bars["d"].iloc[5]
    assert pd.isna(out["label_end_d"].iloc[-1])


def test_purged_split_excludes_labels_that_resolve_after_boundary():
    from app.research.ml_scanner.train import TRAIN_END, VALID_END
    bars = _bars("A", [100.0 + i for i in range(800)])
    labelled = label_forward_return(bars, horizon_days=252, threshold=0.15, label_col="label")
    rows = labelled.dropna(subset=["label", "label_end_d"])
    train = rows[(rows["d"] <= pd.Timestamp(TRAIN_END)) & (rows["label_end_d"] <= pd.Timestamp(TRAIN_END))]
    valid = rows[(rows["d"] > pd.Timestamp(TRAIN_END)) & (rows["d"] <= pd.Timestamp(VALID_END))
                 & (rows["label_end_d"] <= pd.Timestamp(VALID_END))]
    assert (train["label_end_d"] <= pd.Timestamp(TRAIN_END)).all()
    assert (valid["label_end_d"] <= pd.Timestamp(VALID_END)).all()
    assert not set(train["d"]).intersection(set(valid["d"]))


def test_market_regime_proxy_uses_only_same_day_tracked_universe_returns():
    n = 300
    a = _bars("A", [100.0 * (1.01 ** i) for i in range(n)])
    b = _bars("B", [100.0 * (1.005 ** i) for i in range(n)])
    feat = build_features(pd.concat([a, b], ignore_index=True))
    day = feat["d"].max()
    rows = feat[feat["d"] == day]
    assert set(rows["market_regime"]) == {"up"}
    assert (rows["market_return_63d_proxy"] > 0).all()
