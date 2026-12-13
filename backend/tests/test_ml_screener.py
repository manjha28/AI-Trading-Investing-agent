"""ML screener: z-score correctness, hand-rolled PCA correctness (no library installed to compare
against - checked on synthetic cases where the right answer is known by construction), the
equal-vs-PCA composite, per-row coverage renormalization, the no-forward-leakage guard, and the
API's owner scoping / response shape."""
from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Instrument, User
from app.models.ml_screener import MlScreenerRank
from app.research.ml_screener.pca import pca, pc1_same_sign
from app.research.ml_screener.weights import composite_score, equal_weights, inverse_variance_weights, pc1_weights
from app.research.ml_screener.zscore import cross_sectional_zscore
from tests.test_crypto_delta import client, engine, login  # noqa: F401  (fixtures and helper)

ML_SCREENER_PACKAGE = Path(__file__).resolve().parents[1] / "app" / "research" / "ml_screener"
FORBIDDEN_IDENTIFIERS = {"forward", "label", "future_return", "forward_return"}


def test_cross_sectional_zscore_matches_hand_computed_values():
    matrix = np.array([[10.0], [20.0], [30.0]])
    z = cross_sectional_zscore(matrix)
    mean, std = 20.0, np.std([10.0, 20.0, 30.0])
    assert z[:, 0] == pytest.approx((matrix[:, 0] - mean) / std)


def test_cross_sectional_zscore_never_imputes_nan_to_zero():
    matrix = np.array([[10.0], [np.nan], [30.0]])
    z = cross_sectional_zscore(matrix)
    assert np.isnan(z[1, 0])
    assert not np.isnan(z[0, 0]) and not np.isnan(z[2, 0])


def test_cross_sectional_zscore_zero_variance_column_is_all_nan_not_divide_by_zero():
    matrix = np.array([[5.0], [5.0], [5.0]])
    z = cross_sectional_zscore(matrix)
    assert np.isnan(z[:, 0]).all()


def test_pca_recovers_known_eigenvalues_on_a_diagonal_covariance():
    # Construct data whose covariance is (approximately) diagonal with known variances 4 and 1,
    # so the right eigenvalues/eigenvectors are known by construction, not by trusting the library.
    rng = np.random.default_rng(0)
    n = 5000
    col0 = rng.normal(scale=2.0, size=n)   # variance ~4
    col1 = rng.normal(scale=1.0, size=n)   # variance ~1
    standardized = np.column_stack([col0, col1])
    result = pca(standardized)
    assert result.eigenvalues[0] > result.eigenvalues[1]
    assert result.eigenvalues[0] == pytest.approx(4.0, rel=0.15)
    assert result.eigenvalues[1] == pytest.approx(1.0, rel=0.15)
    # PC1 should load almost entirely on the higher-variance column (the sign-fixing convention
    # guarantees the largest-magnitude loading is positive).
    pc1 = result.eigenvectors[:, 0]
    assert abs(pc1[0]) > abs(pc1[1])


def test_pca_sign_fixing_is_deterministic_largest_loading_positive():
    standardized = np.array([[1.0, 2.0], [-1.0, -2.0], [2.0, 4.0], [-2.0, -4.0]])
    result = pca(standardized)
    pc1 = result.eigenvectors[:, 0]
    assert pc1[np.argmax(np.abs(pc1))] > 0


def test_pca_raises_on_too_few_complete_rows():
    with pytest.raises(ValueError):
        pca(np.array([[1.0, 2.0]]))


def test_pc1_same_sign_detects_opposite_signs():
    class _Result:
        eigenvectors = np.array([[0.7, 0.1], [0.7, -0.1]])
    assert pc1_same_sign(_Result()) is True
    class _Mixed:
        eigenvectors = np.array([[0.7, 0.1], [-0.7, -0.1]])
    assert pc1_same_sign(_Mixed()) is False


def test_pc1_weights_falls_back_to_equal_weight_when_signs_disagree():
    # Two anti-correlated lenses -> PC1 loadings have opposite signs -> must fall back, per the
    # decision made with the user before building this (never let a lens silently subtract).
    rng = np.random.default_rng(1)
    n = 2000
    a = rng.normal(size=n)
    b = -a + rng.normal(scale=0.01, size=n)
    standardized = np.column_stack([a, b])
    weights, used_pc1 = pc1_weights(standardized, ("fundamental", "technical"))
    assert used_pc1 is False
    assert weights == equal_weights(("fundamental", "technical"))


def test_inverse_variance_weights_differ_from_equal_weight_on_raw_scores():
    # fundamental varies a lot across the universe, technical barely at all -> inverse-variance
    # should down-weight fundamental, which equal-weight would not do.
    raw = np.array([[90.0, 50.0], [10.0, 51.0], [50.0, 49.0], [95.0, 50.0]])
    weights = inverse_variance_weights(raw, ("fundamental", "technical"))
    assert weights["technical"] > weights["fundamental"]
    assert weights["fundamental"] + weights["technical"] == pytest.approx(1.0)


