"""Three weighting variants for combining the z-scored lens columns into one composite score.
Equal weight is the default (practitioner consensus: cross-sectional equal-weight compositing of
z-scored factors is the standard, robust baseline and is hard to beat out of sample without fitting
against forward returns - which this feature deliberately does not do, see
docs/ml-screener-methodology.md). PC1 and inverse-variance are offered as transparent alternatives,
never claimed to be better, since no forward-return validation exists here by design.
"""
from __future__ import annotations

import numpy as np

from app.research.ml_screener.pca import pc1_same_sign, pca

WEIGHTING_VARIANTS = ("equal", "pc1", "inverse_variance")


def equal_weights(lens_columns: tuple[str, ...]) -> dict[str, float]:
    return {lens: 1.0 / len(lens_columns) for lens in lens_columns}


def inverse_variance_weights(raw_matrix: np.ndarray, lens_columns: tuple[str, ...]) -> dict[str, float]:
    """Computed on the RAW (pre-z-score) 0-100 scores, so this is actually distinct from equal
    weight - after z-scoring, every column's variance is ~1 by construction and this would
    collapse to equal weight, defeating the point of offering it as a separate variant.
    """
    variances = []
    for col in range(raw_matrix.shape[1]):
        values = raw_matrix[:, col]
        values = values[~np.isnan(values)]
        variances.append(float(values.var()) if len(values) > 1 and values.var() > 0 else None)
    inv = np.array([1.0 / v if v else 0.0 for v in variances])
    if inv.sum() == 0:
        return equal_weights(lens_columns)
    inv = inv / inv.sum()
    return dict(zip(lens_columns, inv.tolist()))


def pc1_weights(standardized_matrix: np.ndarray, lens_columns: tuple[str, ...]) -> tuple[dict[str, float], bool]:
    """Returns (weights, used_pc1). If PC1's loadings are not all the same sign, or there isn't
    enough complete-case data to compute a covariance matrix at all, falls back to equal weight and
    reports used_pc1=False so the caller can show a "fell back to equal weight" note - the decision
    made with the user before building this.
    """
    try:
        result = pca(standardized_matrix)
    except ValueError:
        return equal_weights(lens_columns), False
    if not pc1_same_sign(result):
        return equal_weights(lens_columns), False
    pc1 = result.eigenvectors[:, 0]
    denom = np.abs(pc1).sum()
    if denom == 0:
        return equal_weights(lens_columns), False
    normalized = np.abs(pc1) / denom
    return dict(zip(lens_columns, normalized.tolist())), True


def composite_score(
    scores: dict[str, float | None], zscores: dict[str, float | None], weights: dict[str, float]
) -> tuple[float | None, float]:
    """Weighted sum of whichever z-scored lenses are present for this instrument, renormalizing the
    weights over just those lenses (same idea as research_scoring.assess_horizons's denominator
    renormalization - an unscored lens is never treated as zero/neutral). Returns
    (composite_or_None, coverage_fraction_over_the_active_lens_set).
    """
    available = {lens: z for lens, z in zscores.items() if z is not None}
    if not available:
        return None, 0.0
    total_weight = sum(weights[lens] for lens in available)
    if total_weight <= 0:
        return None, 0.0
    composite = sum(weights[lens] * z for lens, z in available.items()) / total_weight
    return float(composite), len(available) / len(weights)


def coverage_adjusted(composite: float | None, zscores: dict[str, float | None], weights: dict[str, float]) -> float | None:
    """The score the screener RANKS on: the renormalized composite scaled by the share of weight the stock was actually scored on.
    Equivalent to counting an unscored lens as average (z = 0) for ranking only, so a stock missing valuation and news can no longer
    outrank a fully scored one on two strong lenses alone (feature review fix 12). The raw z-scores stay in lens_breakdown."""
    if composite is None:
        return None
    total = sum(weights.values())
    if total <= 0:
        return None
    share = sum(weights[lens] for lens, z in zscores.items() if z is not None) / total
    return float(composite * share)
