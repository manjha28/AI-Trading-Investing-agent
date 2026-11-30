# 5 EMA short: final edge diagnostic, rules fixed before running (30 Nov 2026)

Frozen strategy: BTCUSD 5m, candle entirely below EMA(5, close); short on a break of its low in the next candle; stop 0.05% above its high; 5R and 6R; one position. Gross only (no fees, slippage, funding). Same periods as before. **All periods have been seen before; none is a holdout.**

## Random benchmark (1,000 simulations per target)
Short at the open of a 1-minute bar drawn from the same calendar month, within 30 minutes of the same time of day as an actual trade, with that trade's stop distance; same target, stop-first rule, 2,000-candle cap and one position at a time (an overlapping draw is redrawn). Second benchmark: same UTC day, random time.

## Verdict rule (applied to each target; both must agree for A or C)
- **A (evidence of a gross edge):** all-period one-sided p < 0.01 on gross bps against the primary benchmark; every period at or above its 90th percentile; every period still positive without its best 1% of winning trades.
- **C (no evidence):** all-period result below the 80th percentile of the primary benchmark.
- **B (weak or inconclusive):** anything else.
The 0.01 level allows for the many exit and stop variants already tried.