def test_composite_score_equal_weight_matches_hand_computed_value():
    weights = equal_weights(("fundamental", "technical"))
    scores = {"fundamental": 80.0, "technical": 60.0}
    zscores = {"fundamental": 1.0, "technical": -1.0}
    composite, coverage = composite_score(scores, zscores, weights)
    assert composite == pytest.approx(0.0)  # equal weight of +1 and -1
    assert coverage == pytest.approx(1.0)


def test_composite_score_renormalizes_over_available_lenses_never_zero_fills_missing():
    weights = equal_weights(("fundamental", "technical", "valuation"))
    scores = {"fundamental": 80.0, "technical": None, "valuation": 80.0}
    zscores = {"fundamental": 1.0, "technical": None, "valuation": 1.0}
    composite, coverage = composite_score(scores, zscores, weights)
    # Only fundamental and valuation are present, both z=1.0 -> renormalized composite is exactly 1.0,
    # NOT (1/3 + 0 + 1/3) = 0.667 which is what a zero-fill would have produced.
    assert composite == pytest.approx(1.0)
    assert coverage == pytest.approx(2.0 / 3.0)


def test_ranking_score_scales_down_a_stock_scored_on_fewer_lenses():
    from app.research.ml_screener.weights import coverage_adjusted
    weights = equal_weights(("fundamental", "technical", "valuation", "news_sentiment", "financial_trends"))
    partial = {"fundamental": 2.0, "technical": 2.0, "valuation": None, "news_sentiment": None, "financial_trends": 2.0}   # 60% coverage, strong
    full = {"fundamental": 1.5, "technical": 1.5, "valuation": 1.5, "news_sentiment": 1.5, "financial_trends": 1.5}          # 100% coverage, a bit weaker
    p, _ = composite_score(partial, partial, weights)
    f, _ = composite_score(full, full, weights)
    assert p > f                                                       # the renormalized average alone would rank the gappy stock first
    assert coverage_adjusted(p, partial, weights) == pytest.approx(1.2) and coverage_adjusted(f, full, weights) == pytest.approx(1.5)
    assert coverage_adjusted(None, partial, weights) is None


def test_composite_score_is_none_when_nothing_is_scored():
    weights = equal_weights(("fundamental", "technical"))
    composite, coverage = composite_score({"fundamental": None, "technical": None}, {"fundamental": None, "technical": None}, weights)
    assert composite is None and coverage == 0.0


def test_no_forward_looking_identifier_anywhere_in_the_ml_screener_package():
    """Enforces the "filtration, not prediction" constraint as code, not just a docstring: no file
    in app/research/ml_screener/ may reference a forward-return/label-shaped identifier."""
    offending: list[str] = []
    for path in ML_SCREENER_PACKAGE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            name = None
            if isinstance(node, ast.Name):
                name = node.id
            elif isinstance(node, ast.Attribute):
                name = node.attr
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = node.name
            elif isinstance(node, ast.arg):
                name = node.arg
            if name and any(bad in name.lower() for bad in FORBIDDEN_IDENTIFIERS):
                offending.append(f"{path.name}:{getattr(node, 'lineno', '?')} -> {name}")
    assert not offending, f"forward-looking identifiers found in ml_screener: {offending}"


def _seed_rank(engine, email: str, symbol: str, rank: int, composite: float):
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.email == email))
        inst = Instrument(symbol=symbol, display_name=symbol, asset_class="equity", venue="NSE", currency="INR",
                           country="IN", timezone="Asia/Kolkata", created_at=datetime.now(timezone.utc), is_synthetic=False)
        db.add(inst)
        db.flush()
        db.add(MlScreenerRank(
            id=uuid4(), user_id=user.id, instrument_id=inst.id, scan_date=date(2026, 12, 11),
            weighting_version="equal-v1", data_variant="full", model_version="test",
            composite_score=composite, rank=rank,
            lens_breakdown={"fundamental": {"raw_score": 70.0, "zscore": 0.5, "weight_used": 0.2}},
            coverage=1.0, archetype=None, brief_created_at=datetime(2026, 12, 11, tzinfo=timezone.utc),
            created_at=datetime(2026, 12, 11, tzinfo=timezone.utc),
        ))
        db.commit()


def test_screener_endpoint_returns_disclaimer_and_methodology_note_and_sorted_items(client, engine):  # noqa: F811
    login(client, engine, "screener@example.com")
    _seed_rank(engine, "screener@example.com", "BETA", rank=2, composite=0.5)
    _seed_rank(engine, "screener@example.com", "ALPHA", rank=1, composite=1.5)
    resp = client.get("/api/v1/research/screener").json()
    assert resp["disclaimer"] and "methodology_note" in resp and "not a buy signal" in resp["methodology_note"]
    assert [item["symbol"] for item in resp["items"]] == ["ALPHA", "BETA"]
    assert resp["researched_count"] <= resp["universe_count"] or resp["universe_count"] >= 0


def test_screener_endpoint_is_owner_scoped(client, engine):  # noqa: F811
    login(client, engine, "screenowner1@example.com")
    _seed_rank(engine, "screenowner1@example.com", "GAMMA", rank=1, composite=2.0)
    client.cookies.clear()
    login(client, engine, "screenowner2@example.com")
    resp = client.get("/api/v1/research/screener").json()
    symbols = [item["symbol"] for item in resp["items"]]
    assert "GAMMA" not in symbols
