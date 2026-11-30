# Extreme Pump Exhaustion Short (EPES): pre-registration

Frozen 2026-11-30 04:50 UTC, before any EPES code or result. RESEARCH_ONLY. No order, scanner, live setting or deploy.
**The backtest does not start until prachi has seen this and the data coverage report and says to run it.**

## Data
- Delta only for the primary result: stored 15m candles (missing ones downloaded), resampled to 30m, 1h, 4h; hourly funding and open interest. Delisted perpetuals included up to settlement. Data to 2026-11-25.
- Open interest is used as served (its unit is checked in the coverage report); the USD value is open interest x close.
- **Unavailable, never estimated:** short liquidations, spot buying pressure and spot volume, taker buy/sell imbalance, order-book history.
- Binance supplementary: only the 22 coins with stored intraday candles, price and volume only, so only the rescaled version can run there. Reported apart; it cannot affect a verdict.

## Pump (hourly, completed bars)
- **P1 (primary):** 24h return >= 50% AND 4h >= 20% AND 1h >= 10% AND volume >= 3x the average of the previous 20 hours.
- Separate registered alternatives, each with the same volume condition: P2 3-hour return >= 30%; P3 6-hour >= 40%; P4 24h price change >= 12 x ATR(14) of the hour before the 24h; P5 24h return above its trailing 30-day 99.5th percentile and >= 30%.
- One event per coin per 7 days. Entry may happen up to 72 hours after the event.

## Exhaustion (entry timeframe: 15m, 30m or 1h; pivot = 2 bars each side, known 2 bars later)
- E1 RSI(14) lower at a higher pivot high. E2 3-bar volume lower at a higher pivot high. E3 a bar within 2% of the event peak with upper wick >= 50% of its range and volume >= 2x the 20-bar average. E4 a high above the prior pivot high that closes back below it. E5 a pivot high within 2% under the previous one, then a close below its low. E6 funding (per 8h) >= its trailing 30-day 90th percentile and >= 0.05%. E7 spot/perp divergence: unavailable.
- Independent groups, one count each: momentum (E1), volume (E2), price rejection (E3, E4, E5), funding (E6). **At least two groups required.**

## Entry (all required)
Pump; two exhaustion groups; a pivot high below the event peak (lower high); a close below the pivot low before it; within 12 bars a retest (high within 1% of that level) that closes below it; score >= 70; no hard no-trade condition. Fill at the next bar's open. One entry per event.

## Score: two versions, fixed, never combined or chosen between
| Component | Points | How earned |
|---|---|---|
| Pump exhaustion | 20 | two of E1, E2, E3: 20; one: 10 |
| OI contraction | 20 | coin OI 10% below its event high: 10; USD OI likewise: 10 |
| Declining short liquidations | 15 | unavailable |
| Failed breakout / lower high | 20 | lower high: 10; E4 or E5: 10 |
| Funding extreme | 10 | E6 now or in the last 24h |
| Spot buying weakness | 10 | unavailable |
| BTC regime | 5 | BTC 24h return <= 0 |

- **Version A, strict, the primary result:** unavailable components score zero; threshold 70 of 100. At most 75 can be earned.
- **Version B, rescaled, sensitivity only:** points x 100/75; threshold 70 (52.5 raw).
- A may produce very few or no trades. That is a result and will be reported as such; the threshold will not be changed.

## Hard no-trade conditions
New event high in the last 6 bars with their volume above the 6 before; OI up 5% or more over 6h while price rose; 24h USD volume under 500,000; stop more than 25% away; a missing price bar in the last 24h, or funding or OI older than 12h.

## Risk, exits, costs
- Stop: lower high + 0.5 x ATR(14). Risk 0.25% or 0.50% of equity. No adding to losers. Stop fills at the worse of stop and open.
- Exits: X1 2R; X2 3R; X3 half at 1.5R, rest 3R; X4 chandelier ATR(22) x 3; X5 trail 2 x ATR(14); X6 close above EMA20; X7 close back above the breakdown level. All end after 7 days.
- Costs: taker 0.05% + 18% GST per side; slippage max(floor, 100 bps x sqrt(order USD / hour USD volume)), floor 10 bps, 30 bps within 6h of the event; actual funding, or -0.1% per 8h against the short where missing; order sized on USD 10,000 equity.
- Versions: 5 pump definitions x 3 timeframes x 7 exits = 105 per score version, 210 in all. The risk size changes equity figures only.

