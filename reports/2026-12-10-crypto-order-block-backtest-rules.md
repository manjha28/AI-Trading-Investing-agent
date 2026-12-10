# Crypto order-block backtest rules — FROZEN before results (10 Dec 2026)

Research only. Nothing live, nothing deployed, no edits to existing app code's live behaviour. These rules are fixed before any backtest result is seen. Anything tried after seeing results is reported separately as exploratory, never folded into the main verdict.

This is the crypto-market equivalent of `2026-12-10-order-block-day-trading-rules.md` (NSE equities). Same spirit — pre-registered rule, walk-forward split, realistic costs, a random-entry control — adapted for a 24/7 market with no session.

## Data availability (fact, not a tunable rule)
- The app's own `crypto_candles` table (production VM Postgres, read-only SSH, same access already used and approved this session) only holds what the **live** Crypto Zone Board's rolling `LOOKBACK_DAYS=3` refresh has organically fetched. Checked directly: only `BTCUSD` has deep continuous 5m history there (~80 days); `ETHUSD` ~17 days; almost every other symbol is 3-4 days (this week's top-turnover churn). **Not enough to backtest the live board's actual rotating universe from the DB alone.**
- Delta's public `/v2/history/candles` endpoint (same one `app.crypto_delta.candles.fetch_range` already calls, no authentication, already used in production) was checked directly and has >=1 year of continuous 5m history for every major perpetual tested (BTC, ETH, SOL, XRP, DOGE, ADA, AVAX, LINK, LTC, BCH, AAVE, ARB, APT, NEAR, DOT — all returned a full 2000-candle page a year back with no gaps found in that page). This is used as the data source instead, fetched fresh for this study (not stored, not cached, a one-shot read for research).
- Consequence: the backtest universe is a **frozen list of 15 liquid majors**, not the live board's rotating top-20-by-turnover set (that set didn't exist, by construction, a year ago — turnover rotates daily). This is a labelled substitution, not the original ask; it is the only way to get a meaningful walk-forward sample size at all. If this is judged unacceptable, the honest fallback answer is "not enough stored history to backtest the live universe."

## The OB (reused, not re-implemented)
Import `find_zones`, `true_range`, `atr_before`, `swing_levels`, `vwap_series` from `backend/app/services/zone_board.py` — same asset-agnostic numpy-in/numpy-out core the live Crypto Zone Board itself calls. Config values: `CryptoZoneConfig` from `backend/app/services/crypto_zone_board.py` (impulse_atr=1.8, atr_len=14, break_bars=5, back_bars=5), **not** re-derived.
- Impulse: 5-minute candle in the zone's direction, range >= 1.8x ATR(14) of earlier candles, close beyond the prior 5 candles' high (bull) / low (bear). A run of impulse candles counts once.
- Zone: body of the last opposite-colour candle within 5 candles before the impulse.
- No session: zones are evaluated on one continuous candle series per symbol (`start=break_bars+1`, warmup only at the very start of the fetched window — there is no cross-session boundary to avoid, unlike equities).

## Entry, stop, target, exit
One pre-registered entry style only (crypto has no multi-session structure to justify a second style the way equity's "confirmation" variant did; style A was the equity main rule and the one that came closest to viable there):
- **Retest.** After the impulse candle closes, wait up to 12 candles (1 hour of 5m bars) for the first candle trading back into the zone (low <= zone top for longs, high >= zone bottom for shorts). Enter at the zone edge, or at that candle's open if it gaps past the edge. A close beyond the far edge before any retest, or no retest within 12 candles, means no trade.
- Stop: zone far edge minus 0.1x ATR (plus, for shorts) — identical construction to equity and to the live board's own `realistic_reward_risk`.
- R = entry-to-stop distance. Skip the trade if R < 0.15% of price or R > 4% of price (equity used 1.5%; crypto's own `max_distance_pct=4.0` in `CryptoZoneConfig` already establishes that a wider band is the crypto-appropriate scale, not an equity number weakened after the fact).
- Target: **2R fixed, chosen before looking at results** (same choice as equity's main rule). 1R/1.5R/3R reported as a descriptive table only, never used to pick the verdict.
- Time stop: no session close to flatten at, so a **hold-bar cap of 288 candles (24 hours)** substitutes for equity's 15:15 IST flatten — the natural crypto-native "flatten" is a time budget, not a clock time. Scratch (close at the cap price) if neither stop nor target is hit by then.
- One trade per zone; at most one open trade per symbol at a time.
- No lookahead: every decision at bar k uses only bars <= k; a trade's first possible fill is the bar after the decision that triggers it.

## Universe
15 liquid Delta USD perpetuals with >=1 year of continuous public 5m history, fetched fresh for this study: BTCUSD, ETHUSD, SOLUSD, XRPUSD, DOGEUSD, ADAUSD, AVAXUSD, LINKUSD, LTCUSD, BCHUSD, AAVEUSD, ARBUSD, APTUSD, NEARUSD, DOTUSD.

## Costs
`round_trip_cost_pct = 0.118%` from the live `CryptoZoneConfig` (Delta India taker 0.05% + 18% GST, both sides, majors tier — the exact number already computed and justified in the live service file's docstring, not re-derived or loosened). Applied as a flat percentage of notional on entry + exit (no separate slippage line — Delta's own schedule is already the dominant cost at this frequency; equity's extra 2bps/side slippage assumption does not have a crypto-specific justification here and is not invented one).

## Validation plan (fixed before results)
1. Time split: first 70% of the fetched window (chronological) is in-sample, last 30% is out-of-sample. Verdict is decided by the out-of-sample result only.
2. Per rule (long/short/combined): trades, win rate, avg R gross/net, expectancy in bps net, profit factor.
3. Control: for every real trade, 20 random entries on the same symbol/direction drawn from other in-window bars, same stop/target distance (in R) and same max hold. OB must beat this control or it adds nothing.
4. Variants examined (1R/1.5R/3R target, and the board's own "close through far edge" exit) are reported in full, never used to pick the verdict.
5. Result must stay directionally the same (not flip sign on the headline out-of-sample number) with the best 10 trades removed.
6. Everything above decided before running; the only exception permitted is dropping a symbol entirely if its fetched window turns out to have unusable gaps (checked and logged, not silently patched).

## Output locations
- Code: `backend/scripts/crypto_order_block_backtest.py` (new, research-only, not imported by the running app).
- Results: printed table + `reports/2026-12-10-crypto-order-block-backtest-results.json`.
- Report: `reports/2026-12-10-crypto-order-block-backtest.md` — verdict first (edge / no edge / needs more data), then this frozen rules reference, data source, main table, control, caveats.
- A negative_results_registry.md entry is added only if the result is in fact negative/null.
