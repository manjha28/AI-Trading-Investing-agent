# EPES: pre-run clarification 2 — a random-benchmark stop without later information (30 Nov 2026, before any code or result)

Does not edit the pre-registration or Amendment v2. Replaces the "Stop (primary)" paragraph of `pre_run_clarifications.md`. Thresholds, costs, exits, draws and pass criteria are unchanged.

## 1. Audit: the EPES stop
Frozen text: "Stop: lower high + 0.5 x ATR(14)", no trade if more than 25% away. For one signal:
- **Lower high:** a pivot high (2 bars each side, so known 2 bars later) below the highest high since the event. It is confirmed before the support break, the retest and the entry.
- **ATR(14):** the frozen text does not say at which bar. Fixed here: the simple mean of true range of the 14 entry-timeframe bars ending at the signal bar (the last completed bar before entry).
- **Entry:** the next bar's open. Distance d = stop / entry - 1.
So the strategy's stop uses nothing after the signal bar.

## 2. Primary random benchmark: causal stop
For a random entry at the open of bar r, using only bars up to r-1:
- Reference high = the latest confirmed pivot high below the highest high since the event, if one exists after that highest high; otherwise that highest high so far.
- Stop = reference high + 0.5 x ATR14(r-1). Same costs, sizing rule, exits, 25% limit and data conditions as EPES. If the open is already at or above the stop, or the stop is more than 25% away, that bar is not eligible; draws come from eligible bars and exclusions are counted.
- X7 (reclaim of the breakdown level): the level is the latest confirmed pivot low known at r-1; if there is none, X7 has no level for that draw and only the stop and 7-day limit apply (counted).
- Population unchanged: 20 draws from all eligible bars of the 72h after the event.

**This is not perfectly identical.** Before a lower high exists, a random entry has no lower high to hide behind and uses the running peak instead. The share of draws using each case is reported.

## 3. Comparisons, clearly separated
| Label | Pumps | Random stop | Role |
|---|---|---|---|
| R-primary | pumps EPES traded | causal (section 2) | the only benchmark for "beats random" and the squeeze "at most half" test; paired by event, 10,000-draw clustered bootstrap |
| D1 strict-structure | pumps EPES traded, only bars with a confirmed lower high | identical to EPES | diagnostic: a harder test |
| D2 borrowed distance | pumps EPES traded | EPES's d | diagnostic, **uses later information** |
| D3 after the peak | pumps EPES traded, bars after the final peak | causal | diagnostic, **uses hindsight** to pick bars |
| B broad | all detected pumps, traded or not | causal | diagnostic: does the choice of pump matter; not paired |

No diagnostic can turn a fail into a pass or the reverse. If a diagnostic disagrees with R-primary, the report says so beside the verdict. In particular, if EPES beats R-primary but not D1, the report states that the advantage may come from waiting for a lower high and not from the other conditions.

## 4. What cannot be fixed
- Random entries made while the coin is still climbing have stops just above a rising peak. They may be stopped often, which could flatter EPES; D1 and D3 show how much.
- "Before falling 1R" depends on each trade's own stop distance, which differs between EPES and random entries. The adverse-move shares over the full 7 days, which do not depend on stops, are shown beside them.
