"""Hand-rolled PCA (eigendecomposition of the cross-sectional covariance matrix), pure numpy - same
"no ML library in this venv" constraint as app/research/ml_scanner/logistic.py (checked directly:
no scikit-learn/scipy). Used ONLY as a same-day, unsupervised diagnostic and alternative weighting
- never fit against a forward return. See docs/ml-screener-methodology.md.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class PCAResult:
    eigenvalues: np.ndarray            # descending
    eigenvectors: np.ndarray           # columns, matching eigenvalues order; eigenvectors[:, 0] = PC1
    explained_variance_ratio: np.ndarray


def pca(standardized: np.ndarray) -> PCAResult:
    """standardized: (n_instruments, n_lenses) z-scored matrix. Rows with any NaN are dropped for
    this computation only (documented here, not hidden) - PCA needs a complete-case matrix.
    Eigendecomposition uses np.linalg.eigh (the covariance matrix is symmetric by construction),
    the numerically appropriate and simpler choice here over the general eig/SVD route.
    """
    complete = standardized[~np.isnan(standardized).any(axis=1)]
    if complete.shape[0] < 2 or complete.shape[1] < 2:
        raise ValueError("not enough complete-case rows or columns to compute a covariance matrix")
    cov = np.cov(complete, rowvar=False)
    eigenvalues, eigenvectors = np.linalg.eigh(cov)
    order = np.argsort(eigenvalues)[::-1]
    eigenvalues, eigenvectors = eigenvalues[order], eigenvectors[:, order]
    # PCA's sign is not identifiable - fix it deterministically so repeated runs agree: flip each
    # eigenvector so its largest-magnitude loading is positive.
    for i in range(eigenvectors.shape[1]):
        col = eigenvectors[:, i]
        if col[np.argmax(np.abs(col))] < 0:
            eigenvectors[:, i] = -col
    total = eigenvalues.sum()
    explained = eigenvalues / total if total > 0 else np.zeros_like(eigenvalues)
    return PCAResult(eigenvalues=eigenvalues, eigenvectors=eigenvectors, explained_variance_ratio=explained)


def pc1_same_sign(result: PCAResult) -> bool:
    """True if every loading in PC1 shares the same sign, so it can be used as a weight vector
    without one lens subtracting from the composite. Per the decision made with the user before
    building this: a False result means the caller must fall back to equal weight for that day,
    with a visible note - never silently let a lens subtract.
    """
    pc1 = result.eigenvectors[:, 0]
    return bool(np.all(pc1 >= 0) or np.all(pc1 <= 0))
