# Last week's strategies, re-run with limit-order costs

Research only. Decision support, not investment advice. **All results are hypothetical.** No order was placed, nothing deployed, no live setting changed.

Result tables and figures computed from broker (Dhan) data are retained privately and are not published here. Supporting datasets are private too, so these results cannot be reproduced from the repository alone. Some scripts named here (under `backend/app/delta_lab/`) are not yet in the repository.

**Queue warning.** Every fill here assumes that a trade strictly through the limit fills us, with no queue position and no partial fills. No row passes even with that generous assumption. Passing in scenario A only, so resting entirely on free at-limit fills: R3 breakout (frozen): breadth, 20 coins, whole period (A 22.6, B 20.9 bps with a B interval of -1.1 to 43.7, 3492 fills; deflated Sharpe 0.000).

## Summary

196 rows on the final-check period, **0 PASS**. Crypto (128 rows): 1 A only, 35 cost-to-cost, 92 FAIL. India (68 rows): 11 cost-to-cost, 57 FAIL.

A only (passes without slippage, not with it): R3 breakout (frozen): breadth, 20 coins, whole period.

## What was and was not re-run

**Re-run:** 5 EMA exit variants and entry/pullback variants; trend + rejection; lower-high + volume; R3 frozen (BTC+ETH and the breadth set); funding extremes (family F3); VWAP band fade (Smith script, mean and 5-bar exits); pump ride; dump / short-after-failure; the 26 Nov equity day-trade set; the index option scalp (3 variants and its expiry-day slice); the spot-driven model (its chosen candidate); literature B1, B2, B3, B5, C1 (straddle), C2.

**NOT re-run**, so no claim is made about them:
- The 26 Nov trend-filter / 5 EMA / VWAP-band study (446 variants), including its pooled limit-entry versions that looked positive on newly listed coins.
- The AlgoTest-script and two-order 5 EMA comparison; the 17 R3 variations; the Delta-data repeats; the intraday 15m/30m pump and absorption rules; the Smith 'ratchet' exit.
- Straddle-selling family (`short_straddle.py`): not re-run under this model. Its own results are in `reports/2026-11-26-short-straddle.md`.
- Literature A1 and A3 (daily/weekly rebalancing of a large coin universe, no intraday bars on disk), A2 (option selling), C1 debit spreads, C3's forecast filter, A4/B4 (never run).
- The Nexus swing/positional page, as instructed.

Also: the R3 breadth row covers its whole period (the original treated every one of those coins as out of sample). B1's `previous` is the version that ignored the stop in the entry bar. Where Delta does not list a coin, its tick size is estimated from its price.

## Funding limitations (found 30 Nov, not corrected)

- **Dump short:** funding is applied only at 00:00, 08:00 and 16:00 UTC. In that study's universe of 183 contracts, 140 now settle every 4 hours and 3 every hour, so many settlements are missed. The `previous` column also treats every contract as 8-hourly. The direction and size of the effect were not computed.
- **VWAP band fade:** no funding is charged at all. Holds are short, but the effect was not computed. All 18 of its rows already FAIL.
- Intervals are the contracts' current ones; historical changes were not checked.

## Execution model (`app/equity_lab/limit_exec.py`)

- Entry limit at the signal price (last trade stands in for bid/ask: there is no order-book history). One attempt per bar; re-priced one tick beyond the current price; 4 re-prices, then missed.
- A fill needs a trade STRICTLY through the limit. Targets rest as limits. Time and rule exits are limits chased every bar until filled.
- Stops: **primary (a)** a limit at the stop price from the bar after it is touched, then chased (a gap grows the loss). **(b)** stop-market at the stop (taker fee in crypto), shown beside it.
- **Net is measured from the actual fill**, as a fraction of the signal price. `drift` is what the fill gave away (or gained) against the signal price. I read the brief's 'from the signal price' as 'so that waiting is charged'.
- Stop and target levels are those the signal set. Strategies whose own entry is a resting limit (5 EMA pullback) keep it, with no re-pricing.
- Where the original exit is a bar-close rule or a trailing stop that could not be rebuilt, its exit TIME is reused and a limit placed then (5 EMA trailing, lower-high rules).
- Breakout (stop-entry) strategies cannot use a stop order here: the limit goes in at the level AFTER price has traded through it, so it fills mostly on pullbacks. This changes those strategies materially.
- Option minutes with no print are estimated from the index (Black-Scholes at the last implied volatility), as before: fills against estimated bars are weaker evidence.

Bar resolution used: 5 EMA: 1m (BTC, ETH 30s from Sep 2025); trend + rejection: 1m (BTC, ETH 30s from Sep 2025); lower high: 1m (BTC, ETH 30s from Sep 2025); R3: 1m (BTC, ETH 30s from Sep 2025); funding: 1m; VWAP: 1m; pump ride: DAILY; dump short: 15m; equity day: 5m; index option: 1m; spot-driven: 1m; literature B1: 5m; literature: 1m. Pump ride on daily bars is a very coarse stand-in for a 30-second rule.

## Costs

- India equity intraday (`transaction_costs`, dhan_nse_intraday_2026_11): {'brokerage_flat': Decimal('20'), 'brokerage_pct': Decimal('0.03'), 'stt_sell_pct': Decimal('0.025'), 'stt_buy_pct': Decimal('0'), 'sebi_pct': Decimal('0.0001'), 'stamp_buy_pct': Decimal('0.003'), 'ipft_pct': Decimal('1E-7'), 'gst_pct': Decimal('18'), 'dp_flat': Decimal('0'), 'auto_square_off_flat': Decimal('0'), 'call_and_trade_flat': Decimal('0'), 'exchange_txn_pct': Decimal('0.0030699')}. Applied: brokerage min(Rs 20, 0.03%) an order, STT 0.025% sell, exchange 0.0030699%, SEBI 0.0001%, stamp 0.003% buy, GST 18%, order size Rs 50,000.
- India index options (current): {'brokerage': 20.0, 'stt_sell': 0.0015, 'exchange': 0.0003503, 'sebi': 1e-06, 'stamp_buy': 3e-05, 'gst': 0.18} (older dates use the rate of the day).
- India index futures proxy: brokerage Rs 20 an order, STT on sells 0.0125% to Sep 2024, 0.02% to Mar 2026, 0.05% after; exchange 0.00225% a side; stamp 0.002% buy; GST 18%. As recalled, not re-verified.
- Crypto: maker 0.02% a side (taker 0.05% only for the stop-market version) plus 18% GST, plus funding where a funding history exists.
- **Scenario A:** charges only. **B:** plus Rs 0.50 a unit (India) or one tick (crypto) on each side. **B-bps:** plus Rs 0.50 / Reliance's price that day, on each side, for every instrument (crypto too).
- The Reliance price used for the B-bps conversion is broker data and is not published.
- **Read B with care:** a flat Rs 0.50 is huge on low-priced shares and cheap options. On cheap shares it dominates the result.

## Sensitivity: the 5 best rows, with extra adverse selection per filled trade

Ranked by scenario B mean relative to its uncertainty, at least 100 fills. For option rows, '1 bps' is 0.01% of premium.

