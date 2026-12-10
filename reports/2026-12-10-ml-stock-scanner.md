# In-house ML stock scanner — first walk-forward result (10 Dec 2026)

Hypothetical research. Decision support, not investment advice. **Shadow mode, unvalidated** — nothing here is a buy signal yet; see `docs/ml-stock-scanner-methodology.md` for the frozen methodology this result was run against (splits and acceptance criterion fixed before training).

## What this is
Two hand-rolled logistic regression classifiers (no ML library is installed in this backend's venv — checked directly, see methodology doc), trained walk-forward on real point-in-time technical features from 459 NSE equities, 2020-11-20 to 2026-12-10. Replaces nothing — the existing rule-based `factor_rank.py` and the PM Selector are untouched.

## Real data coverage differed from what the methodology doc first assumed — corrected before training
The aggregate `min(timestamp)` across the universe is 2014-12-31, but that's a handful of outlier symbols. The actual per-symbol depth: median first bar **2021-02-22**, 25th percentile **2023-02-21**, 90th percentile **2026-05-10** (i.e. ~10% of the tracked universe was added this year with almost no history). The walk-forward splits in the methodology doc assumed ~11 years of depth; corrected to the real distribution before any model saw the data:

| Split | Window |
|---|---|
| Train | up to 2023-12-31 |
| Validation | 2024-01-01 – 2024-09-30 |
| Holdout (63-day target) | 2024-10-01 – 2026-09-30 |
| Holdout (252-day target) | 2024-10-01 – 2025-12-31 |

## Results

### Target 1: beats +15% in 63 trading days ("buy-strength")
| Split | n | base rate | AUC | precision @ top decile |
|---|---|---|---|---|
| Train | 133,777 | 28.5% | — | — |
| Validation | 63,208 | 25.4% | 0.552 | 30.0% |
| **Holdout** | 180,516 | **15.2%** | **0.665** | **22.4%** (1.47x base rate) |

**Verdict per the frozen criterion (AUC > 0.55 AND top-decile precision > 1.2x base rate): passes, labeled "edge."**

### Target 2: 2x+ in 252 trading days ("multibagger")
| Split | n | base rate | AUC | precision @ top decile |
|---|---|---|---|---|
| Train | 133,588 | **14.1%** | — | — |
| Validation | 63,035 | **2.3%** | 0.700 | 6.6% |
| **Holdout** | 106,841 | **1.75%** | **0.602** | **2.5%** (1.44x base rate) |

**Verdict per the same frozen criterion: passes, labeled "edge."**

## Why "passes the criterion" is not the headline — three things that temper this hard

1. **The multibagger base rate collapsed 8x from train to holdout (14.1% → 1.75%).** The training window (through 2023) was an unusually strong period for 2x-in-a-year moves across this universe; 2024-2025 was not. A model trained mostly on an anomalous bull stretch may be partly learning "what a strong-momentum regime looks like," not a stable, regime-independent pattern. This is the same kind of regime-dependence this session already found and flagged for the order-block mechanism — a model clearing a pre-registered bar on one historical window is not the same as a model that will keep working.
2. **The absolute hit rates are still low even in the best-ranked decile.** Top-decile precision is 22.4% (target 1) and 2.5% (target 2) in holdout — meaning even among the names the model ranks most confidently, it's wrong 78% and 97.5% of the time respectively. The *lift* over the base rate (1.4-1.5x) is real and passes the pre-registered bar, but "weak, real, statistically-above-chance tilt" is the honest description, not "the model finds winners."
3. **Holdout AUC was HIGHER than validation AUC for target 1** (0.665 vs 0.552) — the opposite of the usual degradation pattern. No hyperparameter search touched the validation split (the L2 penalty was fixed in advance, not tuned), so this isn't validation leakage in the usual sense, but it's still a result worth treating with suspicion rather than taking as confirmation — could be regime luck in the holdout window just as easily as a real improvement.

## What's NOT built (disclosed, not silently dropped)
- **Target 3** (replicate the existing rule-based Research categories): not attempted. `fundamental_snapshots` has only 2.5 weeks of history; training "to replicate the rule" over time needs many historical (feature, rule-output) pairs, which don't exist yet. Deferred until enough daily snapshots accumulate.
- **Fundamentals/governance feature tiers**: designed in the methodology doc, not trained — only two-thirds of the universe has `instrument_fundamentals` coverage and ~3.75 years of point-in-time depth, versus the full technical-only universe's ~6 years for the median stock. Left as explicit follow-up.
- **Gradient boosting**: the methodology doc names this as a natural second model; not built in this pass to ship the one model properly validated rather than two done hastily.
- **Model persistence / the actual daily_scan.py scoring path**: `daily_scan.py` is a scoring skeleton — it loads the universe and documents the scoring logic, but does not load a persisted trained model artifact (today's training run's coefficients were not serialized to a file the scan script reads). Wiring that up, and the cron entry itself, are both explicitly left for the parent to review — a new always-on 2 AM job is a standing production commitment, not something to schedule silently.
- **Survivorship risk**: `market_bars` likely reflects the currently-tracked universe, not a reconstructed historical one — a stock delisted years ago wouldn't appear in training at all. Not corrected for in this pass.

## Files
- `docs/ml-stock-scanner-methodology.md` — frozen methodology, splits corrected to real data coverage before training.
- `backend/app/research/ml_scanner/{features,logistic,train,daily_scan}.py`, `__init__.py`.
- `backend/migrations/versions/0087_ml_scanner_scores.py` — new additive table, not yet populated by a live job.
- `backend/tests/test_ml_scanner.py` — 8 tests: point-in-time correctness (a feature at row T is provably unaffected by any future row), no cross-symbol leakage, relative-strength correctness, label construction, logistic regression sign-recovery on a synthetic case, AUC correctness, split-boundary ordering.
