# Crypto order-block (Zone Board) backtest — verdict (10 Dec 2026)

Research only. Hypothetical. Decision support, not investment advice. Rules frozen before any result in `2026-12-10-crypto-order-block-backtest-rules.md`, unchanged since. This is the crypto counterpart of the equity study (`2026-12-10-order-block-day-trading.md`) — not a copy: no session, a rolling 24h hold cap instead of a 15:15 IST flatten, Delta's own fee schedule, a frozen 15-major universe fetched directly from Delta's public API because the app's own stored `crypto_candles` table only holds a rolling 3-day cache (see "Data" below).

## Verdict: NO EDGE

The pre-chosen main rule (retest entry, 2R target, hard stop, 24h hold cap) is net-negative **both in-sample and out-of-sample**, on a frozen 15-coin universe with over a year of continuous 5-minute history per coin. Out-of-sample combined: 2,323 trades, 43.6% win rate, expectancy **−3.23 bps/trade net**, profit factor 0.869 (below 1). Every target variant (1R/1.5R/2R/3R) and the board's own "close through far edge" exit are also net-negative. The result is directionally stable (not a reversal) with the best 10 trades removed. This closely mirrors the equity finding from earlier this session: direction is weakly real (the rule beats a random-entry control), magnitude is not enough to clear even crypto's real but comparatively modest Delta fee (0.118% round trip, far cheaper than Dhan equity's intraday schedule) — the stop/target geometry itself, not the cost line, is the main problem.

## Data used (read the frozen rules file for why this is the universe, not the live board's rotating top-20)

The live Crypto Zone Board's own `crypto_candles` table only holds what its `LOOKBACK_DAYS=3` rolling refresh has organically fetched — checked directly on the production VM: only `BTCUSD` has deep continuous 5m history there (~80 days), `ETHUSD` ~17 days, almost everything else 3-4 days. **Not enough to backtest the live rotating universe from stored data alone.** Instead, 5-minute candles were fetched fresh and directly from Delta's own public, unauthenticated `/v2/history/candles` endpoint (the same one the app already calls in production, just read further back; nothing written to any table) for a frozen list of 15 liquid USD perpetuals: BTCUSD, ETHUSD, SOLUSD, XRPUSD, DOGEUSD, ADAUSD, AVAXUSD, LINKUSD, LTCUSD, BCHUSD, AAVEUSD, ARBUSD, APTUSD, NEARUSD, DOTUSD. 370 days (05 Dec 2025 – 10 Dec 2026), ~106,500 candles per coin, essentially gap-free for the top 5 by liquidity (0 gaps >5m) and low-single-digit gap counts for the rest (worst: APTUSD, 38 gaps out of ~106,500 bars — immaterial). This is a **substitution**, stated plainly: the backtest universe is a frozen set of majors, not the live board's daily-rotating top-20-by-turnover set, because that rotating set has no meaningful history a year back by construction (turnover leaders change daily). If this had turned out to be the only way to get a result, "needs more data to backtest the live universe specifically" would have been the honest answer instead — it did not come to that, because the public endpoint had enough history for a frozen major-coin universe.

## Main table (retest entry; target = 2R, hard stop; full detail in `2026-12-10-crypto-order-block-backtest-results.json`)

| split | direction | n | win% | avg_R gross | expectancy bps net | PF net |
|---|---|---|---|---|---|---|
| in_sample | combined | 4,295 | 43.1 | 0.304 | −4.58 | 0.804 |
| out_of_sample | combined | 2,323 | 43.6 | 0.313 | **−3.23** | **0.869** |
| out_of_sample | long | 1,206 | 42.1 | 0.270 | −3.90 | 0.844 |
| out_of_sample | short | 1,117 | 45.2 | 0.359 | −2.49 | 0.897 |
| out_of_sample | board's own exit rule (close through far edge) | 2,323 | — | — | **−13.17** | — |

The board's own "close through far edge" exit is far worse than any fixed-R target — same shape as the equity confirmation-style finding: an exit rule with no R:R discipline bleeds more than a frozen target does.

## Control (random entry, same symbol/direction, matched stop/target distance and hold cap)
Real trades (out-of-sample, n=2,323): 43.6% win, mean net **−0.0323%**/trade. Random control (132,360 draws, 20 per real trade): 34.8% win, mean net **−0.1070%**/trade. **The order block beats the control** — the zone carries real, non-random directional information, same as equity — but both are net losers; beating a much worse baseline does not make the rule profitable.

## Variants examined (disclosed in full; none reverse the verdict)
| Target | n | win% | avg_R gross | expectancy bps net | PF net |
|---|---|---|---|---|---|
| 1R | 2,323 | 65.9 | 0.321 | −2.41 | 0.839 |
| 1.5R | 2,323 | 53.4 | 0.339 | −2.37 | 0.884 |
| 2R (main) | 2,323 | 43.6 | 0.313 | −3.23 | 0.869 |
| 3R | 2,323 | 31.5 | 0.265 | −4.60 | 0.845 |

Same shape as equity's variant table: looser targets buy a higher win rate but every single one stays net-negative — this is not a target-tuning problem.

## Robustness
Removing the best 10 trades (of 2,323) makes the mean net return **worse**, not better (−0.0323% → −0.0439%) — the already-negative result is not propped up by a handful of lucky outliers.

## Caveats and known simplifications
- One frozen rule (retest entry only) was tested, mirroring the equity study's "style A" main rule; equity's "style B / confirmation" variant was not re-run for crypto — a second entry style didn't add anything new on the equity data (it was strictly worse there) and crypto has no second-session structure to motivate testing it separately here.
- No per-coin funding-rate cost was added (only Delta's quoted taker+GST round trip, per `CryptoZoneConfig.round_trip_cost_pct`) — a real trade held up to 24 hours would also pay or receive perpetual funding; this was not modelled, and funding is usually small relative to the costs already included, but it is a real omission, not zero.
- One continuous candle series per coin, no cross-boundary session concept to worry about (crypto has none) — simpler than the equity backtest in this one respect, nothing hidden by it.
- 15 liquid majors only, not a broad altcoin universe — a thinner, more volatile alt could behave differently; this was not tested and no claim is made about it either way.

## Proposal
Per the frozen rules: a paper-only signal is proposed only if the main rule is net-positive out-of-sample and beats the control. It is net-negative out-of-sample. **No proposal is made.** Nothing should be wired live or deployed on this result.