| strategy | variant | unit | B | verdict | DSR | +0.5 bps | +1.0 bps | +2.0 bps |
|---|---|---|---|---|---|---|---|---|
| R3 breakout (frozen) | breadth, 20 coins, whole period | bps | 20.85 | A only | 0.000 | 20.35 (-1.60 to 43.25) | 19.85 (-2.10 to 42.75) | 18.85 (-3.10 to 41.75) |
| R3 breakout (frozen) | BTC + ETH | bps | 27.21 | COST-TO-COST | 0.000 | 26.71 (-5.32 to 59.67) | 26.21 (-5.82 to 59.17) | 25.21 (-6.82 to 58.17) |
| funding extremes (F3) | pct=5|atr=3|hold=8h | bps | 13.22 | COST-TO-COST | 0.000 | 12.72 (-9.00 to 36.49) | 12.22 (-9.50 to 35.99) | 11.22 (-10.50 to 34.99) |
| funding extremes (F3) | pct=5|atr=2|hold=8h | bps | 10.77 | COST-TO-COST | 0.000 | 10.27 (-10.64 to 32.42) | 9.77 (-11.14 to 31.92) | 8.77 (-12.14 to 30.92) |
| funding extremes (F3) | pct=5|atr=2|hold=24h | bps | 18.62 | COST-TO-COST | 0.000 | 18.12 (-17.16 to 57.68) | 17.62 (-17.66 to 57.18) | 16.62 (-18.66 to 56.18) |

Variants in this re-run: 196. Running total 34,020; DSR (deflated Sharpe) uses it.

## Results by strategy (final-check period only)

`previous` = net per trade under the old cost model on the same period. A, B, B-bps = net per filled trade. `stop-mkt` = B with stop version (b). `fills by attempt` = % of signals filled on try 1/2/3/4/5.

### dump short  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| none, base | 85.69 | -74.76 | -80.46 | -203.47 to 43.60 | -82.61 | 24.82 | 19.4 | 0.78 | -3507.8 | -15231 | COST-TO-COST |
| none, trail | 39.61 | -89.00 | -94.70 | -201.82 to 13.25 | -96.85 | 13.45 | 22.3 | 0.70 | -3507.8 | -18127 | COST-TO-COST |
| mid, base | -45.08 | -240.09 | -247.14 | -469.80 to -29.78 | -247.91 | -186.24 | 50.5 | 0.63 | -4866.8 | -26574 | FAIL |
| mid, trail | 15.71 | -130.40 | -137.45 | -298.52 to 22.22 | -138.22 | -39.33 | 43.4 | 0.66 | -3566.3 | -15830 | COST-TO-COST |
| lower_high, base | 152.34 | -114.85 | -120.60 | -308.15 to 80.36 | -122.69 | -69.37 | 42.7 | 0.81 | -6294.5 | -29454 | COST-TO-COST |
| lower_high, trail | 75.04 | -81.03 | -86.77 | -213.56 to 48.90 | -88.87 | -29.74 | 39.9 | 0.78 | -3236.9 | -19075 | COST-TO-COST |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| none, base | 175 | 175 | 100.0 | 94/5/1/1/0 | 1.1 | 18.5 | 0.0 | — | — |
| none, trail | 175 | 175 | 100.0 | 94/5/1/1/0 | 1.1 | 18.5 | 0.0 | — | — |
| mid, base | 99 | 99 | 100.0 | 93/5/1/1/0 | 1.5 | 9.4 | 0.0 | — | — |
| mid, trail | 99 | 99 | 100.0 | 93/5/1/1/0 | 1.5 | 9.4 | 0.0 | — | — |
| lower_high, base | 178 | 178 | 100.0 | 92/6/1/0/1 | 1.8 | 23.8 | 0.0 | — | — |
| lower_high, trail | 178 | 178 | 100.0 | 92/6/1/0/1 | 1.8 | 23.8 | 0.0 | — | — |

### 5 EMA exits 5m  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| fixed_1R | -14.10 | -8.01 | -8.87 | -9.58 to -8.15 | -15.56 | -8.44 | 42.6 | 0.58 | -535.4 | -163866 | FAIL |
| fixed_1.5R | -14.07 | -8.01 | -8.86 | -9.78 to -7.96 | -15.55 | -8.34 | 37.2 | 0.64 | -540.0 | -163741 | FAIL |
| fixed_2R | -14.15 | -8.19 | -9.04 | -10.12 to -7.94 | -15.73 | -8.47 | 32.9 | 0.66 | -540.0 | -166979 | FAIL |
| fixed_3R | -14.22 | -8.42 | -9.27 | -10.50 to -8.01 | -15.97 | -8.58 | 27.5 | 0.67 | -540.0 | -170643 | FAIL |
| level_swing | -14.62 | -8.95 | -9.80 | -11.02 to -8.49 | -16.49 | -9.11 | 24.9 | 0.66 | -540.0 | -169745 | FAIL |
| level_prev_day | -15.07 | -9.48 | -10.33 | -11.85 to -8.81 | -17.02 | -9.53 | 21.3 | 0.66 | -540.0 | -162542 | FAIL |
| level_vwap | -14.55 | -8.64 | -9.49 | -10.75 to -8.21 | -16.19 | -8.80 | 27.3 | 0.66 | -540.0 | -169272 | FAIL |
| level_round | -14.55 | -8.70 | -9.57 | -10.80 to -8.32 | -16.24 | -8.88 | 27.3 | 0.66 | -540.0 | -167360 | FAIL |
| level_nearest | -14.56 | -8.72 | -9.57 | -10.70 to -8.43 | -16.26 | -8.98 | 31.0 | 0.64 | -540.0 | -172426 | FAIL |
| partial_1R_trail | -15.37 | -4.86 | -5.71 | -6.10 to -5.32 | -12.40 | -5.64 | 28.5 | 0.51 | -225.9 | -104884 | FAIL |
| partial_level_trail | -15.53 | -4.58 | -5.43 | -5.86 to -5.01 | -12.12 | -5.36 | 26.9 | 0.55 | -225.9 | -99717 | FAIL |
| trail_atr_1.5 | -15.06 | -1.79 | -2.64 | -3.54 to -1.68 | -9.34 | -2.57 | 27.3 | 0.85 | -421.3 | -51024 | FAIL |
| trail_prior_candle | -15.59 | -4.36 | -5.22 | -5.69 to -4.75 | -11.91 | -5.14 | 26.0 | 0.57 | -225.9 | -95751 | FAIL |
| time_6 | -15.59 | -8.99 | -9.84 | -10.53 to -9.16 | -16.54 | -9.51 | 30.1 | 0.50 | -334.4 | -179876 | FAIL |
| time_12 | -14.93 | -8.70 | -9.55 | -10.53 to -8.54 | -16.24 | -9.06 | 28.0 | 0.59 | -532.0 | -171013 | FAIL |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| fixed_1R | 18669 | 18482 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 41.2 | 0.01 |
| fixed_1.5R | 18665 | 18478 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 46.0 | 0.67 |
| fixed_2R | 18661 | 18474 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 43.9 | -0.44 |
| fixed_3R | 18596 | 18410 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 39.2 | 1.19 |
| level_swing | 17505 | 17326 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 32.4 | 1.35 |
| level_prev_day | 15893 | 15738 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 21.3 | 1.47 |
| level_vwap | 18021 | 17839 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 37.9 | 1.12 |
| level_round | 17661 | 17492 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 24.9 | -2.09 |
| level_nearest | 18193 | 18010 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 38.8 | -1.75 |
| partial_1R_trail | 18545 | 18359 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 33.9 | -0.65 |
| partial_level_trail | 18545 | 18359 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 37.1 | -0.10 |
| trail_atr_1.5 | 18043 | 17859 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 31.0 | 1.39 |
| trail_prior_candle | 18545 | 18359 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 35.5 | -0.20 |
| time_6 | 18457 | 18271 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 34.9 | -2.65 |
| time_12 | 18096 | 17912 | 99.0 | 81/12/4/1/1 | 0.2 | 1.5 | 1.0 | 32.6 | -1.17 |

