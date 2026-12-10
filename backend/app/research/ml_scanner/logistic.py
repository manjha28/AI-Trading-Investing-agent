"""Hand-rolled logistic regression (Newton-Raphson / IRLS), pure numpy.

No ML library is installed in this backend's venv (checked directly: no scikit-learn, xgboost,
lightgbm, scipy, statsmodels - see docs/ml-stock-scanner-methodology.md). IRLS is the textbook,
numerically standard way to fit logistic regression without an external library at this feature
count (~11 features, tens of thousands of rows) - converges in single-digit iterations for a
well-conditioned, standardized design matrix.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def _sigmoid(z: np.ndarray) -> np.ndarray:
    out = np.empty_like(z)
    pos = z >= 0
    out[pos] = 1.0 / (1.0 + np.exp(-z[pos]))
    ez = np.exp(z[~pos])
    out[~pos] = ez / (1.0 + ez)
    return out


@dataclass
class LogisticModel:
    coef: np.ndarray        # includes the intercept as coef[0]
    feature_mean: np.ndarray
    feature_std: np.ndarray

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        Xs = (X - self.feature_mean) / self.feature_std
        design = np.hstack([np.ones((Xs.shape[0], 1)), Xs])
        return _sigmoid(design @ self.coef)


def fit_logistic(X: np.ndarray, y: np.ndarray, *, l2: float = 1.0, max_iter: int = 50, tol: float = 1e-6) -> LogisticModel:
    """X: (n, p) feature matrix, already NaN-free (caller drops/imputes before calling). y: (n,) in {0, 1}.
    l2: ridge penalty on the non-intercept coefficients (standard regularization to keep this stable with
    correlated return/momentum features - without it, IRLS can diverge on collinear inputs)."""
    n, p = X.shape
    mean, std = X.mean(axis=0), X.std(axis=0)
    std = np.where(std > 0, std, 1.0)
    Xs = (X - mean) / std
    design = np.hstack([np.ones((n, 1)), Xs])
    beta = np.zeros(p + 1)
    penalty = np.eye(p + 1) * l2
    penalty[0, 0] = 0.0  # never penalize the intercept

    for _ in range(max_iter):
        z = design @ beta
        prob = _sigmoid(z)
        w = np.clip(prob * (1 - prob), 1e-6, None)
        grad = design.T @ (y - prob) - penalty @ beta
        hessian = -(design.T * w) @ design - penalty
        try:
            step = np.linalg.solve(hessian, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(hessian, grad, rcond=None)[0]
        beta_new = beta - step
        if np.max(np.abs(beta_new - beta)) < tol:
            beta = beta_new
            break
        beta = beta_new
    return LogisticModel(coef=beta, feature_mean=mean, feature_std=std)


def roc_auc(y_true: np.ndarray, y_score: np.ndarray) -> float:
    """Rank-based AUC (Mann-Whitney U form) - no external library needed."""
    order = np.argsort(y_score)
    ranks = np.empty(len(y_score))
    ranks[order] = np.arange(1, len(y_score) + 1)
    # average ranks for ties
    _, inv, counts = np.unique(y_score, return_inverse=True, return_counts=True)
    sums = np.zeros(len(counts))
    np.add.at(sums, inv, ranks)
    avg_rank_per_value = sums / counts
    ranks = avg_rank_per_value[inv]
    n1 = y_true.sum()
    n0 = len(y_true) - n1
    if n1 == 0 or n0 == 0:
        return float("nan")
    sum_ranks_pos = ranks[y_true == 1].sum()
    u = sum_ranks_pos - n1 * (n1 + 1) / 2
    return float(u / (n1 * n0))
