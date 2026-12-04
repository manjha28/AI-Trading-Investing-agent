# B05 gates -> quality -> timing: report (4 Dec 2026)

Decision support, not investment advice. Hypothetical results are never real P&L. Flags stay OFF.

## Inventory (Step 0)
Most of B05 already existed. Built before: gates (`gates_v2.py`: liquidity floors, event window, forming-bar drop), quality for long-term only plus class sizes (`stock_verdict.decide`, `multibagger_engine`), verdict order and roles table (`stock_verdict.ROLES`, `decide`), swing watch rule (`swing_guard`), material-news windows 5/10 days (`VerdictConfig.news_material_days`), regime caps (off), nightly whole-universe shadow (`run_universe`, tables `stock_verdicts`, `pipeline_v2_shadow`), property test for "fundamentals never change swing/positional". The ETF/fund exclusion existed only as a universe filter.
Flag: the flow is already behind `stock_verdict_enabled` and `pipeline_v2_enabled` (both off). I added no new flag.

## Built
- `docs/specs/B05-gates-quality-timing.md` (the spec).
- `services/b05_trail.py`: instrument gate (equity only), plain-words `stage_trail` on every horizon card, empty `ml_tiebreak` slot (null; B06).
- `stock_verdict.decide`: an unknown liquidity gate now caps at `watch` (was `avoid`); a failed one stays `avoid`, marked `not_tradable` in the trail. No new verdict value, so Daily report buckets and UI are unchanged.
- Trail and slot are stored in the existing `stock_verdicts.reasons` JSON. No migration.
- Tests: 3 new in `test_stock_verdict.py`; 62 focused tests pass; ruff clean.

## Today's counts (production, shadow verdicts, 4 Dec; 308 stocks)
| horizon | avoid | not_now | watch | buy_on_trigger | buy_now |
|---|---|---|---|---|---|
| swing | 171 | 119 | 18 | 0 | 0 |
| positional | 143 | 142 | 18 | 1 | 4 |
| long-term | 179 | 102 | 27 | 0 | 0 |
Current (v1) vs B05, positional, last 30 h: HOLD->AVOID 122, AVOID->AVOID 75, HOLD->WAIT 49, BUY->WAIT 22, BUY->AVOID 21. So 43 v1 buys are not buys under B05. Swing has no buy by design (7c).

## Why screens disagree (user report)
The Daily report shows v1 (BHARTIARTL 99/100 "Buy now"); the stock page verdict panel shows B05 (BHARTIARTL not_now on all three horizons: swing stop inside one day's range, positional engine neutral, long-term "not a fit"); "Hold" is the holdings advice. Three engines, two of them shadow-flagged. It is fixed only by switching the flags on, which you reserved. Multibagger "Buy zone" for SHARDAMOTR is a class label; B05 says positional buy_on_trigger, swing/long-term not_now.

## 10 audited cards (swing / positional / long-term)
IPCALAB not_now / not_now / not_now (downtrend, neutral, not a quality fit). MBAPL not_now / not_now / avoid (stop inside 1 ATR; T1 only 0.5R; D/E 1.56). LALPATHLAB not_now x3 (neutral; no room below 52-wk high; class watch). HINDZINC not_now x3 (resistance; bearish; class watch). AURUM avoid x3 (liquidity Rs 2.3 cr; CFO vs PAT veto). MAHABANK not_now x3. HONASA not_now / not_now / watch (no room; fundamentals not assessable). GROWW not_now / not_now / watch (same). BHARTIARTL not_now x3. JAMNAAUTO not_now x3.

## Replay (Step 4.2): NOT re-run
No point-in-time replay dataset (7d) exists in the repo and the Codespace has no database. B05's buy-eligibility rules are unchanged from the code behind `grade_calibration.json` (Phase 4b/4c card replay, `simulate_card`), so a new run would repeat it; the stored per-grade net-R intervals there remain the evidence. Long-term has no historical test (NSE quarters start mid-2022); the forward record is the evidence.

## Production check
See bottom section (filled after deploy).

## Added 4 Dec (owner request)
- Frontend shows v2 only (`stock_verdict_enabled`, `pipeline_v2_enabled` on). v1's call stays stored beside it (`v1_recommendation`). Swing stays Watch via new `swing_buy_now_enabled` (off).
- v3 runs in shadow, never shown: v2 with first target 1.2R (v2 1.5), swing stop 0.5 daily ATR (v2 1.0), headroom 0.5R (v2 1.0). Frozen before any result. Stored in `pipeline_v2_shadow.payload.v3`.
- Confidence number is always shown: amber "Early estimate" under 100 past setups, blue "Tested" at 100+, High/Medium/Low only when proven.
- v1 vs v2 so far (22 Nov - 4 Dec, raw price change, overlapping, no costs): positional v1 buy -0.08% (365 signals) vs v2 buy +1.51% (23 signals, 14 stocks) vs all +0.12%. Not statistically settled.
- Not done: Multibagger "Buy zone" chip and the Hold tile still use their own logic; the full backend suite did not finish within 590 s (one order-dependent failure passes alone).

## Production check (4 Dec, commit 7bfed99 on branch b05-gates-quality-timing)
- Deployed with deploy/vm/deploy.sh; /api/v1/healthz ok; migration head unchanged (0084, none added).
- Flags now on: STOCK_VERDICT_ENABLED, PIPELINE_V2_ENABLED (backup of .env at /opt/nexus/.env.bak-b05). SWING_BUY_NOW_ENABLED stays off.
- Shadow verdict run on production: 308 stocks, 181 s (356 s on the rerun, which overlapped other jobs); API container about 490 MB at rest, peak not measured. Result: swing 0 buys; positional 1 buy_now + 1 buy_on_trigger; long-term 0.
- BHARTIARTL stage trail confirmed in the stored verdict (all three horizons not_now, reasons in plain words).
- Live execution unchanged: DHAN_LIVE_EXECUTION_ENABLED=true and DELTA_LIVE_EXECUTION_ENABLED=true (deployment flags, as before); Dhan and Delta both disarmed; execute_live on 0 forward tests, 0 scanners.
- Not verified: the browser pages themselves (only the API/stored data); v3 shadow rows appear after the next research run.