### 5 EMA exits 15m  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| fixed_1R | -13.34 | -7.35 | -8.19 | -10.44 to -5.95 | -14.92 | -7.46 | 47.8 | 0.75 | -628.0 | -50640 | FAIL |
| fixed_1.5R | -13.13 | -7.45 | -8.29 | -10.93 to -5.56 | -15.02 | -7.40 | 39.9 | 0.78 | -628.0 | -52017 | FAIL |
| fixed_2R | -13.16 | -7.60 | -8.44 | -11.42 to -5.43 | -15.17 | -7.38 | 34.9 | 0.79 | -628.0 | -53968 | FAIL |
| fixed_3R | -13.08 | -7.88 | -8.71 | -12.24 to -5.18 | -15.45 | -7.42 | 28.6 | 0.80 | -628.0 | -57472 | FAIL |
| level_swing | -14.85 | -10.16 | -11.00 | -14.44 to -7.41 | -17.73 | -9.78 | 25.4 | 0.76 | -628.0 | -66650 | FAIL |
| level_prev_day | -14.16 | -10.70 | -11.55 | -15.54 to -7.37 | -18.27 | -10.12 | 22.3 | 0.75 | -628.0 | -65510 | FAIL |
| level_vwap | -12.56 | -7.29 | -8.13 | -11.41 to -4.81 | -14.86 | -6.89 | 30.1 | 0.81 | -628.0 | -52832 | FAIL |
| level_round | -13.28 | -8.46 | -9.31 | -12.78 to -5.91 | -16.03 | -8.08 | 29.6 | 0.79 | -628.0 | -58847 | FAIL |
| level_nearest | -13.67 | -8.47 | -9.32 | -12.25 to -6.29 | -16.04 | -8.32 | 34.1 | 0.77 | -628.0 | -58120 | FAIL |
| partial_1R_trail | -14.68 | -2.63 | -3.48 | -4.71 to -2.16 | -10.20 | -3.41 | 34.8 | 0.78 | -250.2 | -22423 | FAIL |
| partial_level_trail | -14.91 | -2.38 | -3.23 | -4.56 to -1.81 | -9.95 | -3.16 | 31.6 | 0.81 | -250.2 | -21555 | FAIL |
| trail_atr_1.5 | -13.75 | 1.30 | 0.46 | -1.97 to 2.91 | -6.27 | 0.53 | 29.2 | 1.02 | -328.8 | -13587 | COST-TO-COST |
| trail_prior_candle | -15.13 | -2.16 | -3.01 | -4.46 to -1.47 | -9.73 | -2.94 | 30.7 | 0.82 | -250.2 | -21178 | FAIL |
| time_6 | -14.07 | -7.53 | -8.37 | -10.28 to -6.33 | -15.10 | -7.87 | 33.2 | 0.71 | -415.6 | -53032 | FAIL |
| time_12 | -14.41 | -8.33 | -9.18 | -11.63 to -6.64 | -15.90 | -8.44 | 29.6 | 0.74 | -628.0 | -54698 | FAIL |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| fixed_1R | 5947 | 5890 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 56.1 | 1.85 |
| fixed_1.5R | 5947 | 5890 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 45.6 | 1.56 |
| fixed_2R | 5947 | 5890 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 35.1 | 0.60 |
| fixed_3R | 5932 | 5875 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 26.3 | -4.12 |
| level_swing | 5597 | 5541 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 19.6 | -6.20 |
| level_prev_day | 5205 | 5155 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 14.0 | -7.22 |
| level_vwap | 5838 | 5781 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 22.8 | -5.22 |
| level_round | 5791 | 5736 | 99.1 | 82/11/4/1/1 | 0.2 | 1.5 | 0.9 | 27.3 | -2.35 |
| level_nearest | 5864 | 5807 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 31.6 | -1.35 |
| partial_1R_trail | 5896 | 5839 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 36.8 | 2.24 |
| partial_level_trail | 5896 | 5839 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 31.6 | 2.62 |
| trail_atr_1.5 | 5724 | 5669 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 20.0 | -2.28 |
| trail_prior_candle | 5896 | 5839 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 29.8 | 1.55 |
| time_6 | 5869 | 5812 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 36.8 | -0.29 |
| time_12 | 5765 | 5710 | 99.0 | 82/11/4/1/1 | 0.2 | 1.5 | 1.0 | 20.0 | -3.28 |

