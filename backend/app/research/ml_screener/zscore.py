"""Cross-sectional z-scoring: standardize each lens column across today's universe, independently
per column. Purely same-day, instrument-to-instrument - no time series, no forward data, which is
exactly what lets this feature skip the point-in-time training-history problem that limits
app/research/ml_scanner (see docs/ml-screener-methodology.md).
"""
from __future__ import annotations

import numpy as np


def cross_sectional_zscore(matrix: np.ndarray) -> np.ndarray:
    """matrix: (n_instruments, n_lenses), may contain NaN. Returns the same shape, z-scored per
    column over non-NaN values only. A NaN input stays NaN (never imputed to 0 - 0 would falsely
    claim "exactly average" for a stock with no data there). A column with zero variance (e.g.
    every scored instrument has an identical value that day) returns NaN for that whole column,
    not a divide-by-zero or a fabricated 0.
    """
    out = np.full_like(matrix, np.nan, dtype=float)
    for col in range(matrix.shape[1]):
        values = matrix[:, col]
        mask = ~np.isnan(values)
        if not mask.any():
            continue
        std = values[mask].std()
        if std == 0:
            continue
        mean = values[mask].mean()
        out[mask, col] = (values[mask] - mean) / std
    return out
