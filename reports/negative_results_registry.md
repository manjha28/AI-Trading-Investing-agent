# Negative-results registry (started 30 Nov 2026)

What has been tried and did not work, so it is not tried again by accident. All results are hypothetical. "Failed" means failed **its own test on that data**; it does not prove an idea can never work. Before proposing anything close to an entry here, state what is genuinely different.

**Not in this registry** because they are unproven rather than failed: the frozen R3 breakout (positive earlier, negative on one later Delta re-run) and the R1/R3 round-2 cells. Round 2 and round 3 summaries have not been re-assessed.

## Entries

### N1. Confirmation lab (30 Nov) — closed
- **Hypothesis:** confirmations and better exits push liquidity sweeps, R3 breakouts and pump-failure shorts past costs.
- **Data:** Delta 15m resampled to 30m, 1h, 4h, 1d; 140 coins; Dec 2024 to Nov 2026.
- **Variants:** 8,424. **Costs:** taker 0.05% + GST a side, slippage 1-4 bps, funding 1 bp per 8h.
- **Validation:** fixed train/validation/holdout, bull and bear, deflated Sharpe, random filter.
- **Failure:** 0 pass the luck test; best of 614 basic-rule survivors 0.08 against 0.95. Survivors are mostly shorts.
- **Do not conclude:** that any filter has an edge; that shorting is an edge; anything about coin-size groups. Slippage was too low for thin coins.
- **Report:** `confirmation_lab/report.md`.

### N2. Multi-day pump short (30 Nov) — **verdict provisional: correction run in progress**
- **Hypothesis:** wait for a confirmed top after a +100% pump, size for survival.
- **Data:** Delta 15m as 1h, 138 events, 75 coins (8 delisted). **Variants:** 48. **Costs:** fees + GST, size-based slippage with floors, actual funding.
- **Validation:** 60/20/20 by event; random entry; top-3 removal; coin share; deflated Sharpe.
- **Failure (first run):** 0 of 48; only 6 had enough events; best deflated Sharpe 0.85. That run had two faults (dollar volume; one hour of funding look-ahead in C4).
- **Do not conclude:** that pumps cannot be shorted profitably, or the opposite; 27 versions were positive in all three periods but unproven. Worst trades lost 40-78% of the position.
- **Report:** branch `research/pump-short-multiday`, pull request 6 (unmerged).

### N3. 9 EMA + VWAP retest, EMA 3/5/7/9 (30 Nov)
- **Data:** Delta, three coins. **Variants:** 4 lengths. **Costs:** taker + GST + 1 bp a fill (about 13.8 bps round trip); funding ignored.
- **Failure:** every length loses about 14-15 bps a trade; every 90% interval below zero.
- **Do not conclude:** anything about other markets. **Report:** `2026-11-30-ema-vwap-lengths.md` (not in the repository).

### N4. Literature strategies on Delta, slow (26 Nov)
- **Hypothesis:** published trend, momentum, reversal, funding, squeeze, pairs and calendar ideas. **Variants:** 603.
- **Data:** Delta candles and funding; 187 coins, mostly from late 2024. **Costs:** taker + GST + 2 bps a side, funding.
- **Validation:** 50/25/25, bootstrap interval, deflated Sharpe.
- **Failure:** none meets all tests. Closest: 4h Donchian 50/25 trend on four majors (positive in all periods, deflated Sharpe 0.05).
- **Do not conclude:** that the papers are wrong (they were not read; textbook forms were used). **Report:** `2026-11-26-literature-delta.md`.

### N5. Literature strategies, Indian equities (26 Nov)
- **Variants:** 54, daily bars, 264 stocks, Feb 2021 to Nov 2026. **Costs:** about 42 bps a round trip. **Validation:** 50/25/25.
- **Failure:** nothing survives delivery costs on the holdout; momentum and trend stopped working after 2024.
- **Do not conclude:** index-membership results (the universe is the stored list, not Nifty 200). **Report:** `2026-11-26-literature-equity.md`.

### N6. Literature shortlist (27 Nov)
- **Variants:** 65. **Failure:** 0 pass (holdout interval above zero with 100+ trades). Several ideas were **not testable** (missing data); those are not failures.
- **Do not conclude:** that untestable items failed. **Report:** `literature_shortlist.md` (not in the repository).

### N7. Limit-order re-run of earlier failures (27 Nov)
- **Hypothesis:** cheaper limit-order fills rescue earlier strategies. **Rows:** 196 on the final period.
- **Failure:** 0 pass even assuming every touched-through limit fills.
- **Do not conclude:** anything about the items listed there as not re-run. **Report:** `limit_order_rerun.md` (not in the repository).

### N8. Trend filter, 5 EMA entries, VWAP bands (26 Nov)
- **Variants:** 446. **Data:** Delta 1m, 10 coins. **Costs:** maker/taker + GST + 1 bp.
- **Failure:** nothing trustworthy beats costs; limit versions positive only through five recently listed coins.
- **Do not conclude:** that limit fills are achievable (fill-on-touch was assumed). **Report:** `2026-11-26-trend-5ema-vwap.md`.