### 5 EMA entry 5m  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| close, wait=0, target=3R | -14.14 | -8.66 | -9.51 | -10.52 to -8.50 | -16.20 | -8.86 | 26.1 | 0.63 | -532.0 | -178928 | FAIL |
| alert_low, wait=3, target=3R | -9.71 | -8.41 | -9.24 | -10.28 to -8.26 | -15.95 | -8.74 | 23.6 | 0.58 | -324.8 | -86157 | FAIL |
| alert_low, wait=3, target=fixed | -9.36 | -8.33 | -9.17 | -10.35 to -8.01 | -15.88 | -8.56 | 18.7 | 0.61 | -324.8 | -82966 | FAIL |
| alert_low, wait=6, target=3R | -9.47 | -8.41 | -9.26 | -10.29 to -8.30 | -15.96 | -8.74 | 23.6 | 0.58 | -324.8 | -95888 | FAIL |
| alert_low, wait=6, target=fixed | -9.20 | -8.46 | -9.31 | -10.48 to -8.16 | -16.01 | -8.64 | 18.4 | 0.61 | -324.8 | -92844 | FAIL |
| half, wait=3, target=3R | -8.29 | -8.11 | -8.95 | -9.40 to -8.48 | -15.65 | -8.56 | 21.9 | 0.40 | -251.7 | -108984 | FAIL |
| half, wait=3, target=fixed | -9.03 | -8.61 | -9.46 | -10.12 to -8.79 | -16.15 | -9.00 | 12.0 | 0.44 | -251.7 | -111020 | FAIL |
| half, wait=6, target=3R | -8.21 | -8.20 | -9.05 | -9.46 to -8.62 | -15.74 | -8.64 | 21.9 | 0.40 | -259.5 | -130171 | FAIL |
| half, wait=6, target=fixed | -8.97 | -8.73 | -9.59 | -10.21 to -8.93 | -16.27 | -9.07 | 11.8 | 0.45 | -259.5 | -131634 | FAIL |
| ema, wait=3, target=3R | -10.31 | -7.81 | -8.67 | -9.94 to -7.43 | -15.36 | -8.25 | 25.7 | 0.66 | -364.6 | -68035 | FAIL |
| ema, wait=3, target=fixed | -10.68 | -8.10 | -8.96 | -10.34 to -7.59 | -15.64 | -8.43 | 22.4 | 0.66 | -364.6 | -68175 | FAIL |
| ema, wait=6, target=3R | -10.06 | -7.61 | -8.48 | -9.73 to -7.27 | -15.15 | -8.00 | 25.9 | 0.67 | -364.6 | -70767 | FAIL |
| ema, wait=6, target=fixed | -10.08 | -7.93 | -8.79 | -10.14 to -7.41 | -15.47 | -8.20 | 22.3 | 0.67 | -364.6 | -71079 | FAIL |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| close, wait=0, target=3R | 19006 | 18775 | 98.8 | 80/12/4/1/1 | 0.2 | 1.5 | 1.2 | 36.8 | 0.93 |
| alert_low, wait=3, target=3R | 13845 | 9315 | 67.3 | 67/0/0/0/0 | 3.2 | 0.0 | 32.7 | 74.6 | 26.92 |
| alert_low, wait=3, target=fixed | 13440 | 9044 | 67.3 | 67/0/0/0/0 | 3.1 | 0.0 | 32.7 | 49.2 | 28.78 |
| alert_low, wait=6, target=3R | 13627 | 10331 | 75.8 | 76/0/0/0/0 | 5.1 | 0.0 | 24.2 | 84.5 | 35.81 |
| alert_low, wait=6, target=fixed | 13144 | 9962 | 75.8 | 76/0/0/0/0 | 5.1 | 0.0 | 24.2 | 59.9 | 42.12 |
| half, wait=3, target=3R | 21959 | 12176 | 55.4 | 55/0/0/0/0 | 4.0 | 0.0 | 44.6 | 88.9 | 22.33 |
| half, wait=3, target=fixed | 21193 | 11738 | 55.4 | 55/0/0/0/0 | 4.0 | 0.0 | 44.6 | 48.5 | 30.79 |
| half, wait=6, target=3R | 21653 | 14387 | 66.4 | 66/0/0/0/0 | 6.9 | 0.0 | 33.6 | 93.5 | 25.68 |
| half, wait=6, target=fixed | 20678 | 13719 | 66.3 | 66/0/0/0/0 | 6.9 | 0.0 | 33.7 | 60.1 | 44.14 |
| ema, wait=3, target=3R | 9882 | 7751 | 78.4 | 78/0/0/0/0 | 2.2 | 0.0 | 21.6 | 64.7 | 28.08 |
| ema, wait=3, target=fixed | 9643 | 7556 | 78.4 | 78/0/0/0/0 | 2.2 | 0.0 | 21.6 | 52.2 | 28.51 |
| ema, wait=6, target=3R | 9737 | 8258 | 84.8 | 85/0/0/0/0 | 3.6 | 0.0 | 15.2 | 75.8 | 39.73 |
| ema, wait=6, target=fixed | 9480 | 8038 | 84.8 | 85/0/0/0/0 | 3.6 | 0.0 | 15.2 | 63.2 | 42.18 |

### 5 EMA entry 15m  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| close, wait=0, target=3R | -13.75 | -9.25 | -10.08 | -13.09 to -7.02 | -16.82 | -8.87 | 27.3 | 0.75 | -628.0 | -61295 | FAIL |
| alert_low, wait=3, target=3R | -9.16 | -8.52 | -9.33 | -12.29 to -6.33 | -16.10 | -8.17 | 26.0 | 0.73 | -396.0 | -28992 | FAIL |
| alert_low, wait=3, target=fixed | -9.19 | -8.98 | -9.80 | -13.44 to -6.24 | -16.56 | -8.43 | 21.3 | 0.74 | -396.0 | -30094 | FAIL |
| alert_low, wait=6, target=3R | -8.64 | -7.67 | -8.50 | -11.34 to -5.48 | -15.25 | -7.34 | 26.3 | 0.76 | -396.0 | -29330 | FAIL |
| alert_low, wait=6, target=fixed | -9.78 | -8.92 | -9.75 | -13.27 to -6.22 | -16.50 | -8.37 | 21.1 | 0.74 | -396.0 | -32467 | FAIL |
| half, wait=3, target=3R | -9.61 | -8.47 | -9.29 | -10.62 to -7.90 | -16.04 | -8.73 | 24.0 | 0.57 | -302.1 | -35608 | FAIL |
| half, wait=3, target=fixed | -9.01 | -8.18 | -9.00 | -11.18 to -6.76 | -15.75 | -8.33 | 13.9 | 0.63 | -302.1 | -34377 | FAIL |
| half, wait=6, target=3R | -8.79 | -8.12 | -8.95 | -10.19 to -7.72 | -15.69 | -8.29 | 24.4 | 0.58 | -302.1 | -40027 | FAIL |
| half, wait=6, target=fixed | -8.18 | -8.01 | -8.84 | -10.95 to -6.81 | -15.59 | -8.04 | 13.7 | 0.64 | -302.1 | -39014 | FAIL |
| ema, wait=3, target=3R | -9.15 | -7.60 | -8.47 | -12.79 to -4.27 | -15.18 | -7.13 | 27.8 | 0.79 | -491.5 | -19912 | FAIL |
| ema, wait=3, target=fixed | -8.27 | -6.77 | -7.63 | -12.17 to -3.06 | -14.35 | -6.24 | 24.8 | 0.82 | -491.5 | -18161 | FAIL |
| ema, wait=6, target=3R | -9.62 | -7.96 | -8.82 | -12.92 to -4.81 | -15.53 | -7.61 | 27.8 | 0.78 | -491.5 | -21796 | FAIL |
| ema, wait=6, target=fixed | -9.29 | -7.31 | -8.17 | -12.56 to -3.77 | -14.88 | -6.87 | 24.8 | 0.81 | -491.5 | -19813 | FAIL |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| close, wait=0, target=3R | 5912 | 5845 | 98.9 | 81/12/4/2/1 | 0.2 | 1.5 | 1.1 | 25.4 | -8.99 |
| alert_low, wait=3, target=3R | 4064 | 2864 | 70.5 | 70/0/0/0/0 | 8.4 | 0.0 | 29.5 | 73.5 | 58.36 |
| alert_low, wait=3, target=fixed | 3930 | 2766 | 70.4 | 70/0/0/0/0 | 8.4 | 0.0 | 29.6 | 49.4 | 58.56 |
| alert_low, wait=6, target=3R | 3994 | 3132 | 78.4 | 78/0/0/0/0 | 13.9 | 0.0 | 21.6 | 81.9 | 72.81 |
| alert_low, wait=6, target=fixed | 3846 | 3010 | 78.3 | 78/0/0/0/0 | 13.9 | 0.0 | 21.7 | 59.2 | 81.22 |
| half, wait=3, target=3R | 6699 | 3834 | 57.2 | 57/0/0/0/0 | 11.6 | 0.0 | 42.8 | 91.7 | 45.93 |
| half, wait=3, target=fixed | 6442 | 3682 | 57.2 | 57/0/0/0/0 | 11.6 | 0.0 | 42.8 | 48.4 | 59.36 |
| half, wait=6, target=3R | 6598 | 4472 | 67.8 | 68/0/0/0/0 | 19.8 | 0.0 | 32.2 | 96.6 | 52.45 |
| half, wait=6, target=fixed | 6260 | 4245 | 67.8 | 68/0/0/0/0 | 20.0 | 0.0 | 32.2 | 59.1 | 80.48 |
| ema, wait=3, target=3R | 2889 | 2340 | 81.0 | 81/0/0/0/0 | 6.5 | 0.0 | 19.0 | 62.8 | 49.94 |
| ema, wait=3, target=fixed | 2826 | 2292 | 81.1 | 81/0/0/0/0 | 6.5 | 0.0 | 18.9 | 50.0 | 51.68 |
| ema, wait=6, target=3R | 2844 | 2460 | 86.5 | 86/0/0/0/0 | 10.3 | 0.0 | 13.5 | 72.1 | 71.50 |
| ema, wait=6, target=fixed | 2781 | 2406 | 86.5 | 87/0/0/0/0 | 10.2 | 0.0 | 13.5 | 59.7 | 77.27 |

