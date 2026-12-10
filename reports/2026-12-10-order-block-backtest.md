# Order-block zone board vs. open-source detectors, and a backtest (10 Dec 2026)

Hypothetical research on stored data. Decision support, not investment advice. Zones remain context, not signals or orders, per `zone_board.py`'s own disclaimer. **Status: live thread, not closed** — a full-year rerun is in progress; append results here rather than opening a new file. See `negative_results_registry.md` N21 for the token-cheap summary; this file is the detail.

## 1. Mechanism vs. two public open-source detectors
- **Ours** (`backend/app/services/zone_board.py:find_zones`): 5m candle, impulse ≥1.8×ATR(14) closing beyond the prior 5-bar high/low; zone = **body** (open/close) of the nearest opposite-coloured candle within 5 bars before the impulse; status fresh → tested → mitigated from later closes only.
- **tredye-noti** (`github.com/rohitprasad-code/tredye-noti`, marketed as an open-source alternative to the paid site order-block.com): 7-bar structure window, 1-3 candle impulse, **wick**-based zone.
- **joshyattridge/smart-money-concepts** (most-used open-source Python ICT/SMC lib): order block gated on a confirmed **swing-point crossing** (not just a local breakout), zone = most-extreme-wick candle in the leg, **wick**-based.
- Both reference detectors are reconstructions from fetched public source/docs, not byte-verified ports — treat their numbers as directionally right, not exact.

## 2. Code bug found, not yet fixed
`find_zones` (`zone_board.py:99`) scans backward for the zone candle from `i-1` to `max(-1, i-1-back_bars)` with **no floor at `start`**. Since the impulse loop starts at `i >= start`, this can select a zone candle from the **prior session's warm-up bars**, crossing an overnight gap — contradicting the function's own docstring ("earlier candles only warm up ATR and the prior-extreme window"). Fix: clamp to `max(-1, start - 1, i - 1 - cfg.back_bars)`. Independent of the edge question below.

## 3. Data
- **4-day run:** last 4 trading days (4, 7, 8, 9 Dec 2026), 54 of 66 F&O-equity symbols (12 had no stored 1m bars), pulled read-only from the `nexus-vm` production Postgres (sudo-scoped, read-only COPY, approved for this purpose; no writes, no restarts).
- **Full-year run:** ~66 symbols, ~4.16M 1-minute bars, 13 months — in progress as of this writing; append results below when it lands.
- Raw CSVs and scripts currently live only in the session scratchpad (not committed, not persistent across machines). If this thread continues, promote the final scripts into `backend/scripts/` so they survive.

## 4. Formation-level hit-rate (strict: favorable move ≥0.3% within a fixed horizon, from zone formation, whole population)
| Detector | n | 5m | 15m | 30m | 60m |
|---|---|---|---|---|---|
| Ours | 689 | 42.1% / −0.023% | 47.1% / −0.020% | 50.4% / +0.010% | 48.8% / −0.003% |
| tredye-noti | 958 | 28.5% / −0.049% | 39.9% / −0.061% | 45.1% / −0.032% | 46.6% / −0.036% |
| SMC | 703 | 41.6% / −0.018% | 45.2% / −0.019% | 49.8% / +0.015% | 51.9% / +0.033% |

Bullish beat bearish at every horizon, every detector — tracked the universe's own drift that week (34/54 symbols up over the window; per-day breadth varied, e.g. 9 Dec was 21 up/33 down). Read as market regime, not detector skill.

## 5. Board-displayed-only subset (nearest non-mitigated zone, ≤3% distance — the actual UI filter)
Barely different from the full population (662/689, 851/958, 603/703 events) — the display filter removes almost nothing, because most zones already are the nearest unmitigated one the moment they form.

## 6. Loose directional match (did price ever move favorably at all, any size, before failing/data end)
| Detector/direction | Loose win% |
|---|---|
| Ours bullish / bearish | 81.8% / 74.6% |
| tredye-noti bullish / bearish | 78.1% / 78.9% |
| SMC bullish / bearish | 83.1% / 82.6% |

Real effect, not an illusion — but 64-75% of zones that **eventually fail** also show favorable wiggle first, and the median peak favorable move among "it worked" cases is only 0.74%. Direction is often right; magnitude/timing is what fails. This reconciles "the chart looks like it always works" (true, loosely) with "no tradeable edge" (also true, strictly) — a zone's displayed status (fresh/tested) is close to tautological for "hasn't failed yet," not predictive of a tradeable move.

## 7. Concrete day-trade simulation (entry at board display, stop at the zone's own invalidation edge, target at the nearest swing R/S level — i.e. actually using R1/R2/S1/S2)
1,486 simulated trades across 3 detectors × 8 variations (baseline, checks≥4/5, VWAP-side, S/R confluence at 0.3%/0.5%, trend-alignment, combo). **Every one of the 24 cells is net-negative after a 0.10% round-trip cost**, best case −0.003% before cost (essentially flat), −0.10% after.

