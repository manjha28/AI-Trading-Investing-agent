# Order-block (Zone Board) day-trading backtest — verdict (10 Dec 2026)

Research only. Hypothetical. Decision support, not investment advice. Rules frozen before any result in `2026-12-10-order-block-day-trading-rules.md` (committed `f3ce78a`, unchanged since).

## Verdict: NO EDGE

The pre-chosen main rule (entry style A/retest, target 2R, hard stop) is net-negative **both in-sample and out-of-sample**. Out-of-sample combined: 735 trades, 39.0% win rate, expectancy **−4.17 bps/trade net**, profit factor 0.774 (below 1). No target variant, no entry style, no breakdown cut, and no robustness check reverses this.

One genuine finding, consistent with everything found earlier this session: the OB zone **does** carry real, small, statistically-detectable directional information — it beats a random-entry control, and a direct forward-return test finds a tiny positive edge at short horizons. It is simply too small (a few basis points) to clear realistic Indian intraday round-trip costs (which run close to 9-10 bps per the frozen rules' own cost model). Direction is weakly real; magnitude is not enough to trade.

## Data actually used (read the frozen rules file for the constraints that forced this)
63 NSE F&O-equity symbols (the set already established earlier this session — this already included all 8 user-named stocks, confirmed after the fact; a duplicate pull of those 8 from the VM was redundant but harmless, deduplicated on load), 1-minute Dhan bars, 2025-12-01 to 2026-12-09 (~13 months), 4,159,261 bars, pulled read-only from the production VM. 11,267 usable stock-days after the thin/short filters (88 skipped as too short, 0 as thin). No stored NIFTY/index series — regime uses the universe's own equal-weighted daily return, as pre-declared.

## Main table (style A = retest, style B = confirmation; target = 2R, hard stop; full detail in `2026-12-10-order-block-day-trading/main_table.csv`)

| split | style | direction | n | win% | avg_R gross | avg_R net | expectancy bps net | PF net |
|---|---|---|---|---|---|---|---|---|
| in_sample | A | combined | 922 | 37.9 | 0.211 | −0.223 | −4.87 | 0.732 |
| out_of_sample | A | combined | 735 | 39.0 | 0.258 | −0.163 | **−4.17** | **0.774** |
| out_of_sample | A | long | 441 | 36.7 | 0.185 | −0.236 | −5.35 | 0.720 |
| out_of_sample | A | short | 294 | 42.5 | 0.368 | −0.053 | −2.40 | 0.862 |
| out_of_sample | B | combined | 9023 | 21.8 | 0.036 | −0.227 | −9.27 | 0.686 |

Style B (immediate confirmation entry, no retest wait) is worse than style A on every measure, at far higher trade frequency (118.7/day full-sample vs 6.8/day) — paying costs far more often for a worse edge.

## Control (random entry, same stock/direction/time-of-day window, matched stop/target distance)
Real trades (full sample, n=1,657): 38.4% win, mean net **−0.0456%**/trade. Random control (33,140 draws): 25.4% win, mean net **−0.1167%**/trade. **OB beats the control** — the zone is not pure noise — but both are net losers; beating a worse baseline doesn't make the rule profitable.

## Direct test of the user's chart claim (forward return in OB direction, bps, no trade mechanics — just "does price move the expected way")
| horizon | OB mean (n) | all-candles mean (n) | non-OB-big-candle mean (n) | OB vs all, 95% CI | OB vs non-OB, 95% CI |
|---|---|---|---|---|---|
| +3 candles (~15m) | +0.23 (21,680) | −0.17 (727,911) | −0.29 (14,826) | **[0.01, 0.85]** | [−0.14, 1.13] |
| +6 candles (~30m) | +0.37 | −0.13 | −0.18 | [−0.05, 1.02] | [−0.33, 1.43] |
| +12 candles (~60m) | +0.74 | +0.15 | −0.32 | [−0.23, 1.43] | [−0.19, 2.38] |
| 15:15 flatten | +1.16 | +0.27 | −0.71 | [−0.30, 2.01] | **[0.21, 3.64]** |

OB candles are directionally right more often than not (46-49% "hit" rate rises toward 50% as horizon lengthens — still under half, but the mean is positive because of a right-skewed tail of larger favorable moves, same shape found in every earlier test this session). The +3-candle OB-vs-all gap and the end-of-day OB-vs-non-OB gap are the only two comparisons whose 95% CI excludes zero. Real, small, not remotely large enough to fund a round trip.

## Breakdowns (none rescue the result; full detail in `breakdowns.json`)
- Time-of-day: −4.4 to −4.7 bps(as %: −0.044 to −0.047%) net in every window (before 10:30, 10:30-13:00, after 13:00).
- Impulse volume ≥1.5x average: −0.039% vs <1.5x: −0.057% — better, still negative.
- Regime (universe up-day vs down-day): −0.041% vs −0.049% — barely moves.
- Zone status: by construction style A entries are always "tested" (a retest already happened before entry) — style B entries are always "fresh." The fresh/tested comparison is therefore the style A/B comparison above, not a separate cut.

## Robustness
Removing the best 10 trades (of 1,657) makes the mean net return **worse**, not better (−0.0456% → −0.0520%) — the already-negative result is not an artifact of a few lucky outliers propping it up.

## Variants examined (disclosed in full; `all_variants.csv`)
13 target×style combinations (1R/1.5R/2R/3R/swing-level/VWAP-target × retest/confirmation) plus the board's own close-through-far-edge exit rule — every one is net-negative on mean return except 1R/style-A at the loosest target (68.3% win, still −0.013% net because small wins don't cover costs on this many trades). The verdict rests only on the pre-chosen 2R/style-A/hard-stop rule, per the frozen rules; the rest is descriptive, not cherry-picked.

## Caveats and known simplifications
- One-open-trade-per-stock was enforced with a simplified non-overlap approximation (gap on entry bar, not the true main-rule exit bar) — a minor simplification, unlikely to flip the sign of the result given its size.
- Per-day processing with no cross-day ATR warm-up (shared with earlier exploratory work this session).
- 13 months, not 2+ years — the Dhan API key is a placeholder in this environment, so no live backfill was possible; this is a real data-depth limitation, not a modeling choice.
- tredye-noti/SMC alternative detectors from earlier in this session were NOT re-run here — this study is specifically about the Zone Board's own OB rule, trade-ified, per the frozen spec.

## Proposal
Per the frozen rules: a paper-only "OB retest" signal is proposed only if the main rule is net-positive out-of-sample and beats the control. It is net-negative out-of-sample. **No proposal is made.** Nothing should be wired live or deployed on this result.