### funding extremes (F3)  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| pct=5, atr=2, hold=8h | 7.87 | 11.12 | 10.77 | -10.14 to 32.92 | 3.22 | 11.60 | 48.9 | 1.22 | -467.1 | -1778 | COST-TO-COST |
| pct=5, atr=2, hold=24h | 22.27 | 18.98 | 18.62 | -16.66 to 58.18 | 11.08 | 19.85 | 47.1 | 1.23 | -483.9 | -1636 | COST-TO-COST |
| pct=5, atr=3, hold=8h | 15.02 | 13.57 | 13.22 | -8.50 to 36.99 | 5.66 | 13.00 | 52.7 | 1.30 | -459.1 | -1477 | COST-TO-COST |
| pct=5, atr=3, hold=24h | 30.77 | 36.58 | 36.21 | 0.06 to 74.24 | 28.67 | 36.03 | 56.0 | 1.50 | -459.1 | -891 | COST-TO-COST |
| pct=10, atr=2, hold=8h | 1.44 | 3.20 | 2.86 | -13.10 to 20.83 | -4.68 | 3.42 | 46.5 | 1.06 | -461.8 | -3060 | COST-TO-COST |
| pct=10, atr=2, hold=24h | 0.27 | -1.58 | -1.92 | -29.82 to 28.01 | -9.46 | -0.11 | 40.1 | 0.98 | -431.9 | -4661 | COST-TO-COST |
| pct=10, atr=3, hold=8h | 9.59 | 7.22 | 6.88 | -10.27 to 25.93 | -0.65 | 6.54 | 50.2 | 1.15 | -524.1 | -2499 | COST-TO-COST |
| pct=10, atr=3, hold=24h | 7.81 | 13.97 | 13.63 | -15.80 to 44.13 | 6.10 | 10.57 | 47.6 | 1.18 | -524.1 | -2197 | COST-TO-COST |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| pct=5, atr=2, hold=8h | 141 | 141 | 100.0 | 84/12/2/1/1 | 0.2 | 1.3 | 0.0 | — | — |
| pct=5, atr=2, hold=24h | 102 | 102 | 100.0 | 85/11/3/1/0 | 0.2 | 1.5 | 0.0 | — | — |
| pct=5, atr=3, hold=8h | 132 | 131 | 99.2 | 83/12/2/1/2 | 0.2 | 1.2 | 0.8 | 0.0 | -23.76 |
| pct=5, atr=3, hold=24h | 84 | 84 | 100.0 | 82/13/2/1/1 | 0.3 | 1.8 | 0.0 | — | — |
| pct=10, atr=2, hold=8h | 254 | 254 | 100.0 | 85/12/2/1/0 | 0.2 | 1.0 | 0.0 | — | — |
| pct=10, atr=2, hold=24h | 177 | 177 | 100.0 | 83/13/3/1/0 | 0.2 | 1.2 | 0.0 | — | — |
| pct=10, atr=3, hold=8h | 234 | 233 | 99.6 | 83/13/2/1/0 | 0.2 | 1.1 | 0.4 | 0.0 | -23.76 |
| pct=10, atr=3, hold=24h | 145 | 145 | 100.0 | 84/11/3/1/1 | 0.2 | 1.3 | 0.0 | — | — |