### N9. 5 EMA family: AlgoTest script, exits, pullback entry (25-26 Nov)
- **Data:** Delta/Binance 1m, 2023-2026, majors. **Costs:** Delta fees, GST, slippage.
- **Failure:** close entry about -14 bps a trade; two-order form about -18; pullback better (about -9) but still a loss.
- **Do not conclude:** that the live strategy is validated by any variant. **Reports:** `five_ema_algotest.md`, `five_ema_exits.md`, `five_ema_pullback.md`.

### N10. Trend + rejection; lower-high shorts with volume (25-26 Nov)
- **Failure:** no edge after costs (about -9 and -18 bps a trade). Holdout years had already been used.
- **Reports:** `trend_rejection.md`, `lower_high_volume.md`.

### N11. Smith VWAP deviation scalps (25 Nov)
- **Variants:** 27, Delta 1-5m, BTC/ETH/SOL/XRP. **Failure:** about -12 to -17 bps in train and validation; no gross edge to cover 12-14 bps.
- **Report:** `smith_vwap.md`.

### N12. Pump longs and pump anatomy (25 Nov)
- **Hypothesis:** ride a volume pump long (daily; 15m/30m; absorption then breakout).
- **Data:** Binance daily with delisted coins (822); Delta 183 listed coins. **Costs:** fees, 20 bps slippage a fill, funding. **Variants:** 16 + 48 + others.
- **Failure:** nothing holds in all three periods. Delta tests omit delisted coins.
- **Reports:** `pump_ride.md`, `delta_pumps_intraday.md`, `slow_4h_pump.md`.

### N13. Short after a pump's first failed hour (25 Nov)
- **Data:** Delta 1h, 706 events on 146 coins. **Variants:** 6.
- **Failure:** positive in train and validation, -0.45% a trade on holdout (99 trades). The tendency to fall is real; the edge is not shown.
- **Report:** `dump_study.md`.

### N14. Strategy battery from published research (25 Nov)
- **Variants:** 40, Delta. **Failure:** no family positive in all periods with a range above zero. **Report:** `strategy_battery.md`.

### N15. Equity day-trading families (25-26 Nov)
- **Data:** Dhan 5m, 382 stocks, one year. **Variants:** 37. **Costs:** about 14.6 bps a round trip.
- **Failure:** nothing to trade; one market phase only. **Report:** `equity_daytrade.md`.

### N16. Index option scalp (26 Nov)
- **Data:** Dhan index and option history; assumed slippage 0.5% of premium. **Variants:** 6,144.
- **Failure:** one volume source had too few validation trades (no verdict); the other had a negative median.
- **Do not conclude:** anything where there was no verdict. **Report:** `2026-11-26-index-option-scalp.md` (not in the repository).

### N17. Delta option scalp (27 Nov)
- **Data:** Delta 1m **mark** prices (no traded or quoted prices). BTC, ETH.
- **Failure:** final-check interval includes or lies below zero; fees plus spread remove the result.
- **Do not conclude:** executable results. **Report:** `2026-11-27-delta-option-scalp.md` (not in the repository).

### N18. Spot-driven features for index options (27 Nov)
- **Variants:** 25,743 rule cells and 72 model settings. **Failure:** nothing beats costs out of sample; deflated Sharpe 0.0.
- **Do not conclude:** results on today's index weights are survivorship-free. **Report:** `2026-11-27-spot-driven-option-strategy.md`.

### N19. Intraday short straddle, NIFTY/SENSEX (29 Nov) — partial
- **Data:** Dhan, 2021-2026, strikes within ±4 only. **Variants:** 300 staged. **Costs:** charges + 0.5% of premium a side.
- **Failure:** 3 variants positive over all data; the chosen one lost in train. Margin is estimated.
- **Do not conclude:** anything about strangles or hedged forms, which were **not tested**. **Report:** `2026-11-26-short-straddle.md` (not in the repository).

### N20. Liquidity sweep reversal (30 Nov) — partial
- **Data:** first on Yahoo spot as a proxy (0 of 240 versions); then Delta candles on 10 coins (1m-15m): large coins 0 of 120 on each timeframe; small coins some previous-day-level versions positive on 1-84 trades with intervals spanning zero.
- **Unfinished:** the 187-coin and Binance runs were paused and never completed; the six small coins on 1m was lost.
- **Do not conclude:** a Delta-wide result. The 2-year check in pull request 5's brief has not been run. N1 covers sweeps on 140 coins and found nothing.