## Squeeze avoidance, judged separately from profit
For every entry, over 7 days of price path regardless of stop: average and maximum adverse excursion; time from entry to the worst point; share rising another 10%, 20%, 30% before falling 1R; also stop-out frequency; share of the peak-to-low fall already gone at entry (late entry); share stopped and later reaching 1R. By liquidity (24h USD volume at entry: under 2m, 2-20m, over 20m).
**Verdict "avoids squeeze exposure" only if** the share facing another 20% before 1R is under 10% AND at most half that of random entries in the same events, with at least 30 entries.

## Validation
- Events split by date 60/20/20; holdout read once, after train and validation. Parameters are not selected from any holdout, including Alpha Discovery's.
- Random comparison: 20 random entry bars per event within the 72h, same stop and exits.
- A version passes only if net mean > 0 in train, validation and holdout with at least 40/15/15 trades, beats random, stays positive without its 3 best trades, no coin above 30% of profit, deflated Sharpe over all 210 above 0.95. Quarterly results stand in for walk-forward (no parameter is fitted). Also reported: by pump size, liquidity, timeframe, bull/bear/sideways and volatility; profit factor, Sharpe, Sortino, drawdown, holding time, funding, fees and slippage.
- Metrics and limits are the same for A and B. Only a Version A pass can support "suitable for paper testing".

## Known limits
Few extreme pumps in under two years; the holdout months were seen in earlier pump studies; delisted coverage is limited to what Delta lists; last price stands in for mark price.

## Amendment v2, 2026-11-30 04:53 UTC (after review, before any code or result)
No threshold, score weight, entry rule or validation requirement is changed. Where this differs from the text above, this applies.

### 1. Open interest, decomposed
- Delta serves open interest in **coins** (verified against its ticker for BTC, SOL, EVAA). Q = coin OI, P = hourly close, U = Q x P.
- For each signal, relative to the hour of U's high since 24h before the event: ln(U/U0) = ln(Q/Q0) + ln(P/P0). Reported separately per trade: coin OI change, USD OI change, and the price contribution ln(P/P0).
- Scoring: the first 10 points stay "coin OI at least 10% below its event high". The 10 points for USD OI at least 10% below its high are awarded **only when the coin condition is also met**. A fall in USD OI caused by price alone earns nothing. The component's weight stays 20; the USD points confirm and are not independent evidence.
- The 6-hour "OI up 5% or more" no-trade condition uses coin OI.

### 2. Random benchmark, clustered by event
- The 20 random entries of one pump event are one cluster, not 20 observations. Each event's random entries are averaged to one number; the strategy is compared with its own event's number (paired difference, one per event).
- Uncertainty: cluster bootstrap, resampling whole events, 10,000 draws; a 90% interval and one-sided p are reported. As a sensitivity, events on the same calendar day (UTC) are resampled together, since pumps cluster in time.
- "Beats random" in the pass rule keeps its meaning (the mean paired difference is above zero in train and validation); the interval is reported beside it. The random share in the squeeze verdict is the mean of per-event shares.

### 3. P4, exact formula
P4 holds at hour t when (C[t] - C[t-24]) / ATR14[t-24] >= 12, and the same relative-volume condition holds. C is the hourly close. ATR14[t-24] is the simple mean of the true range of the 14 hourly bars ending at t-24, in price units: TR = max(H - L, |H - previous C|, |L - previous C|). It is the absolute ATR, not ATR divided by price, and only upward moves count.

### 4. Adverse moves
For every entry, the share of shorts that see price rise at least 10%, 20%, 30% and 50% above entry, both (a) at any time in the 7-day window and (b) before first falling 1R. Reported with MAE (average and maximum) and time to MAE, by liquidity group, for the strategy and for random entries. The squeeze verdict still uses the 20% measure.