### lower high + volume  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| volsetup=off, volhold=off, adverse=off, longs=off | -12.90 | -7.82 | -8.14 | -10.80 to -5.44 | -15.12 | -7.81 | 33.6 | 0.69 | -220.4 | -7821 | FAIL |
| volsetup=off, volhold=off, adverse=off, longs=on | -13.47 | -8.46 | -8.79 | -10.79 to -6.74 | -15.77 | -8.45 | 32.2 | 0.67 | -220.4 | -14229 | FAIL |
| volsetup=off, volhold=off, adverse=on, longs=off | -12.68 | -7.50 | -7.83 | -10.47 to -5.21 | -14.80 | -7.43 | 32.6 | 0.69 | -220.4 | -7805 | FAIL |
| volsetup=off, volhold=off, adverse=on, longs=on | -13.67 | -8.55 | -8.87 | -10.74 to -7.02 | -15.85 | -8.48 | 30.8 | 0.65 | -220.4 | -14541 | FAIL |
| volsetup=off, volhold=on, adverse=off, longs=off | -12.77 | -7.71 | -8.03 | -11.42 to -4.36 | -15.01 | -7.66 | 31.5 | 0.70 | -220.4 | -7534 | FAIL |
| volsetup=off, volhold=on, adverse=off, longs=on | -12.76 | -7.82 | -8.14 | -10.80 to -5.47 | -15.12 | -7.77 | 30.5 | 0.70 | -220.4 | -13566 | FAIL |
| volsetup=off, volhold=on, adverse=on, longs=off | -12.43 | -7.26 | -7.59 | -10.85 to -4.10 | -14.56 | -7.14 | 30.6 | 0.70 | -220.4 | -7385 | FAIL |
| volsetup=off, volhold=on, adverse=on, longs=on | -12.71 | -7.66 | -7.98 | -10.52 to -5.46 | -14.96 | -7.55 | 29.2 | 0.69 | -220.4 | -13455 | FAIL |
| volsetup=on, volhold=off, adverse=off, longs=off | -13.15 | -7.67 | -8.00 | -15.87 to -0.36 | -14.97 | -8.15 | 34.8 | 0.72 | -128.1 | -1542 | FAIL |
| volsetup=on, volhold=off, adverse=off, longs=on | -11.54 | -6.23 | -6.55 | -12.49 to -0.92 | -13.54 | -6.41 | 34.4 | 0.77 | -150.1 | -2600 | FAIL |
| volsetup=on, volhold=off, adverse=on, longs=off | -12.63 | -6.87 | -7.20 | -14.30 to -0.17 | -14.16 | -7.26 | 32.1 | 0.73 | -100.3 | -1421 | FAIL |
| volsetup=on, volhold=off, adverse=on, longs=on | -11.57 | -6.05 | -6.37 | -11.40 to -1.55 | -13.35 | -6.09 | 31.3 | 0.76 | -150.1 | -2483 | FAIL |
| volsetup=on, volhold=on, adverse=off, longs=off | -17.17 | -11.56 | -11.89 | -19.28 to -4.54 | -18.86 | -11.93 | 32.7 | 0.60 | -128.1 | -2171 | FAIL |
| volsetup=on, volhold=on, adverse=off, longs=on | -14.56 | -9.50 | -9.82 | -15.45 to -4.65 | -16.80 | -9.61 | 32.7 | 0.67 | -150.1 | -3506 | FAIL |
| volsetup=on, volhold=on, adverse=on, longs=off | -16.24 | -10.36 | -10.69 | -17.47 to -3.94 | -17.66 | -10.65 | 30.1 | 0.61 | -100.3 | -1988 | FAIL |
| volsetup=on, volhold=on, adverse=on, longs=on | -14.09 | -8.83 | -9.15 | -13.94 to -4.65 | -16.13 | -8.80 | 29.6 | 0.66 | -150.1 | -3255 | FAIL |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| volsetup=off, volhold=off, adverse=off, longs=off | 894 | 894 | 100.0 | 90/9/1/0/0 | 0.1 | 0.7 | 0.0 | — | — |
| volsetup=off, volhold=off, adverse=off, longs=on | 1599 | 1598 | 99.9 | 89/8/2/1/0 | 0.1 | 0.6 | 0.1 | 100.0 | 22.10 |
| volsetup=off, volhold=off, adverse=on, longs=off | 902 | 902 | 100.0 | 90/9/2/0/0 | 0.1 | 0.7 | 0.0 | — | — |
| volsetup=off, volhold=off, adverse=on, longs=on | 1614 | 1613 | 99.9 | 90/8/2/0/0 | 0.1 | 0.6 | 0.1 | 100.0 | 22.10 |
| volsetup=off, volhold=on, adverse=off, longs=off | 891 | 891 | 100.0 | 90/9/1/0/0 | 0.1 | 0.7 | 0.0 | — | — |
| volsetup=off, volhold=on, adverse=off, longs=on | 1592 | 1591 | 99.9 | 90/8/2/0/0 | 0.1 | 0.6 | 0.1 | 100.0 | 32.11 |
| volsetup=off, volhold=on, adverse=on, longs=off | 899 | 899 | 100.0 | 90/8/2/0/0 | 0.1 | 0.7 | 0.0 | — | — |
| volsetup=off, volhold=on, adverse=on, longs=on | 1607 | 1606 | 99.9 | 90/8/2/0/0 | 0.1 | 0.6 | 0.1 | 100.0 | 32.11 |
| volsetup=on, volhold=off, adverse=off, longs=off | 161 | 161 | 100.0 | 89/10/1/0/0 | 0.1 | 0.8 | 0.0 | — | — |
| volsetup=on, volhold=off, adverse=off, longs=on | 308 | 308 | 100.0 | 92/7/1/0/0 | 0.0 | 0.5 | 0.0 | — | — |
| volsetup=on, volhold=off, adverse=on, longs=off | 162 | 162 | 100.0 | 90/10/1/0/0 | 0.1 | 0.8 | 0.0 | — | — |
| volsetup=on, volhold=off, adverse=on, longs=on | 310 | 310 | 100.0 | 92/7/1/0/0 | 0.0 | 0.5 | 0.0 | — | — |
| volsetup=on, volhold=on, adverse=off, longs=off | 162 | 162 | 100.0 | 90/10/1/0/0 | 0.1 | 0.8 | 0.0 | — | — |
| volsetup=on, volhold=on, adverse=off, longs=on | 309 | 309 | 100.0 | 92/7/1/0/0 | 0.0 | 0.5 | 0.0 | — | — |
| volsetup=on, volhold=on, adverse=on, longs=off | 163 | 163 | 100.0 | 90/10/1/0/0 | 0.1 | 0.8 | 0.0 | — | — |
| volsetup=on, volhold=on, adverse=on, longs=on | 311 | 311 | 100.0 | 92/7/1/0/0 | 0.0 | 0.5 | 0.0 | — | — |

### pump ride (daily bars)  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| vol>=5x, day>=+20%, 2d_low, 7d | 111.05 | -112.22 | -114.05 | -650.04 to 470.87 | -120.15 | 68.44 | 23.1 | 0.91 | -8434.9 | -66101 | COST-TO-COST |
| vol>=5x, day>=+20%, 2d_low, 14d | 7.56 | -254.26 | -256.09 | -757.16 to 298.09 | -262.19 | -34.30 | 22.4 | 0.79 | -8434.9 | -68399 | COST-TO-COST |
| vol>=5x, day>=+20%, 3atr, 7d | 605.88 | 285.34 | 283.51 | -289.96 to 936.23 | 277.41 | 558.61 | 33.6 | 1.23 | -8434.9 | -48057 | COST-TO-COST |
| vol>=5x, day>=+20%, 3atr, 14d | 629.14 | 202.97 | 201.14 | -401.00 to 829.40 | 195.04 | 565.89 | 35.0 | 1.16 | -8434.9 | -31164 | COST-TO-COST |
| vol>=5x, day>=+40%, 2d_low, 7d | 665.36 | -123.26 | -124.61 | -1652.35 to 1549.23 | -131.25 | 445.10 | 21.2 | 0.93 | -8434.9 | -35257 | COST-TO-COST |
| vol>=5x, day>=+40%, 2d_low, 14d | 662.04 | -126.22 | -127.57 | -1658.65 to 1545.42 | -134.21 | 442.12 | 21.2 | 0.93 | -8434.9 | -35257 | COST-TO-COST |
| vol>=5x, day>=+40%, 3atr, 7d | 1367.98 | 642.38 | 641.03 | -1100.43 to 2560.14 | 634.39 | 1159.83 | 33.3 | 1.36 | -8434.9 | -19210 | COST-TO-COST |
| vol>=5x, day>=+40%, 3atr, 14d | 1279.66 | 523.41 | 522.06 | -1169.71 to 2360.72 | 515.42 | 1040.44 | 33.3 | 1.30 | -8434.9 | -25478 | COST-TO-COST |
| vol>=10x, day>=+20%, 2d_low, 7d | -232.40 | -471.22 | -472.69 | -1034.75 to 161.88 | -479.16 | -289.78 | 19.8 | 0.65 | -8434.9 | -84119 | COST-TO-COST |
| vol>=10x, day>=+20%, 2d_low, 14d | -284.99 | -574.25 | -575.72 | -1124.83 to 49.46 | -582.19 | -342.58 | 18.9 | 0.58 | -8434.9 | -85097 | COST-TO-COST |
| vol>=10x, day>=+20%, 3atr, 7d | 437.33 | 31.60 | 30.12 | -567.85 to 709.88 | 23.65 | 391.03 | 31.5 | 1.02 | -8434.9 | -50925 | COST-TO-COST |
| vol>=10x, day>=+20%, 3atr, 14d | 416.04 | -133.63 | -135.10 | -738.85 to 532.80 | -141.57 | 349.38 | 32.4 | 0.90 | -8434.9 | -47699 | COST-TO-COST |
| vol>=10x, day>=+40%, 2d_low, 7d | 144.68 | -528.64 | -529.45 | -1891.74 to 1090.91 | -536.63 | -79.44 | 18.8 | 0.71 | -8434.9 | -43944 | COST-TO-COST |
| vol>=10x, day>=+40%, 2d_low, 14d | 141.27 | -531.70 | -532.50 | -1891.74 to 1086.69 | -539.69 | -82.51 | 18.8 | 0.71 | -8434.9 | -43944 | COST-TO-COST |
| vol>=10x, day>=+40%, 3atr, 7d | 913.97 | 153.85 | 153.04 | -1368.64 to 1956.89 | 145.86 | 702.31 | 31.2 | 1.08 | -8434.9 | -25572 | COST-TO-COST |
| vol>=10x, day>=+40%, 3atr, 14d | 822.89 | 31.16 | 30.35 | -1419.74 to 1741.07 | 23.17 | 579.19 | 31.2 | 1.02 | -8434.9 | -28832 | COST-TO-COST |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| vol>=5x, day>=+20%, 2d_low, 7d | 143 | 143 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=5x, day>=+20%, 2d_low, 14d | 143 | 143 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=5x, day>=+20%, 3atr, 7d | 143 | 143 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=5x, day>=+20%, 3atr, 14d | 143 | 143 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=5x, day>=+40%, 2d_low, 7d | 33 | 33 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=5x, day>=+40%, 2d_low, 14d | 33 | 33 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=5x, day>=+40%, 3atr, 7d | 33 | 33 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=5x, day>=+40%, 3atr, 14d | 33 | 33 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+20%, 2d_low, 7d | 111 | 111 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+20%, 2d_low, 14d | 111 | 111 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+20%, 3atr, 7d | 111 | 111 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+20%, 3atr, 14d | 111 | 111 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+40%, 2d_low, 7d | 32 | 32 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+40%, 2d_low, 14d | 32 | 32 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+40%, 3atr, 7d | 32 | 32 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |
| vol>=10x, day>=+40%, 3atr, 14d | 32 | 32 | 100.0 | 100/0/0/0/0 | 0.0 | 0.0 | 0.0 | — | — |