### N21. Zone board order-block mechanism vs. 2 open-source detectors, equities (10 Dec 2026) — closed, settled at scale
- **Hypothesis:** the zone board's order-block rule (`backend/app/services/zone_board.py:find_zones`) predicts short-horizon direction well enough to day-trade, maybe better than open-source alternatives (tredye-noti, joshyattridge/smart-money-concepts — both reconstructed from public source, not byte-verified).
- **Data:** Dhan 1m bars, Nexus-vm production Postgres (read-only sudo pull). Pilot: 4 trading days, 54/66 F&O-equity symbols. Full run: 13 months (Dec 2025-Dec 2026), 63 symbols, 4.16M 1m bars, aggregated to 5m.
- **Variants:** 3 detectors x {formation-level hit-rate, board-displayed-only subset, loose directional-match} + 24 day-trade-rule cells (entry at display, stop at zone invalidation, target at nearest swing R/S level, 8 filters incl. S/R confluence/VWAP-side/trend-align) on the 4-day data.
- **Costs:** 0.10% round trip (conservative NSE intraday).
- **Failure:** formation-level hit-rate 42-48% (ours/SMC) and 28-44% (tredye-noti) across all horizons, both pilot and full-year; mean return ~0 or negative before cost, **−0.10% to −0.17% after cost in every cell, every month of 13, both directions**. Day-trade simulation (pilot only): all 24 filter variations net-negative after cost; structural cause is `avg_R` <= 0 because the stop (zone's own invalidation edge) is typically as far or farther than the distance to the nearest R/S target — a high-win-rate/negative-expectancy shape, not a filter-tuning problem. "Quality" filters (trend-align, checks>=4/5) raise win rate but worsen `avg_R` and net return further.
- **Do not conclude:** zero informational content — loose directional match (any favorable move before failing, no threshold) is 77-86% at full-year scale, real and reproducible. The failure is in magnitude/timing/R:R, not direction. Do not conclude tredye-noti or SMC generalize better/worse outside this universe/window; on this data SMC ~= ours > tredye-noti. Do not conclude hit-rate tracks market regime in a simple way: the single worst and single best hit-rate months were a historic crash (Mar 2026, -8.85% universe move, 51.4% hit) and a historic rally (Apr 2026, +5.21%, 43.4% hit) respectively — backwards from the naive "follows the trend" story.
- **Also found, unrelated to the edge question:** a real code bug in `find_zones` (zone-candle lookback has no floor at the session `start`, can pull the zone body from the prior session's warm-up bars across an overnight gap) — not yet fixed.
- **Report:** `2026-12-10-order-block-backtest.md`. Scripts/raw CSVs: session scratchpad only as of this writing, not committed — promote to `backend/scripts/` before relying on them again.

### N22. Crypto zone board order-block mechanism, day-trade rule (10 Dec 2026) — closed, settled at the tested scale
- **Hypothesis:** the crypto zone board's order-block rule (`backend/app/services/zone_board.py:find_zones`, same asset-agnostic core as equity, crypto-tuned config in `backend/app/services/crypto_zone_board.py:CryptoZoneConfig`) is tradeable intraday on crypto perpetuals, mirroring the equity day-trade study (N21-adjacent, see `2026-12-10-order-block-day-trading.md`).
- **Data:** Delta Exchange public REST, fetched fresh (not DB-cached — the live board's own `crypto_candles` table only holds a rolling 3-day window per `LOOKBACK_DAYS=3`, confirmed too thin for the live rotating universe). Frozen 15-coin major-perpetual universe (BTC, ETH, SOL, XRP, DOGE, ADA, AVAX, LINK, LTC, BCH, AAVE, ARB, APT, NEAR, DOT), 370 days, ~106,500 5-minute candles/coin, near gap-free.
- **Variants:** 1 main rule (retest entry, 2R target, hard stop, 24h hold cap) + 3 target variants (1R/1.5R/3R) + the board's own close-through-far-edge exit, walk-forward 70/30 split, random-entry control (20 draws per real trade).
- **Costs:** 0.118% round trip (Delta India taker 0.05% + 18% GST, both sides — the exact figure in the live `CryptoZoneConfig`, not re-derived or loosened).
- **Failure:** out-of-sample 2,323 trades, 43.6% win rate, expectancy **−3.23 bps/trade net**, profit factor 0.869; in-sample −4.58 bps, consistent sign. Long (−3.90 bps) and short (−2.49 bps) both negative. Every target variant (1R through 3R) net-negative; the board's own exit rule is far worse (−13.17 bps). Robust to removing the best 10 trades (mean gets worse, not better: −0.0323% → −0.0439%).
- **Do not conclude:** zero informational content — the real rule beats a matched random-entry control (43.6% win / −0.0323% mean vs control's 34.8% win / −0.1070% mean), so the zone is not pure noise, same shape as the equity N21 finding. Do not conclude anything about a broader altcoin universe (only 15 liquid majors were tested) or about funding-rate cost specifically (not modelled; a real multi-hour hold would also pay/receive funding, omitted here as a stated simplification, not assumed zero). Do not conclude this generalizes to the live board's actual daily-rotating top-20-by-turnover universe, which could not be backtested directly (insufficient stored history) — this is a frozen-major-universe result, a labelled substitution.
- **Report:** `2026-12-10-crypto-order-block-backtest.md`. Frozen rules: `2026-12-10-crypto-order-block-backtest-rules.md`. Script: `backend/scripts/crypto_order_block_backtest.py`. Raw results: `2026-12-10-crypto-order-block-backtest-results.json`.

## Running count
These entries add up to well over 40,000 variants and cells, plus N21's ~128,000 full-year signals and N22's 6,618 crypto trades. Any new "winner" must be judged against that.
