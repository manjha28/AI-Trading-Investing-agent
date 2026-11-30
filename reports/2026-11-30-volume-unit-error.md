# Candle volume unit error, and what to rerun (30 Nov 2026)

Delta candle volume is in **contracts**. Two of my research runs treated it as coins. Earlier research code (battery, literature rounds, slow lab) converts it correctly.

## Multi-day pump short (PR #6): two faults
1. **Slippage:** order size was compared with `volume x price` instead of `volume x contract value x price`. 107 of 138 events are on coins with contracts of 10 or more (cost overstated), 23 have contracts of 1 (right), 8 have 0.1 (understated).
2. **Found while reviewing, a look-ahead in confirmation C4:** it read the funding value of the hour *after* the signal bar (the series is keyed by hour start). It affects the 18 versions that use C4, including 3 of the top 6 and 5 of the top 10 by training result. EPES keys funding correctly; this fault is not in it.

### Rerun plan (not started; needs approval)
- Keep the published report and JSON, renamed `*_superseded`, marked as faulty.
- Change only: USD volume uses contract value; C4 reads funding known at the signal bar's close. Design, rules, seed, splits unchanged.
- The first run did not store per-trade costs or drawdown. Add those columns (recording only), and run **both** the old code and the corrected code with them; the old one must reproduce the published numbers exactly.
- Compare: version ranking, slippage and fees per trade, drawdown, worst trades, splits, and pass/fail. Report the effect of each fix separately.
- About 10 minutes a run. The holdout of this study has already been seen, so this is a correction, not a new test.

## Confirmation lab (still running, not touched)
- Affected: only `daily_usd_volume` in its coverage file, and any grouping of coins by size or liquidity made from it.
- Not affected, from reading the code: signals (volume appears only as ratios or in VWAP, where the unit cancels), costs (fixed bps, by a list of major coins), splits and the pass rule.
- After it finishes: confirm by recomputing that field correctly and regrouping. **No rerun expected.** Its report will carry this note, and the three delisted coins with post-settlement bars.

## Alpha Discovery (at its gate, nothing run)
Its USD 500,000 liquidity floor must use the contract value when implemented.