### R3 breakout (frozen)  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| BTC + ETH | 45.10 | 27.48 | 27.21 | -4.82 to 60.17 | 20.20 | 24.93 | 42.9 | 1.29 | -464.9 | -1983 | COST-TO-COST |
| breadth, 20 coins, whole period | 20.61 | 22.64 | 20.85 | -1.10 to 43.75 | 15.19 | 28.21 | 40.1 | 1.10 | -7631.6 | -27393 | A only |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| BTC + ETH | 212 | 212 | 100.0 | 59/38/2/0/0 | 0.3 | 8.2 | 0.0 | — | — |
| breadth, 20 coins, whole period | 3501 | 3492 | 99.7 | 71/24/3/1/0 | 0.3 | 9.8 | 0.3 | 33.3 | -207.39 |

### trend + rejection  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 5m, trail_5m, room2R=off | -6.44 | -2.81 | -3.14 | -8.34 to 2.23 | -10.04 | -2.66 | 29.2 | 0.90 | -333.8 | -6641 | COST-TO-COST |
| 5m, trail_5m, room2R=on | -8.98 | -5.60 | -5.96 | -11.10 to -0.30 | -12.79 | -5.61 | 27.0 | 0.78 | -140.0 | -4584 | FAIL |
| 5m, trail_15m, room2R=off | -6.66 | -3.18 | -3.52 | -9.93 to 2.68 | -10.42 | -2.94 | 20.2 | 0.89 | -333.8 | -6871 | COST-TO-COST |
| 5m, trail_15m, room2R=on | -9.14 | -5.59 | -5.94 | -12.27 to 0.80 | -12.78 | -5.94 | 18.2 | 0.79 | -140.0 | -3781 | COST-TO-COST |
| 15m, trail_15m, room2R=off | -9.11 | -5.18 | -5.50 | -10.86 to 0.19 | -12.49 | -5.07 | 24.5 | 0.85 | -498.9 | -10087 | COST-TO-COST |
| 15m, trail_15m, room2R=on | -11.71 | -6.69 | -7.03 | -12.71 to -1.29 | -13.95 | -6.91 | 20.8 | 0.78 | -165.9 | -5756 | FAIL |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| 5m, trail_5m, room2R=off | 912 | 912 | 100.0 | 92/7/1/0/0 | 0.0 | 0.9 | 0.0 | — | — |
| 5m, trail_5m, room2R=on | 597 | 597 | 100.0 | 91/8/1/0/0 | 0.1 | 1.0 | 0.0 | — | — |
| 5m, trail_15m, room2R=off | 886 | 886 | 100.0 | 92/7/1/0/0 | 0.0 | 0.9 | 0.0 | — | — |
| 5m, trail_15m, room2R=on | 584 | 584 | 100.0 | 91/8/1/0/0 | 0.1 | 1.0 | 0.0 | — | — |
| 15m, trail_15m, room2R=off | 1213 | 1213 | 100.0 | 91/7/2/0/0 | 0.1 | 0.7 | 0.0 | — | — |
| 15m, trail_15m, room2R=on | 703 | 703 | 100.0 | 91/7/2/0/0 | 0.1 | 0.6 | 0.0 | — | — |

### VWAP band fade (Smith)  (bps)

