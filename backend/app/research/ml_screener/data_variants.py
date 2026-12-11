"""Which lenses participate in the composite. "full" uses all five; "technical_fundamental" drops
the two sparsest-coverage lenses (news_sentiment, valuation - gated by MIN_COMPANY_EVENTS and a
peer universe respectively in research_scoring.py); "coverage_adjusted" drops a lens market-wide
for the day if too few of today's researched universe have it scored, rather than relying only on
the per-row renormalization in weights.composite_score.
"""
from __future__ import annotations

import numpy as np

DATA_VARIANTS = ("full", "technical_fundamental", "coverage_adjusted")
# A lens scored for fewer than this share of the day's universe is dropped market-wide under "coverage_adjusted".
COVERAGE_FLOOR = 0.5


def lens_columns_for(variant: str, all_lenses: tuple[str, ...], raw_matrix: np.ndarray | None = None) -> tuple[str, ...]:
    if variant == "full":
        return all_lenses
    if variant == "technical_fundamental":
        return tuple(lens for lens in all_lenses if lens in ("technical", "fundamental"))
    if variant == "coverage_adjusted":
        if raw_matrix is None or raw_matrix.size == 0:
            return all_lenses
        kept = []
        for i, lens in enumerate(all_lenses):
            col = raw_matrix[:, i]
            coverage = float((~np.isnan(col)).mean()) if col.size else 0.0
            if coverage >= COVERAGE_FLOOR:
                kept.append(lens)
        return tuple(kept) if kept else all_lenses
    raise ValueError(f"unknown data variant: {variant}")
