"""Walk-forward test with an embargo, two baselines and the frozen pass verdict.

To score the stocks of formation date T the model may learn only from formation dates whose whole outcome window had ENDED by T (t0 + horizon <= T): anything later would leak the
future. Each test cohort is therefore scored by a model that could have existed on that day. The model is a ridge logistic regression on cross-sectional percentile ranks (the
hand-rolled IRLS already used by the in-house scanner; no ML library is installed in the backend). Baselines: the cohort's base rate (a coin with the right odds) and 'small and cheap'
(the mean of the small-size rank and the free-cash-flow / earnings-yield rank), which the model must beat to be worth its complexity."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from app.research.ml_scanner.logistic import LogisticModel, fit_logistic, roc_auc
from app.research.multibagger_ml import features as F
from app.research.multibagger_ml.config import MLConfig
from app.research.multibagger_ml.labels import add_years

MODEL_COLUMNS = (*F.FEATURES, "missing_share")


@dataclass
class Cohort:
    t0: str
    n: int
    positives: int
    base_rate: float
    auc: float | None
    top_n: int
    top_hit_rate: float
    lift: float | None
    baseline_lift: float | None
    top_median_multiple: float | None
    all_median_multiple: float | None
    top_wipeout_rate: float
    all_wipeout_rate: float


def design(df: pd.DataFrame) -> np.ndarray:
    ranks = F.rank_matrix(df)
    return ranks[list(MODEL_COLUMNS)].to_numpy(dtype=float)


def small_and_cheap(df: pd.DataFrame) -> np.ndarray:
    r = F.rank_matrix(df)
    cheap = np.where(df["fcf_yield"].notna(), r["fcf_yield"], r["earnings_yield"])
    return ((1 - r["log_mcap"]) + cheap).to_numpy(dtype=float) / 2


def fit(df: pd.DataFrame, cfg: MLConfig) -> LogisticModel:
    return fit_logistic(design(df), df["y"].to_numpy(dtype=float), l2=cfg.model.l2)


def _top(scores: np.ndarray, frac: float) -> np.ndarray:
    k = max(1, int(round(len(scores) * frac)))
    return np.argsort(-scores, kind="stable")[:k]


def cohort_metrics(t0: date, test: pd.DataFrame, scores: np.ndarray, cfg: MLConfig) -> Cohort:
    y = test["y"].to_numpy(dtype=float)
    mult = test["multiple"].to_numpy(dtype=float)
    wipe = test["wipeout"].to_numpy(dtype=float)
    base = float(y.mean()) if len(y) else 0.0
    top = _top(scores, cfg.model.top_fraction)
    base_top = _top(small_and_cheap(test), cfg.model.top_fraction)
    hit = float(y[top].mean())
    return Cohort(t0=t0.isoformat(), n=len(y), positives=int(y.sum()), base_rate=round(base, 4), auc=None if y.sum() in (0, len(y)) else round(roc_auc(y, scores), 4),
                  top_n=len(top), top_hit_rate=round(hit, 4), lift=None if base == 0 else round(hit / base, 3),
                  baseline_lift=None if base == 0 else round(float(y[base_top].mean()) / base, 3),
                  top_median_multiple=round(float(np.median(mult[top])), 3), all_median_multiple=round(float(np.median(mult)), 3),
                  top_wipeout_rate=round(float(wipe[top].mean()), 4), all_wipeout_rate=round(float(wipe.mean()), 4))


def walk_forward(df: pd.DataFrame, cfg: MLConfig) -> dict[str, Any]:
    lab = df[df["y"].notna()].copy()
    lab["y"] = lab["y"].astype(int)
    dates = sorted(lab["t0"].unique())
    cohorts: list[Cohort] = []
    for t in dates:
        train = lab[[add_years(d, cfg.label.horizon_years) <= t for d in lab["t0"]]]
        if train["t0"].nunique() < cfg.timing.min_train_cohorts or train["y"].sum() < 5:
            continue
        test = lab[lab["t0"] == t]
        if len(test) < 20 or test["y"].sum() == 0:
            continue
        model = fit(train, cfg)
        cohorts.append(cohort_metrics(t, test, model.predict_proba(design(test)), cfg))
    return {"cohorts": [asdict(c) for c in cohorts], "summary": summarise(cohorts, cfg)}


def summarise(cohorts: list[Cohort], cfg: MLConfig) -> dict[str, Any]:
    p = cfg.passing
    aucs = [c.auc for c in cohorts if c.auc is not None]
    lifts = [c.lift for c in cohorts if c.lift is not None]
    blifts = [c.baseline_lift for c in cohorts if c.baseline_lift is not None]
    mean = (lambda xs: None if not xs else round(float(np.mean(xs)), 3))
    wipe_ratio = mean([c.top_wipeout_rate / c.all_wipeout_rate for c in cohorts if c.all_wipeout_rate > 0])
    checks = {
        "enough_cohorts": len(cohorts) >= p.min_test_cohorts,
        "auc": bool(aucs) and float(np.mean(aucs)) >= p.min_mean_auc,
        "lift": bool(lifts) and float(np.mean(lifts)) >= p.min_mean_top_decile_lift,
        "lift_consistency": bool(lifts) and sum(1 for x in lifts if x >= 1.2) / len(lifts) >= p.min_share_cohorts_lift_1_2,
        "beats_baseline": (not p.must_beat_baseline) or (bool(lifts) and bool(blifts) and float(np.mean(lifts)) > float(np.mean(blifts))),
        "wipeouts": wipe_ratio is None or wipe_ratio <= p.max_wipeout_ratio,
    }
    return {"test_cohorts": len(cohorts), "mean_auc": mean(aucs), "mean_lift": mean(lifts), "mean_baseline_lift": mean(blifts),
            "share_cohorts_lift_1_2": None if not lifts else round(sum(1 for x in lifts if x >= 1.2) / len(lifts), 3), "wipeout_ratio": wipe_ratio,
            "mean_base_rate": mean([c.base_rate for c in cohorts]), "checks": checks, "passed": all(checks.values())}