| variant | previous | A | B | B 90% CI | B-bps | stop-mkt | win % | PF | worst | max DD | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1m, exit=mean, vol=on, regime=on | -8.92 | -27.06 | -28.16 | -30.46 to -25.85 | -34.91 | -11.93 | 22.9 | 0.35 | -2483.8 | -257654 | FAIL |
| 1m, exit=five, vol=on, regime=on | -11.31 | -29.27 | -30.37 | -32.36 to -28.38 | -37.11 | -15.63 | 20.0 | 0.20 | -2483.8 | -283666 | FAIL |
| 1m, exit=mean, vol=off, regime=on | -9.54 | -27.84 | -29.08 | -31.21 to -26.97 | -35.69 | -13.09 | 22.6 | 0.34 | -2483.8 | -347438 | FAIL |
| 1m, exit=five, vol=off, regime=on | -11.86 | -29.76 | -31.01 | -32.76 to -29.22 | -37.61 | -16.57 | 19.0 | 0.20 | -2483.8 | -382533 | FAIL |
| 1m, exit=mean, vol=on, regime=off | -10.29 | -28.13 | -29.33 | -31.64 to -26.94 | -35.99 | -13.45 | 23.9 | 0.38 | -2483.8 | -390505 | FAIL |
| 1m, exit=five, vol=on, regime=off | -12.14 | -29.53 | -30.74 | -32.48 to -28.95 | -37.39 | -16.94 | 21.0 | 0.23 | -2483.8 | -429621 | FAIL |
| 3m, exit=mean, vol=on, regime=on | -3.44 | -26.41 | -27.45 | -32.17 to -22.53 | -34.25 | -9.89 | 21.8 | 0.49 | -1456.1 | -103115 | FAIL |
| 3m, exit=five, vol=on, regime=on | -5.39 | -24.79 | -25.82 | -29.51 to -21.93 | -32.62 | -10.01 | 25.7 | 0.43 | -1456.1 | -98702 | FAIL |
| 3m, exit=mean, vol=off, regime=on | -3.82 | -27.86 | -29.05 | -32.92 to -25.16 | -35.70 | -12.01 | 21.0 | 0.47 | -1456.1 | -137128 | FAIL |
| 3m, exit=five, vol=off, regime=on | -6.66 | -26.55 | -27.75 | -30.70 to -24.54 | -34.39 | -12.47 | 25.0 | 0.40 | -1456.1 | -134818 | FAIL |
| 3m, exit=mean, vol=on, regime=off | -5.05 | -30.50 | -31.69 | -35.97 to -27.13 | -38.35 | -13.62 | 22.4 | 0.49 | -3438.6 | -157279 | FAIL |
| 3m, exit=five, vol=on, regime=off | -8.03 | -28.56 | -29.75 | -33.31 to -26.03 | -36.41 | -13.81 | 26.6 | 0.41 | -3438.6 | -152475 | FAIL |
| 5m, exit=mean, vol=on, regime=on | -5.92 | -33.14 | -34.19 | -40.77 to -27.51 | -40.98 | -14.85 | 19.1 | 0.46 | -1880.9 | -83411 | FAIL |
| 5m, exit=five, vol=on, regime=on | -7.88 | -31.33 | -32.38 | -38.56 to -25.80 | -39.17 | -15.06 | 23.6 | 0.40 | -1880.9 | -80288 | FAIL |
| 5m, exit=mean, vol=off, regime=on | -4.29 | -32.73 | -33.93 | -40.03 to -27.89 | -40.57 | -14.93 | 19.4 | 0.47 | -1880.9 | -101821 | FAIL |
| 5m, exit=five, vol=off, regime=on | -5.60 | -30.54 | -31.76 | -37.09 to -26.36 | -38.39 | -14.86 | 23.9 | 0.40 | -1880.9 | -97652 | FAIL |
| 5m, exit=mean, vol=on, regime=off | -8.89 | -39.99 | -41.17 | -47.86 to -34.51 | -47.84 | -22.30 | 19.9 | 0.45 | -2063.7 | -126543 | FAIL |
| 5m, exit=five, vol=on, regime=off | -9.71 | -33.04 | -34.22 | -39.13 to -29.06 | -40.88 | -18.11 | 24.9 | 0.41 | -1880.9 | -108442 | FAIL |

| variant | signalled | filled | fill % | fills by attempt | delay min | drift bps | missed % | missed winners % | missed net |
|---|---|---|---|---|---|---|---|---|---|
| 1m, exit=mean, vol=on, regime=on | 11235 | 9150 | 81.4 | 59/13/5/2/2 | 0.5 | 10.9 | 18.6 | 38.4 | -19.36 |
| 1m, exit=five, vol=on, regime=on | 11514 | 9340 | 81.1 | 59/13/5/2/2 | 0.5 | 10.8 | 18.9 | 20.1 | -24.06 |
| 1m, exit=mean, vol=off, regime=on | 15141 | 11947 | 78.9 | 55/13/5/3/2 | 0.5 | 10.3 | 21.1 | 41.7 | -16.20 |
| 1m, exit=five, vol=off, regime=on | 15771 | 12334 | 78.2 | 54/13/5/3/2 | 0.5 | 10.2 | 21.8 | 22.8 | -21.46 |
| 1m, exit=mean, vol=on, regime=off | 16994 | 13313 | 78.3 | 56/13/5/3/2 | 0.5 | 10.3 | 21.7 | 37.8 | -20.88 |
| 1m, exit=five, vol=on, regime=off | 17970 | 13976 | 77.8 | 55/13/5/3/2 | 0.5 | 10.3 | 22.2 | 20.1 | -25.40 |
| 3m, exit=mean, vol=on, regime=on | 4653 | 3757 | 80.7 | 61/12/4/2/1 | 0.4 | 10.5 | 19.3 | 42.4 | -16.21 |
| 3m, exit=five, vol=on, regime=on | 4754 | 3822 | 80.4 | 61/12/4/2/1 | 0.4 | 10.3 | 19.6 | 28.9 | -25.30 |
| 3m, exit=mean, vol=off, regime=on | 6278 | 4720 | 75.2 | 55/12/4/2/2 | 0.4 | 10.1 | 24.8 | 41.4 | -16.90 |
| 3m, exit=five, vol=off, regime=on | 6519 | 4858 | 74.5 | 54/12/4/2/2 | 0.5 | 10.0 | 25.5 | 28.7 | -26.67 |
| 3m, exit=mean, vol=on, regime=off | 6495 | 4963 | 76.4 | 57/12/4/2/2 | 0.4 | 10.3 | 23.6 | 40.6 | -20.15 |
| 3m, exit=five, vol=on, regime=off | 6789 | 5125 | 75.5 | 56/12/4/2/2 | 0.4 | 10.1 | 24.5 | 26.7 | -28.34 |
| 5m, exit=mean, vol=on, regime=on | 2977 | 2436 | 81.8 | 63/12/4/2/1 | 0.4 | 10.4 | 18.2 | 39.4 | -11.34 |
| 5m, exit=five, vol=on, regime=on | 3045 | 2477 | 81.3 | 63/12/4/2/1 | 0.4 | 10.4 | 18.7 | 29.6 | -23.96 |
| 5m, exit=mean, vol=off, regime=on | 3987 | 2997 | 75.2 | 55/12/4/2/2 | 0.4 | 10.4 | 24.8 | 38.3 | -12.59 |
| 5m, exit=five, vol=off, regime=on | 4137 | 3072 | 74.3 | 55/11/4/2/2 | 0.4 | 10.3 | 25.7 | 30.4 | -23.70 |
| 5m, exit=mean, vol=on, regime=off | 3969 | 3052 | 76.9 | 58/11/4/2/1 | 0.4 | 10.5 | 23.1 | 39.6 | -14.39 |
| 5m, exit=five, vol=on, regime=off | 4167 | 3161 | 75.9 | 58/11/4/2/1 | 0.4 | 10.3 | 24.1 | 28.5 | -27.84 |

### India strategies (literature B1, B2, B3, B5, C1, C2; equity day trades; index option scalp; spot-driven model)

Re-run on broker data. **None of the 68 rows passed** (57 FAIL, 11 cost-to-cost). Tables are retained privately.

Scripts: `backend/app/equity_lab/limit_exec.py`, `limit_rerun_india.py`, `limit_rerun_report.py`, `backend/app/delta_lab/limit_rerun_crypto.py`. Written 2026-11-27 12:39 UTC.