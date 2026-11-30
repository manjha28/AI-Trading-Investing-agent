# EPES: decision and run notes (2026-11-30 05:12 UTC, before any code or result)

prachi: "Run EPES with strict structure as the primary random benchmark." The pre-registration and Amendment v2 are unchanged. No entry rule, threshold, cost, size, exit or pass criterion changes.

## Benchmarks
- **Primary ("strict structure"), for "beats random" and the squeeze "at most half" test:** random entries only on signal bars with a confirmed lower high; stop = that lower high + 0.5 x ATR14 at the signal bar; next-bar open; the 25% limit and data conditions apply. Up to 20 per event from the 72h.
- Secondary diagnostic: the causal benchmark of clarification 2. Also diagnostics only: borrowed distance (later information), after the final peak (hindsight), broad (all detected pumps).
- Eligible draws and excluded events are reported. **Insufficient evidence** (not a pass, rules not relaxed) if a version has fewer than 40/15/15 trades with a primary benchmark number, or the squeeze test has fewer than 30 entries.

## Readings of frozen text the code needs
- "Event" highs and open-interest highs are measured from 24h before the event close. An exhaustion signal counts once it has fired anywhere since then.
- Candle volume is in contracts: USD volume = volume x contract value x close.
- Date splits are 60/20/20 of each pump definition's own events.
- Slippage is computed with the 0.50% risk size; the 0.25% size changes equity figures only.
- Run in two stages: train and validation are computed and saved first; the holdout is computed in a second step, once.
