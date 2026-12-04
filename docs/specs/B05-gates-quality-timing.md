# B05: stock research flow, Gates -> Quality -> Timing

Source of truth for the swing, positional and long-term stock verdict. Decision support, not investment advice. Code: `services/stock_verdict.py` (roles and verdict), `pipeline_v2.py` (levels, timing), `gates_v2.py` (liquidity, events), `b05_trail.py` (stage trail, instrument gate, `ml_tiebreak` slot), `multibagger_engine.py` (long-term class).
Flags: the flow is already behind `stock_verdict_enabled` (verdict drives the Daily report and stock page) and `pipeline_v2_enabled` (v2 decision replaces v1). Both default off. The nightly run computes the verdict for the whole universe in shadow regardless and stores it (`stock_verdicts`, `pipeline_v2_shadow`). No new flag.
No LLM or AI score is read anywhere in B05. Missing data is never neutral.

## Stage 1: Gates (all horizons; tradability, not quality)
Each gate is pass, fail or unknown with a reason. A fail gives `avoid`, shown as "not tradable" for instrument and liquidity. An unknown gate caps the horizon at `watch`.
1. Instrument: equity only. ETFs and funds are out (stored kind; ISIN prefix INF as fallback).
2. Data current: the last completed daily bar is the latest session; a forming bar never counts.
3. Liquidity: 20-session median traded value from stored bars. Floors: swing Rs 10 cr, positional Rs 5 cr, long-term Rs 2 cr. Fewer than 15 usable sessions = unknown.
4. Events: no new swing buy from 3 sessions before a results date, ex-date or record date (up to the day).
5. Material negative news (fraud, raid, default, downgrade, auditor or key-management exit, large order loss): swing 5 days, positional 10 days. Long-term: the 24-month governance-event veto.

## Stage 2: Quality (long-term only)
Swing and positional skip it and may be any company (property-tested). Long-term passes only for `multibagger_candidate`, `quality_compounder`, `emerging` (half size), `new_listing` (quarter size, IPO-base breakout only). `watch`, `not_a_fit` -> `not_now`; `avoid` -> `avoid`; `not_assessable` -> watch, never a buy. Valuation V < 30 blocks a long-term buy.

## Stage 3: Timing (all horizons)
Bullish engine read, setup grade A or B, valid v2 ladder (T1 >= 1.5R, headroom, blue-sky rule), regime caps as built (off by default).
Verdict, first match wins: `avoid` -> `not_now` -> `watch` (grade C or an input unknown) -> `buy_on_trigger` -> `buy_now`.
Swing shows `watch` instead of `buy_now` until the forward record shows an edge (`swing_guard`).

## Rank and card
Buy-eligible cards: setup grade, then factor rank. `ml_tiebreak` is null (B06 slot). Confidence is the existing shrunk similar-setup win probability. Each horizon carries `stage_trail.text`, e.g. "Gates: passed. Quality: not used for swing. Timing: waiting for the entry near 1,284 (buy on trigger)."
