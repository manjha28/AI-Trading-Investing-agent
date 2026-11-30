# EPES: pre-run clarifications (30 Nov 2026, before any EPES code or result)

The pre-registration is not edited. These fix details it left open; they take effect only if prachi approves them with the run.

## 1. Random benchmark: what is identical
Same as EPES: next-bar-open entry; risk 0.25% / 0.50% sizing; taker fee + GST; the same slippage formula and floors, computed on the random bar's own volume; actual funding with the same missing-value rule; gap-aware stops; exits X1-X7; the 7-day limit. Also applied to random bars, as execution and data conditions: the 500,000 volume floor, no missing bar in 24h, funding and open interest not older than 12h. Not applied: the score, exhaustion and structure rules, because they are what is being tested.

**Stop (primary): the same percentage distance** as the strategy's own stop on that event: random stop = random entry x (1 + d), d = (strategy stop / strategy entry) - 1. A random bar often has no lower high, so the structural rule cannot be applied to it.
- X7 (breakdown level reclaim): the level is placed at the same percentage distance from the random entry as from the strategy's entry.
- Same d means the same position size, and the same 1R for the "before 1R" squeeze measures.

**Sensitivity, never used for a verdict:**
- S1: random stop from the structural rule (latest known pivot high below the event peak + 0.5 ATR), only on bars where one exists.
- S2: random bars drawn only after the event's final peak. This uses hindsight, for the benchmark only.

**Draws:** 20 bars of the same entry timeframe without replacement from the 72h after the event (all of them if fewer are eligible); fixed seed 11. Events with no eligible random bar are counted and left out of the paired comparison. One number per event (mean of its draws); paired difference per event; 10,000-draw cluster bootstrap over events, with the same-day sensitivity.

**Limitations that remain**
- d comes from a strategy entry that may be later than the random bar: the benchmark's stop uses later information.
- Random bars include times when the coin is still climbing, which raises their squeeze rate. This makes "at most half of random" easier to meet; the separate "under 10%" limit is the guard, and S2 shows how much of the gap is just timing.
- The comparison covers only events where EPES traded.

## 2. History-length groups (reporting only; no rule changes)
By usable candle history in the window:

| Group | Instruments | live / delisted |
|---|---|---|
| over 12 months | 156 | 146 / 10 |
| 3 to 12 months | 84 | 74 / 10 |
| under 3 months | 25 | 21 / 4 |
| not usable | 23 | 21 / 2 |

For each group: instruments, pump events, qualifying trades and results, for A and B. Also shown by history available **before each event**, since an old coin's early pumps had little behind them. Short-history groups are weaker evidence and cannot support a conclusion on their own; any group under 30 trades is marked too small.
P5 and E6 need 30 days of earlier data; with less, they cannot fire.

## 3. Disclosure
The multi-day pump run (separate, authorised) printed partial progress lines that I saw while checking on it, before writing this. EPES's frozen rules were set before that, and nothing here is derived from them.
