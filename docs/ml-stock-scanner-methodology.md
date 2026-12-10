# In-house ML stock scanner — methodology (FROZEN before training, 10 Dec 2026)

Research only. Decision support, not investment advice. **Shadow mode**: this produces no user-visible buy signal until it has a real, pre-registered, out-of-sample track record — same standard as every other model built this session (`docs/pm-selector-methodology.md`, `reports/2026-12-10-order-block-day-trading.md`). Classical ML only, no LLM APIs, per the original deferred-item note this initiative is built against.

## Two targets, both requested, scoped honestly against what the data actually supports
1. **Forward-return-bucket classifier ("buy-strength")**: predict whether a stock beats +15% total return over the next 63 trading days (~3 months).
2. **Multibagger classifier**: predict whether a stock beats +100% (2x) over the next 252 trading days (~12 months). Same feature pipeline and split methodology as (1), just a different label threshold/horizon — thresholds are a stated hypothesis (common retail usage of "multibagger" is 2x+ over 1-3 years; 252 trading days is the shortest defensible window that still leaves enough historical data to walk-forward test), not a validated definition.
3. **Replicate the existing rule-based Research categories** (`research_scoring.build_assessment`'s BUY/HOLD/AVOID/WAIT) as a learned proxy — **scoped but deferred, see "What's NOT built" below**: the data needed to validate this honestly over time does not exist yet.

## Real data coverage, checked before deciding scope (not assumed)
Queried directly against the production database:
| Table | Rows | Instruments | Date range | Note |
|---|---|---|---|---|
| `market_bars` (interval='1d') | 513,884 | 475 of 530 tracked equities (90%) | 2014-12-31 to 2026-12-10 | **11+ years, broad coverage — the only table deep enough for a real walk-forward split** |
| `instrument_fundamentals` | 6,200 | 357 of 530 (67%) | 2023-02-05 to 2026-11-20 (`filed_on`, point-in-time safe for 5,541 of 6,200 rows) | ~3.75 years, two-thirds of the universe — usable for a point-in-time fundamentals TIER, not as the backbone |
| `fundamental_snapshots` (the daily point-in-time re-snapshot table, `point_in_time.py`) | 356 | 355 | **2026-11-22 to 2026-12-09 — 2.5 weeks** | Just started being written; cannot support any historical walk-forward at all |
| `shareholding_snapshots` | 5,407 | 355 (67%) | 2025-01-03 to 2026-12-10 | ~2 years — usable as a point-in-time governance feature tier |

**Consequence for scope:**
- Targets 1 and 2 (forward-return, multibagger) are built on a **technical-only feature set from `market_bars`**, which has the depth for a real walk-forward split. This is the one built and run to completion in this pass (see results in `reports/2026-12-10-ml-stock-scanner.md`).
- A **fundamentals-augmented tier** (narrower universe, ~3.75 years) is designed below but **not trained in this pass** — flagged as follow-up work, not silently dropped.
- Target 3 (replicate rule-based categories) is **not built**: `fundamental_snapshots` only has 2.5 weeks of history, and `research_scoring.build_assessment`'s other inputs (news/sentiment, financial_trends) have no historical point-in-time archive either. Training "to replicate the rule" needs many historical (features, rule-output) pairs to generalize — with only ~2.5 weeks, any model would just memorize that narrow window, not learn anything that survives a real holdout. Building it honestly today would mean skipping the walk-forward discipline this whole session has been built on. Deferred until enough daily snapshots accumulate (realistically, months).

## Feature set (point-in-time correct, technical-only tier — what was actually trained)
Computed as of day T using only `market_bars` rows with `timestamp <= T` (strictly no look-ahead):
- Trailing returns: 21d, 63d, 126d, 252d.
- Realized volatility: stdev of daily log returns, 21d and 63d windows.
- Proximity to 252-day high/low: `close / max(high, 252d)`, `close / min(low, 252d)`.
- Volume trend: 21d average volume / 126d average volume.
- Relative strength: the stock's own 63d/126d return minus the **equal-weighted universe's own return over the same window** (no NIFTY/index series is stored at all — confirmed earlier this session for the order-block work; this is the same substitution already established as this codebase's convention for a regime/relative-strength proxy, not a new workaround).
A feature that cannot be computed at T (not enough trailing history yet) is `NaN`, dropped from that row, never imputed to zero or a neutral value — same missing-data discipline as everywhere else in this codebase.

## Labels
At day T, for each instrument with enough trailing history for features AND enough forward history to resolve the label:
- `buy_label(T)` = 1 if `close(T + 63 trading days) / close(T) - 1 >= 0.15`, else 0.
- `multibagger_label(T)` = 1 if `close(T + 252 trading days) / close(T) - 1 >= 1.00`, else 0.
Rows where the forward window runs past the last stored bar are dropped (label unresolved), not imputed.

## Model
**No ML library is installed in this backend's venv** (checked directly: no scikit-learn, xgboost, lightgbm, scipy, or statsmodels). `spot_study.py`'s "logistic regression and gradient boosting" reference assumes a separate `diagnostics/research_lab/.pylibs` path that does not exist in this environment either. Rather than silently add a new dependency to the project without approval, this uses a **hand-rolled logistic regression** (Newton-Raphson / IRLS, pure numpy, numerically standard and stable at this feature count) as the "proper ML with learned weights" model — genuinely fitted coefficients from training data, not hand-picked weights like `factor_rank.py`. A gradient-boosted-trees variant is flagged as a natural follow-up once either a library is approved for install or there's time to hand-roll shallow regression-stump boosting; not attempted in this pass to keep the one model actually shipped properly validated rather than two done hastily.

## Validation plan — walk-forward, frozen before any result was seen
- **Train**: 2015-01-01 to 2021-12-31.
- **Validation** (model/threshold selection only): 2022-01-01 to 2023-06-30.
- **Holdout** (decides the verdict, touched once): 2023-07-01 to the latest date that still leaves a full forward label window (2025-12 for the 63-day target, 2024-12 for the 252-day target).
- **Acceptance criterion, fixed before training**: holdout AUC-ROC > 0.55 (a weak-but-real edge over chance; this is a screening tool, not a claim of strong predictive power) AND the holdout precision at the top decile of predicted probability must beat the holdout's own base rate by a stated minimum margin. Falling short on either is reported as "no edge," not reframed after the fact.
- Reported alongside: base rate (share of all rows with label=1) in each split, so AUC/precision read against the right baseline.

## Output and shadow-mode operation
A new additive table (`ml_scanner_daily_scores`, migration `0087_ml_scanner_scores.py`) stores, per instrument per scan date: both target probabilities, the feature vector's coverage (full vs partial), and a category mapped from probability bands (documented in the scoring script, not re-derived ad hoc). A scheduled script (`backend/app/research/ml_scanner/daily_scan.py`) is written to run after 2 AM IST — **not wired into the VM's crontab in this pass**: a new always-on 2 AM production job is a standing operational commitment on a production box, left for explicit review rather than silently scheduled.

## Known limitations, stated up front
- Survivorship: `market_bars` likely reflects instruments currently tracked, not a reconstructed historical universe (a stock delisted in 2018 may not be in today's 530-instrument set at all) — this biases the walk-forward toward "stocks that turned out to still be worth tracking," a real, acknowledged risk, not fixed in this pass.
- No index/NIFTY series exists; relative strength uses the equal-weighted tracked universe as a substitute regime signal, which is itself a simplification.
- Fundamentals and governance tiers are designed but not trained (see coverage table above) - the shipped model is technical-only.
- Hand-rolled logistic regression, not a library implementation - checked against a tiny synthetic case for correctness (see tests), not against a reference library's output (none installed to compare against).
