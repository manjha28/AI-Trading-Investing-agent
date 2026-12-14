# Confirmation lab: additive pre-registration

Written 2026-11-30 03:49 UTC, before any run of the original or the extended grid. Research only: nothing places orders.

## Baseline (unchanged)
`backend/app/delta_lab/confirmation_lab.py` as committed: 5 setups, 12 filters (F0, C1-C8, S3-S5), 6 exits, costs, splits, regime and pass rule.
The baseline results are the subset of the one combined run that uses only those filters and exits. No new composite includes the new filters.

## Disclosed before running
- The three setups were chosen after earlier research on overlapping Delta history (including part of the holdout period), so the holdout is not fully unseen.
- Fix 1 (look-ahead, new timeframes only): `liquidity_sweep.prepare` maps every timeframe other than 1h/30m to a 1h trend filter. On 4h and 1d bars that would use a close not yet known. Used instead: 15m->1h, 30m->4h, 1h->4h, 4h->1d, 1d->7d.
- Not changed, but noted: the random-filter null draws raw events while the observed set is de-duplicated (one position per coin and side).

## Data
- Delta candles stored on the VM (`/opt/nexus/data/market/delta/<SYMBOL>/15m.csv.gz`). 30m, 1h, 4h, 1d are resampled from 15m; a higher bar is kept only when all its 15m bars exist. Nothing is filled in. 5m is not tested.
- Include a coin if its 15m history spans at least 365 days. Drop it for large gaps: more than 1% of bars missing, or any gap longer than 1 day. Both lists are reported.
- Timeframes: 15m, 30m, 1h, 4h, 1d. Setups needing more history than exists (for example R3's 1440-bar rank on 1d) simply produce no events.
- Funding (C9) is left out: funding history is stored for only about 10 of the coins. Order-book and open-interest history do not exist.

## New filters (all use bars up to and including the signal bar; s = +1 long, -1 short)
- C10 ADX/DMI, Wilder 14: ADX > 20 and (+DI - -DI) has the sign of s.
- C11 Stochastic RSI 14,14,3,3: long = %K crosses above %D on this bar with the previous %K < 20; short = crosses below with previous %K > 80.
- C12 Bollinger squeeze, 20 bars, 2 sd: width/middle was below its trailing 100-bar 20th percentile on at least one of the previous 5 bars, and this close is beyond the band in direction s.
- C13 Keltner EMA20 +/- 1.5 ATR20: close above the upper (long) / below the lower (short).
- C14 CMF 20: sign s and moved in direction s since the previous bar.
- C15 OBV divergence: long = lowest low of the last 5 bars is below that of the 20 bars before, while the lowest OBV of the last 5 is above that of the 20 before. Short mirrors with highs.
- C16 Supertrend ATR 10 x 3: direction equals s and flipped to s within the last 3 bars.
- C17 Relative volume >= 1.5x the 20-bar average. **Identical to C3 by definition**; kept as listed and reported as redundant.
- C18 ATR(14)/price percentile over 100 bars: breakout setup (R3) passes when <= 0.5 (quiet before the break); reversal setups (sweeps, pump failure) pass when >= 0.5.

## Custom indicators (filters only)
- A Sweep strength (sweep setups only), 0-100 = 100 x mean of: min(|extreme - level|/ATR, 1); min(sweep volume ratio/3, 1); rejection wick share of the signal bar; min(close distance back inside the level/ATR, 1). Passes at >= 50. Overlaps C3 and C7.
- B Failed-breakout strength (sweep setups only), 0-100 = 100 x mean of: min(|extreme - level|/ATR, 1); speed of return 1/(bars in a row ending at the signal bar that traded beyond the level, at least 1); min(sweep volume ratio/3, 1); wick share; min(|close - extreme|/ATR, 1). Passes at >= 50. Overlaps A.
- C Compression score, 0-100 = 100 x mean of (1 - Bollinger-width percentile over 100), (1 - ATR percentile over 100), (1 - percentile over 100 of mean 5-bar range / mean 50-bar range). Passes at >= 60.
- D Volume-adjusted displacement: over the last 12 bars, the largest -s x (close - close 3 bars earlier)/ATR x min(volume/20-bar average, 5) is >= 6, and this bar closed in direction s. The pump setups already require a volume spike.
- E Market-relative momentum: coin return minus BTC return over 20 and over 50 bars both have the sign of s. Never true for BTC.

## New exits (original initial stop; stop first on any bar; a stop moved on a bar applies from the next; a gapped stop fills at the open; all capped at 72 bars)
- E7 Chandelier: stop = highest high (long) / lowest low since entry -/+ 3 x ATR(22) at the signal bar, never loosened.
- E8: at 1R move the stop to entry, then trail 2 x ATR(14 at the signal bar).
- E9: 33% at 1R (stop to entry), 33% at 2R, trail the last 34% by 2 x ATR after 2R. Targets fill at the target price.
Costs are the baseline's for every exit.

## Pass rule
The baseline rule, unchanged, for every version. Then, for a version to be proposed (paper only): deflated Sharpe > 0.95 computed over every version tried, random-filter p < 0.05 (a version with no filter has no such p and cannot qualify on it), positive after removing its 3 best trades, and no single coin providing more than 25% of total net profit.
Reported: number of versions tried and survivors at each stage; medians by timeframe, setup, side, regime, filter, exit and coin liquidity group (majors BTC/ETH/SOL/XRP/BNB, then terciles of median daily dollar volume).
One run. No thresholds, filters or combinations are added or changed after seeing results.

## Amendment before any result existed
The first run stopped before producing any event: Bitcoin was dropped for gaps that lie only in Dec 2023 to Mar 2024. Only data from 2024-12-01 (the baseline's train start) is used, for coverage checks and for events.
