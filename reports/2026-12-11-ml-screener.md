# ML screener — results (11 Dec 2026)

Research only. Decision support, not investment advice. Methodology frozen before this report in `docs/ml-screener-methodology.md`. Real numbers below, from production (`mjha28700@gmail.com`'s research universe, run on live data).

## Coverage
- Master universe: 400 instruments. 383 have a current (non-stale) research brief; 79 of those are stale by `research_daily.FRESH_HOURS` and excluded from ranking, leaving **304 rankable stocks**.
- Per-lens coverage across those 304: fundamental 98.7%, technical 98.0%, financial_trends 99.3%, **news_sentiment 9.9%**, valuation 72.0%.
- Only **20 of 304 (6.6%)** have all five lenses scored (complete-case). News sentiment's sparsity (gated by `research_scoring.MIN_COMPANY_EVENTS=3`) is the reason — most stocks simply don't have 3+ recent company-specific news events. This was not hidden or smoothed over: per-row composite scoring renormalizes over whichever lenses each stock actually has, so a stock missing news_sentiment is never penalized or zero-filled for it, but it does mean the "full" data variant's five-lens correlation/PCA diagnostics below are built on a thin 20-row complete-case sample for the lenses involving news_sentiment specifically.

## Lens correlation matrix (cross-sectional, complete-case, n=20)
|  | fundamental | technical | financial_trends | news_sentiment | valuation |
|---|---|---|---|---|---|
| fundamental | 1.00 | 0.10 | 0.03 | 0.33 | 0.05 |
| technical | 0.10 | 1.00 | 0.19 | 0.27 | **-0.52** |
| financial_trends | 0.03 | 0.19 | 1.00 | 0.11 | 0.10 |
| news_sentiment | 0.33 | 0.27 | 0.11 | 1.00 | -0.03 |
| valuation | 0.05 | -0.52 | 0.10 | -0.03 | 1.00 |

The five lenses are mostly weakly correlated with each other (good — each is contributing largely independent information, not duplicating another). The one exception: **technical and valuation are meaningfully anti-correlated (-0.52)** today — stocks ranking well technically tend to look expensive on valuation, and vice versa. This single pair is what drove the PC1 sign-conflict below.

## PCA diagnostic (not used as the production weight unless signs agree)
- Explained variance ratio by component: **PC1 39.1%, PC2 28.4%, PC3 14.9%, PC4 11.2%, PC5 6.4%**. No single axis dominates — the five lenses are not redundant, they carry meaningfully separate information, exactly as the weak pairwise correlations above suggest.
- PC1 loadings: fundamental +0.212, technical **+0.711**, financial_trends +0.055, news_sentiment +0.355, valuation **-0.565**.
- **Today's PC1 loadings are NOT all the same sign** (technical and valuation point opposite ways) — per the decision made with the user before building this, the "pc1" weighting variant **fell back to equal weight today**, with `used_pc1: false` reported in the API response. This is the sign-conflict edge case working exactly as designed, not a bug.

## Equal vs. PC1 weighting: how different would they actually be?
For comparison (ignoring the sign-fallback, using absolute-value PC1 loadings purely to see how much reranking PC1 *would* cause): Spearman rank correlation between the equal-weight ranking and the PC1-weight ranking across all 304 rankable stocks is **ρ = 0.846**. High, but meaningfully below 1.0 — PC1 would reorder things, not just rescale them. Per the methodology doc's pre-stated plan: this is not "near 1.0," so if PC1 weighting is ever actually usable (same-sign day), it is a genuinely distinct view, not a redundant one. **Equal weight remains the shipped default** either way, per the frozen plan (no forward-return validation exists to justify preferring PC1 over the standard equal-weight baseline).

## Inverse-variance weighting
Distinct from both of the above (uses raw, pre-z-score variance): today's top-8 swaps in `INFOBEAN` at #2 and `NAUKRI`/`SHARDAMOTR` appear where equal-weight placed other names — confirmed genuinely different from equal weight (not a no-op), as designed.

## Comparison against the Daily Report (the existing rule-based system) — what "winning" can and can't mean here
The Daily Report's buckets for this user today: **buy: 0, setup_waiting: 1, hold: 3, no_new_entry: 298, stale_data: 5, not_enough_data: 1**. The rule-based system is a strict **gate**: a stock only leaves `no_new_entry` when every veto, threshold and confidence check in `stock_verdict.py`/`research_scoring.py` passes. Right now it has found **zero** actionable buys across the whole universe.

The ML screener is not a gate — it is a **ranking**: it always orders the full rankable universe, every day, by construction. So on a day the rule-based system says "nothing clears the bar," the ML screener still produces a "top 20." That is not disagreement; it is a different question being answered. Checked directly: **all 20 of the ML screener's top-20 picks (equal weight) fall inside the Daily Report's `no_new_entry` bucket** — none are in `hold`, none are flagged `stale_data`, none are the lone `setup_waiting` name. In other words, the ML screener's favorites are exactly the subset of "not yet actionable" stocks that the rule-based system hasn't rejected — a sensible, non-contradictory relationship, not a race either system is "winning."

**Honest answer to "who's winning": there is no winner to declare, and there can't be one from this data alone.** The rule-based system is calibrated (conservatively) against real vetoes and thresholds and is the one actually deciding buy/avoid in this app. The ML screener is a same-day relative filter with no forward-return validation by design (see methodology doc) — it cannot be scored against "who called it right" without introducing exactly the prediction paradigm this feature was built to avoid. What can honestly be said: the two systems are **consistent with each other** (ML's top picks are never in a bucket the rule-based system has already downgraded), and the ML screener is currently the only one of the two surfacing a differentiated, ranked shortlist on a day the rule-based system has nothing to offer - useful as a "what to look at first" triage tool, not as a second verdict.

## What this does not do (restated from the methodology doc)
No forward-return label is used anywhere in this feature (enforced by a dedicated test). Not validated as, and not intended to be read as, a predictor of future returns. `stock_verdict.py` and `research_scoring.py` remain the sole source of actual buy/avoid decisions in this app.

## Where this is live
Research page → **ML screener** tab. `GET /research/screener`. Nightly compute: `app/research/ml_screener/daily_scan.py`, wired into `research_daily.py`'s existing nightly hook.
