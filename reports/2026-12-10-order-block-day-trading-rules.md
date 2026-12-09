# Order-block (Zone Board) day-trading rules — FROZEN before results (10 Dec 2026)

Research only. Nothing live, nothing deployed, no edits to existing app code. These rules are fixed before any backtest result is seen. Anything tried after seeing results goes in a separate "exploratory, not validated" section of the final report, never into this file.

## Data availability (fact, not a tunable rule — stated here so it can't be adjusted after seeing results)
- Local Postgres is **unreachable** (Docker Desktop is not running on this machine). The only reachable store of real Dhan bars is the production VM's Postgres, accessed **read-only** over SSH with sudo (already used and approved earlier in this working session for the same purpose — no writes, no restarts, no job changes).
- `BROKER_DHAN_ENABLED=false` and `DHAN_API_KEY` is a placeholder in `backend/.env` — there is **no live Dhan credential**, so `intraday_backfill` cannot pull further history. The backtest is capped at whatever is already stored: **~13 months** (2025-12-01 to 2026-12-09), not the 2+ years hoped for. This is reported as a limitation, not patched around.
- **No NIFTY/index instrument is stored** (`instrument_kind='index'` returns zero rows for India on the VM). The regime breakdown substitutes the F&O-equity universe's own equal-weighted daily return (already computed earlier this session as a monthly breadth table) in place of "NIFTY above/below its own VWAP." This is a labeled substitution, not the original ask.
- Yahoo 5m fallback (~60 days) is not used as the primary source given the above; if invoked for any reason it is reported as "needs more data," per the original instruction.
- The 8 named stocks (HDFCAMC, PETRONET, HINDALCO, HINDZINC, OFSS, AXISBANK, PNBHOUSING, SBILIFE) are confirmed present in the instrument table. HDFCAMC has 3 instrument rows (likely duplicate listings/series) — the pull must dedupe to one canonical instrument per symbol and say which was kept.

## The OB (reused, not re-implemented)
Import `find_zones`, `true_range`, `atr_before`, `ZoneConfig` from `backend/app/services/zone_board.py`, default config. Candles via `timeframes.aggregate(..., "5m", EQUITY_IN)`, cleaned via `bar_quality.clean_and_validate`, exactly as the board does.
- Impulse: 5m candle in the trade direction, range >= 1.8x ATR(14) of earlier candles, close beyond the high (bull) / low (bear) of the 5 candles before it. A run of impulse candles counts once.
- OB zone: body of the last opposite-colour candle within 5 candles before the impulse.
- Bearish is the exact mirror.
- Same-session zones only. Impulse must close by 14:30 IST. Skip a stock-day where >20% of 5m candles have zero volume.

## Entry, stop, target, exit
Two pre-registered entry styles:
- **A. Retest (main rule).** After the impulse candle closes, wait up to 12 candles (1 hour) for the first candle trading back into the zone (low <= zone top for longs, high >= zone bottom for shorts). Enter at the zone edge, or at that candle's open if it gaps past the edge. No retest within 12 candles, or a close beyond the far edge first, means no trade.
- **B. Confirmation.** Enter at the open of the candle right after the impulse candle.

For both:
- Stop: zone far edge minus 0.1x ATR (plus, for shorts), hard stop inside the candle. Stop takes precedence if a candle touches both stop and target.
- Also report the board's own rule as a variant: exit at the close of the first candle that closes beyond the far edge.
- R = entry-to-stop distance. Skip the trade if R < 0.15% of price or R > 1.5%.
- Targets: 1R, 1.5R, 2R, 3R fixed, plus "next swing level" (`swing_levels`) and "VWAP on the far side." **Main rule uses 2R, chosen before looking at results**; the rest are reported as a table only.
- Time stop: flatten at 15:15 IST. No overnight hold.
- One trade per zone, at most one open trade per stock at a time.
- No lookahead: every decision uses only completed candles; the trade starts on the next fill.

## Universe
All NSE F&O-equity stocks with stored, usable 1-minute bars on the VM (count and exact symbol list to be reported, not assumed), plus the 8 named stocks explicitly (already confirmed present).

## Costs
`backend/app/services/transaction_costs.py` (Dhan NSE intraday schedule), Rs 2,00,000 notional per trade, +2 bps slippage per side on market fills and on stops. Retest entries at the zone edge are also shown with 1 bp entry slippage as a second column. Gross and net reported for everything.

## Validation plan (fixed before results)
1. Time split: first 70% of dates in-sample, last 30% out-of-sample. Verdict is decided by the out-of-sample result only.
2. Per rule (A/B, long/short/combined): trades, win rate, avg R gross/net, expectancy in bps net, profit factor, max drawdown in R, longest losing streak, trades/day.
3. Control: for every real trade, 20 random entries on the same stock/direction/time-of-day window on other sample days, same stop/target % distance. OB must beat this control or it adds nothing.
4. Direct test of the user's chart observation: forward return in trade direction at +3/+6/+12 candles and at 15:15, in bps, vs (a) all candles and (b) same-size big candles that do NOT close beyond the 5-candle high/low (no OB). Medians, means, % positive, bootstrap 95% CI of the difference.
5. Breakdowns: regime (per the substitution above), time-of-day (<10:30, 10:30-13:00, >13:00), impulse volume >=1.5x vs below, zone status fresh vs tested. Report stability across cuts, not just the best cut.
6. Result must stay positive with the best 10 trades removed.
7. Every variant examined is counted and disclosed. Only the pre-chosen main rule (A, 2R, hard stop) decides the verdict; everything else is descriptive.

## Output locations
- Code: `backend/app/research/order_block_day/` (new, research-only, not imported by the app).
- Results: `reports/2026-12-10-order-block-day-trading/` (JSON/CSV).
- Report: `reports/2026-12-10-order-block-day-trading.md` — verdict first (edge / no edge / needs more data), then these frozen rules, data source/window, main table gross vs net, control, forward-return study, breakdowns, caveats.
- A paper-only "OB retest" signal proposal is written ONLY if the main rule is net-positive out-of-sample and beats the control. No live wiring, no deploy.
