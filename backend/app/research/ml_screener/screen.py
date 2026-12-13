"""Orchestrates the ML screener: pull already-computed lens scores -> cross-sectional z-score ->
pick a weighting variant -> rank. A same-day, unsupervised filter - never fit against a forward
return anywhere in this module. See docs/ml-screener-methodology.md.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import numpy as np
from sqlalchemy.orm import Session

from app.research.ml_screener.data_variants import lens_columns_for
from app.research.ml_screener.features import LENS_COLUMNS, collect_lens_scores
from app.research.ml_screener.weights import composite_score, coverage_adjusted, equal_weights, inverse_variance_weights, pc1_weights
from app.research.ml_screener.zscore import cross_sectional_zscore

MODEL_VERSION = "ml-screener-0.2.0"   # 0.2.0: ranks on the coverage-adjusted composite


def run_screen(
    db: Session, user_id: UUID, *, weighting: str = "equal", data_variant: str = "full", now: datetime | None = None
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    rows, universe_count = collect_lens_scores(db, user_id, now=now)
    fresh_rows = [r for r in rows if not r.stale]
    researched_count = len(rows)

    if fresh_rows:
        raw_matrix = np.array(
            [[r.scores[lens] if r.scores[lens] is not None else np.nan for lens in LENS_COLUMNS] for r in fresh_rows],
            dtype=float,
        )
    else:
        raw_matrix = np.zeros((0, len(LENS_COLUMNS)))

    active_lenses = lens_columns_for(data_variant, LENS_COLUMNS, raw_matrix if data_variant == "coverage_adjusted" else None)
    lens_idx = [LENS_COLUMNS.index(lens) for lens in active_lenses]
    variant_matrix = raw_matrix[:, lens_idx] if raw_matrix.size else raw_matrix.reshape(0, len(active_lenses))
    z_matrix = cross_sectional_zscore(variant_matrix) if variant_matrix.size else variant_matrix

    used_pc1: bool | None = None
    if weighting == "equal":
        weights = equal_weights(active_lenses)
    elif weighting == "inverse_variance":
        weights = inverse_variance_weights(variant_matrix, active_lenses) if variant_matrix.size else equal_weights(active_lenses)
    elif weighting == "pc1":
        if variant_matrix.size:
            weights, used_pc1 = pc1_weights(z_matrix, active_lenses)
        else:
            weights, used_pc1 = equal_weights(active_lenses), False
    else:
        raise ValueError(f"unknown weighting: {weighting}")

    items: list[dict[str, Any]] = []
    for i, row in enumerate(fresh_rows):
        scores = {lens: row.scores[lens] for lens in active_lenses}
        zscores = {
            lens: (float(z_matrix[i, j]) if not np.isnan(z_matrix[i, j]) else None)
            for j, lens in enumerate(active_lenses)
        }
        composite, coverage = composite_score(scores, zscores, weights)
        composite = coverage_adjusted(composite, zscores, weights)   # missing lenses count as average for ranking: gaps never lift a stock
        lens_breakdown = {
            lens: {"raw_score": scores[lens], "zscore": zscores[lens], "weight_used": weights[lens]}
            for lens in active_lenses
        }
        items.append({
            "instrument_id": row.instrument_id, "symbol": row.symbol, "composite_score": composite,
            "coverage": coverage, "lens_breakdown": lens_breakdown, "brief_created_at": row.brief_created_at,
        })

    ranked = sorted((it for it in items if it["composite_score"] is not None), key=lambda it: it["composite_score"], reverse=True)
    unranked = [it for it in items if it["composite_score"] is None]
    for rank, it in enumerate(ranked, start=1):
        it["rank"] = rank
    for it in unranked:
        it["rank"] = None

    return {
        "as_of": now.date().isoformat(),
        "model_version": MODEL_VERSION,
        "weighting": weighting,
        "weighting_version": f"{weighting}-v1",   # unchanged so stored history and the page keep reading; MODEL_VERSION marks the coverage adjustment
        "used_pc1": used_pc1,
        "data_variant": data_variant,
        "active_lenses": list(active_lenses),
        "universe_count": universe_count,
        "researched_count": researched_count,
        "stale_count": researched_count - len(fresh_rows),
        "items": ranked + unranked,
    }
