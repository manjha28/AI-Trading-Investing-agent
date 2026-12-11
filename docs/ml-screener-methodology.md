# In-house ML screener — methodology (FROZEN before results, 11 Dec 2026)

Research only. Decision support, not investment advice. **This is a filtration/ranking tool, not a prediction model.** No forward-return label is used anywhere in this feature, by design — the user's explicit instruction building this was "make sure we use ML for filtration and not prediction." This is the deliberate opposite paradigm from `backend/app/research/ml_scanner/` (`docs/ml-stock-scanner-methodology.md`), which trains a hand-rolled logistic regression against forward-return labels ("+15% in 63 days", "2x in 252 days") — that module stays as-is, shadow-mode, untouched. The screener here never looks at a future bar, never fits against a return, and the enforcement of that is a test (an AST scan of every file in `app/research/ml_screener/` for `forward`/`label`/`future_return`-shaped identifiers), not just this paragraph.

## What already exists, reused as-is (no new data fetching)

`research_scoring.py` already computes five weighted "lens" scores per instrument, every time the research pipeline runs on it (`COMPONENTS`, line 31): `fundamental`, `technical`, `financial_trends`, `news_sentiment`, `valuation` — each 0-100, stored in `InstrumentResearchBrief.sections["assessment"]["components"][lens]["score"]`. These are combined today via `HORIZON_WEIGHTS` (line 45-49) into a swing/positional/long-term recommendation — weights the code's own comment calls "Starting hypotheses, NOT validated weights." Important finding confirmed by reading every `score_*` function's signature: **the five lens scores themselves are computed once per instrument, horizon-independent** — only the final blend into swing/positional/long-term differs. This screener therefore produces a single, horizon-agnostic ranking from the five lens scores directly; it does not need a `horizon` dimension in its own computation, and is not an attempt to replace or re-derive `HORIZON_WEIGHTS`.

This sidesteps the exact data-depth problem that blocked the ml_scanner's fundamentals tier (`fundamental_snapshots` has only ~2.5 weeks of point-in-time history — not enough for any walk-forward training): **a same-day, cross-sectional composite needs zero historical depth.** It only needs today's five lens scores across today's universe.

## Real-world grounding (web search, 11 Dec 2026)

Standard quant-equity multi-factor screening practice: compute per-factor cross-sectional z-scores (standardize each factor across the universe on the same day), then combine into a composite. Practitioner consensus (several 2026 quant-screening writeups and open multi-factor frameworks reviewed): **equal-weight averaging of z-scored factors is the standard default and is "very hard to beat out of sample."** The common alternative — optimizing weights against historical forward returns (e.g. maximizing information coefficient) — is explicitly the prediction paradigm this feature is built to avoid. PCA can still be used honestly in a same-day, unsupervised way: as a diagnostic for how redundant the five lenses are with each other (how much cross-sectional variance the first principal component explains), and optionally as an alternative, data-driven weighting — with no claim that it outperforms equal-weight, since no forward-return validation is used here by design.

**Decided up front, before any real number is seen: if the PC1-weighted composite and the equal-weighted composite turn out statistically indistinguishable (e.g. Spearman rank correlation near 1.0 across the universe), the results report will say so plainly, and equal-weight remains the shipped default.** This mirrors the grounding above and the "don't reframe after the fact" discipline already used in `docs/ml-stock-scanner-methodology.md`.

## Weighting variants (compared, not assumed)
1. **Equal weight** (default/primary) — `1/n` over whichever of the 5 lenses are scored for that instrument that day.
2. **PC1-derived weight** — the first principal component's loadings of the cross-sectional covariance matrix of the five z-scored lenses, hand-rolled via `np.linalg.eigh` (no scipy/sklearn in this venv — confirmed, same constraint as `ml_scanner/logistic.py`). **Decided up front:** if PC1's loadings are not all the same sign that day (plausible — e.g. technical and valuation can move oppositely), the composite falls back to equal weight for that day with a visible note explaining why, rather than silently letting one lens subtract from the score.
3. **Inverse-variance weight** — `w_i ∝ 1 / var(raw_score_i)` computed on the raw 0-100 scores **before** z-scoring (so it's actually distinct from equal weight, which it would collapse to if computed after standardization).

## Data variants (compared, not assumed)
1. **Full** — all 5 lenses.
2. **Technical + fundamental only** — drops `news_sentiment` and `valuation` (the two sparsest-coverage lenses per `OPTIONAL_COMPONENTS`/`MIN_COMPANY_EVENTS` gating in `research_scoring.py`).
3. **Coverage-adjusted** — drops a lens market-wide for the day if fewer than a stated floor (50%) of that day's researched universe has it scored, rather than relying only on the per-row renormalization that already happens when an individual stock is missing a lens.

## Evaluation criteria, decided before looking at results — explicitly NOT forward returns
1. **Coverage**: what fraction of the master universe (`lab.master_instruments`, capped at 400) has a current (non-stale, within `research_daily.FRESH_HOURS`) brief on a typical day, and what fraction of those have all 5 lenses scored vs partial coverage. Reported plainly even if small.
2. **Lens correlation matrix**: pairwise cross-sectional correlation among the 5 raw lens scores. A redundancy diagnostic — if two lenses move almost identically across the universe, they aren't really contributing 2 independent signals.
3. **PC1 explained-variance ratio**: how much of the cross-sectional spread a single composite axis captures. A diagnostic, not a performance claim.
4. **Equal-vs-PC1 rank correlation**: Spearman correlation between the equal-weight ranking and the PC1-weight ranking. Decided in advance (see above) that a near-1.0 result means equal-weight stays the default and the report says the PCA variant added nothing distinguishable.
5. **Day-over-day rank stability** (accumulates over time, not available at launch): once `ml_screener_ranks` has a few days of history, how much a stock's rank moves day to day under the same weighting — a legitimate quality signal that needs no forward-return label.

## What this is not, stated plainly
- Not a buy signal. Not validated against, and never will be scored against, future price movement as part of this feature's own evaluation — that would make it a predictor, which is the thing being deliberately avoided.
- Not a replacement for `stock_verdict.py`'s evidence-based buy_now/watch/avoid decisions, which remain untouched and are the sole source of actual recommendations in this app.
- A same-day, relative, transparent filter: "this stock looks relatively stronger than today's peer universe on the lenses shown" — nothing about tomorrow.

## Output
New table `ml_screener_ranks` (migration `0088_ml_screener_ranks.py`), one row per user/instrument/day/weighting_version/data_variant, storing the composite score, rank, and the full per-lens breakdown (raw score, z-score, weight used) for transparency. Computed nightly (`app/research/ml_screener/daily_scan.py::run_and_store`, called alongside the existing `multibagger_loader.log_nightly`/`stock_verdict.log_nightly` hooks in `research_daily.py`), and served live via `GET /research/screener`, visible by default in a new Research-page tab (no feature flag gating the UI — same posture as the always-readable Multibagger screen).