**Structural finding, not a filter problem:** win rate looks good everywhere (52-63%) but `avg_R` is at or below zero almost everywhere — the stop (zone's own invalidation edge) tends to be about as far or farther than the distance to the nearest swing R/S target. That's a high-win-rate/negative-expectancy shape baked into "stop at zone edge, target at nearest level," not noise. "Quality" filters (trend-align, combo, checks≥4) make it **worse**: they push win rate to 59-63% while pushing `avg_R` further negative — selecting for trades that win more often by less and lose less often by more.

**Worth re-testing on the full-year data (not yet done):** whether a reward:risk-aware target rule (require R2/S2, or a fixed R-multiple, instead of "nearest level") flips `avg_R` positive, before touching any win-rate filter.

## 8. Verdict so far
No demonstrated, cost-covering, regime-independent edge in any of the three detectors at 4-day sample size. The "it looks too good" impression when eyeballing the live board comes from three measured, non-mysterious effects: (a) only non-mitigated zones get the primary display slot and failed ones are drawn faded/dashed, (b) ~75-83% of zones do drift the right way eventually (real, just not reliably fast/far/timely enough), (c) single-day breadth skew makes whichever side of the board matches that day's trend look sharp.

## 9. Open threads
- [x] Full-year regime breakdown — done, see §10
- [x] "Next-candle confirmation" (enter at impulse candle high, exit when next candle is 3.0-3.5x ATR) — done, see §11. **Pure hindsight artifact, not an edge.**
- [ ] Reward:risk-aware target rule test (idea from §7, not yet run)
- [ ] Fix the session-boundary bug in §2 (not yet applied to code)
- [ ] Promote scratchpad scripts into `backend/scripts/` if this thread continues past this session

## 11. "Wait for a monster confirmation candle" — looks great, is pure hindsight bias
Tested literally: buy at the order-block impulse candle's high, sell at the immediately-following 5m candle's high, counted ONLY when that next candle's range is 3.0-3.5x the impulse ATR. Full year, 63 symbols, 35,375 base signals.

| Construction | n | win% after cost | mean after cost |
|---|---|---|---|
| Hindsight version (filter + exact-high fill) | 1,112 (3.1% of signals) | 57.0% | **+0.042%** |
| Same filter, fully causal (entry = open 2 bars after impulse, exit = close later, same horizons as everywhere else) | 1,112 | 48-51% | **−0.010% to −0.023%** |
| No filter at all, same causal entry/exit timing | 35,373 | 48-49% | **+0.001% to +0.004%** (before cost; negative after) |

The hindsight version looks like a real edge for two reasons that both disappear under honest accounting: (1) you can't know in advance which 3.1% of signals will be followed by a monster candle — selecting only those after the fact is survivorship on the lucky tail; (2) "sell at the exact high" of a candle you also used to decide whether to count the trade isn't an achievable fill. Once both are removed, the "confirmed" group is statistically indistinguishable from (slightly worse than) trading every signal with no filter at all. **Do not use this construction as evidence of an edge — it is the textbook shape of a hindsight-biased backtest.**

## 10. Full-year confirmation (13 months, Dec 2025 – Dec 2026, 63 symbols, 4.16M 1-minute bars)
Same read-only VM pull, same three detectors, same methodology as §4-6, now at real sample size (35k-54k signals per detector instead of ~700-960). **Every 4-day finding holds, with no exceptions:**

| Detector | n (formation) | hit h=30m | mean h=30m | hit_after_cost h=30m | mean_after_cost h=30m |
|---|---|---|---|---|---|
| Ours | 35,396 | 47.3% | −0.0068% | 36.8% | −0.1068% |
| tredye-noti | 53,703 | 42.1% | −0.0674% | 31.8% | −0.1674% |
| SMC | 39,058 | 47.5% | −0.0076% | 35.7% | −0.1076% |

- **Board-displayed-only** subset is statistically identical to the full population at this scale too (e.g. ours 34,054 vs 35,396 events) — confirms §5 was not a 4-day fluke.
- **Loose directional match** (any favorable move before failing): ours 79.3%, tredye-noti 77.0%, SMC 86.4% — same order of magnitude as the 4-day number (75-83%), now rock solid. Mitigated share is 93-95% across all three: the overwhelming majority of zones do eventually fail: 5-7% survive as "fresh" through the whole window.
- **Monthly regime breakdown (ours) is the key new finding a longer window could show:** hit rate stays in a tight 43-51% band in **every one of 13 months**, including a historic crash month (March 2026, universe mean −8.85%, zone hit rate actually the *highest* at 51.4%) and a historic rally month (April 2026, universe mean +5.21%, zone hit rate the *lowest* at 43.4%). Hit rate does **not** track the regime in a simple way — ruling out "it only works when trending" as a rescue story. After-cost mean return is negative in essentially every month, every detector.
- tredye-noti is now conclusively the weakest of the three at scale (consistently worse hit rate and consistently more negative mean, before and after cost, every horizon).

**Verdict, upgraded from provisional to settled at this sample size:** no detector shows a tradeable, cost-covering edge, in any direction, in any of 13 months. This is no longer a small-sample artifact question.
