"""Walk-forward training + evaluation for the technical-only forward-return and multibagger
classifiers. Splits, thresholds and the acceptance criterion are frozen in
docs/ml-stock-scanner-methodology.md BEFORE this was run - the holdout is touched once.

Run from backend/: python -m app.research.ml_scanner.train --bars <path to a CSV with
columns symbol,instrument_id,d,open,high,low,close,volume>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # backend/

from app.research.ml_scanner.features import FEATURE_COLUMNS, build_features, label_forward_return  # noqa: E402
from app.research.ml_scanner.logistic import fit_logistic, roc_auc  # noqa: E402

# Corrected after checking the REAL per-symbol history depth (median first bar 2021-02-22, not the ~2014
# the aggregate min() suggested - that was a handful of outlier symbols). Pushed forward to where the
# median-coverage cohort actually has 252 trading days of trailing history to compute features from.
TRAIN_END = "2023-12-31"
VALID_END = "2024-09-30"
HOLDOUT_END_63D = "2026-09-30"     # leaves room for the 63-trading-day forward label to resolve (max date 2026-12-10)
HOLDOUT_END_252D = "2025-12-31"    # leaves room for the 252-trading-day forward label to resolve
AUC_ACCEPT = 0.55
TARGETS = [
    {"name": "buy_63d_15pct", "horizon": 63, "threshold": 0.15, "holdout_end": HOLDOUT_END_63D},
    {"name": "multibagger_252d_100pct", "horizon": 252, "threshold": 1.00, "holdout_end": HOLDOUT_END_252D},
]


def load_bars(path: str) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["d"])
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["close"]).sort_values(["symbol", "d"]).reset_index(drop=True)


def split_mask(d: pd.Series, start: str | None, end: str) -> pd.Series:
    m = d <= pd.Timestamp(end)
    if start:
        m &= d > pd.Timestamp(start)
    return m


def run_target(feat: pd.DataFrame, target: dict) -> dict:
    labelled = label_forward_return(feat, target["horizon"], target["threshold"], "label")
    rows = labelled.dropna(subset=[*FEATURE_COLUMNS, "label"]).copy()

    # A sample belongs to a split only when its complete forward-label window
    # resolves inside that split. This purges cross-boundary labels rather than
    # merely separating signal dates (which leaks future returns across splits).
    train = rows[(rows["d"] <= pd.Timestamp(TRAIN_END)) & (rows["label_end_d"] <= pd.Timestamp(TRAIN_END))]
    valid = rows[(rows["d"] > pd.Timestamp(TRAIN_END)) & (rows["d"] <= pd.Timestamp(VALID_END))
                 & (rows["label_end_d"] <= pd.Timestamp(VALID_END))]
    holdout = rows[(rows["d"] > pd.Timestamp(VALID_END)) & (rows["d"] <= pd.Timestamp(target["holdout_end"]))
                   & (rows["label_end_d"] <= pd.Timestamp(target["holdout_end"]))]

    def xy(frame: pd.DataFrame):
        return frame[FEATURE_COLUMNS].to_numpy(dtype=float), frame["label"].to_numpy(dtype=float)

    X_train, y_train = xy(train)
    if len(train) < 500 or y_train.sum() < 20 or (len(y_train) - y_train.sum()) < 20:
        return {"target": target["name"], "status": "insufficient_training_rows", "n_train": len(train)}

    model = fit_logistic(X_train, y_train, l2=5.0)

    result = {"target": target["name"], "status": "trained",
              "n_train": int(len(train)), "n_valid": int(len(valid)), "n_holdout": int(len(holdout)),
              "validation": "purged_forward_label_end_within_split",
              "base_rate_train": float(y_train.mean())}
    for split_name, frame in (("valid", valid), ("holdout", holdout)):
        if len(frame) == 0:
            result[split_name] = {"n": 0}
            continue
        X, y = xy(frame)
        prob = model.predict_proba(X)
        auc = roc_auc(y, prob)
        top_decile_cut = np.quantile(prob, 0.9)
        top_mask = prob >= top_decile_cut
        precision_top_decile = float(y[top_mask].mean()) if top_mask.sum() else float("nan")
        split_result = {"n": int(len(frame)), "base_rate": float(y.mean()), "auc": float(auc),
                        "precision_top_decile": precision_top_decile, "n_top_decile": int(top_mask.sum()),
                        "brier_score": float(np.mean((prob - y) ** 2))}
        # Diagnostic only: the equal-weighted tracked-universe 63d return is a
        # broad-market proxy, not an index benchmark and not a model feature.
        by_regime = {}
        for regime in ("up", "down"):
            mask = frame["market_regime"].to_numpy() == regime
            if not mask.any():
                continue
            yr, pr = y[mask], prob[mask]
            cut = np.quantile(pr, 0.9)
            top = pr >= cut
            by_regime[regime] = {"n": int(mask.sum()), "base_rate": float(yr.mean()),
                                 "auc": float(roc_auc(yr, pr)),
                                 "precision_top_decile": float(yr[top].mean()) if top.any() else float("nan"),
                                 "brier_score": float(np.mean((pr - yr) ** 2))}
        split_result["by_market_regime"] = by_regime
        result[split_name] = split_result
    holdout_auc = result.get("holdout", {}).get("auc", float("nan"))
    holdout_base = result.get("holdout", {}).get("base_rate", float("nan"))
    holdout_prec = result.get("holdout", {}).get("precision_top_decile", float("nan"))
    result["verdict"] = ("edge" if (holdout_auc == holdout_auc and holdout_auc > AUC_ACCEPT
                                     and holdout_prec == holdout_prec and holdout_prec > holdout_base * 1.2)
                          else "no_edge")
    result["coef"] = dict(zip(["intercept", *FEATURE_COLUMNS], model.coef.tolist()))
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", required=True)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    bars = load_bars(a.bars)
    print(f"loaded {len(bars):,} daily bars, {bars['symbol'].nunique()} symbols, {bars['d'].min().date()} .. {bars['d'].max().date()}")
    feat = build_features(bars)
    results = [run_target(feat, t) for t in TARGETS]
    for r in results:
        print(json.dumps(r, indent=2, default=str))
    if a.out:
        Path(a.out).write_text(json.dumps(results, indent=2, default=str))


if __name__ == "__main__":
    main()
