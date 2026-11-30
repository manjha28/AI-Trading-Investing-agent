# Confirmation lab on Delta candles (30 Nov 2026)

**Verdict: nothing survives. Stop this family.** 614 of 8,424 versions pass the basic rule, but none comes close to the luck test (highest deflated Sharpe among them 0.078; 0.95 needed).

Research only; hypothetical; no order, no live change, no deploy. Design: `2026-11-30-confirmation-lab-preregistration.md`.

## Data
Delta 15m stored on the VM, from 2024-12-01, resampled to 30m, 1h, 4h, 1d. 140 coins with a year or more; 64 dropped for short history, 1 for gaps (RUNE). Fixed split: train to 2025-11-30, validation to 2026-05-31, holdout from 2026-06-01. Funding, open interest and order-book history were not used. Setups needing more history than exists produced nothing (R3 on 1d).

## Survivors at each stage
| Stage | Versions |
|---|---|
| Tried | 8,424 |
| Train and validation positive | 1,613 |
| ...and positive in bull and bear | 1,302 |
| ...and holdout positive | 614 |
| of those, better than random filtering (p < 0.05) | 221 |
| of those, positive without the 3 best trades | 612 |
| Deflated Sharpe > 0.95 | **0** |

Baseline only (the original 30m and 1h setups, filters and exits): 116 of 1,152 pass the basic rule, none the luck test. The extra filters, exits and timeframes did not change the verdict.

## Why so many "pass" yet none counts
- 582 of the 614 are shorts, and 42 are shorts with **no filter at all**. Shorting these coins paid on average over this window; the confirmations are not the reason.
- With thousands of versions, the best-looking ones are expected by chance.

## 10 best by training result (mean net, bps per trade; n in brackets)
| Version | Train | Validation | Holdout | Bull / bear | Deflated Sharpe | Random p |
|---|---|---|---|---|---|---|
| 1d PS15 S C2 X3R | 1297.6 (111) | -55.1 (86) | -920.3 (78) | 1164.3 / -137.1 | 0.139 | — |
| 1d PS15 S C2 X2R | 1124.0 (113) | -138.0 (88) | -904.0 (79) | 991.3 / -131.3 | 0.108 | — |
| 1d PS10 S C2 X3R | 1057.2 (147) | 18.2 (118) | -640.3 (108) | 987.5 / -104.3 | 0.03 | — |
| 1d PS15 S D X3R | 984.4 (160) | -11.6 (125) | -663.1 (112) | 1036.9 / -98.6 | 0.013 | — |
| 1d PS10 S D X3R | 915.3 (184) | 3.0 (147) | -588.6 (148) | 816.1 / 45.5 | 0.007 | 0.0 |
| 1d PS15 S D X2R | 914.9 (161) | -119.1 (129) | -619.9 (113) | 847.3 / -32.3 | 0.014 | — |
| 1d PS10 S D X2R | 901.1 (187) | -114.0 (152) | -494.7 (152) | 613.7 / 198.9 | 0.014 | — |
| 1d PS10 S C18 X2R | 896.4 (101) | -299.8 (111) | -289.3 (136) | 308.8 / 238.6 | 0.061 | — |
| 4h R3 S C16 E8 | 895.0 (107) | -173.7 (295) | 58.7 (164) | 379.2 / -87.9 | 0.81 | — |
| 4h R3 S C16 X3R | 879.3 (107) | -122.4 (292) | 16.3 (161) | 348.2 / -2.1 | 0.752 | — |

The best training results are all 1d or 4h and collapse later, several carried by one coin (SAGA): classic overfitting.

## Medians across all versions (net bps per trade)
| Timeframe | Median | Passing basic rule |
|---|---|---|
| 15m | -20.3 | 6 |
| 30m | -10.7 | 145 |
| 1h | -5.3 | 266 |
| 4h | 12.6 | 145 |
| 1d | -65.7 | 52 |

| Setup | Median | Passing |
|---|---|---|
| SW_all | -20.1 | 101 |
| SW_round | -21.1 | 33 |
| R3 | -3.9 | 265 |
| PS10 | 32.3 | 112 |
| PS15 | 34.9 | 103 |

| Side | Median | Passing |
|---|---|---|
| short | -1.0 | 582 |
| long | -25.0 | 32 |

| Filter | Median | Passing |
|---|---|---|
| F0 | -8.6 | 44 |
| C1 | -15.2 | 3 |
| C2 | -6.5 | 39 |
| C3 | -8.2 | 40 |
| C4 | -19.7 | 5 |
| C5 | -14.8 | 32 |
| C6 | -13.0 | 47 |
| C7 | -13.1 | 7 |
| C8 | -12.0 | 35 |
| S3 | -10.5 | 44 |
| S4 | -13.4 | 27 |
| S5 | -9.2 | 15 |
| C10 | -20.0 | 24 |
| C11 | -9.5 | 17 |
| C12 | -26.0 | 6 |
| C13 | -37.8 | 22 |
| C14 | -12.6 | 34 |
| C15 | -19.1 | 7 |
| C16 | -17.9 | 10 |
| C17 | -8.2 | 40 |
| C18 | -8.8 | 38 |
| A | -21.1 | 5 |
| B | -20.7 | 10 |
| C | -15.6 | 14 |
| D | 1.2 | 35 |
| E | -22.8 | 14 |

| Exit | Median | Passing |
|---|---|---|
| X2R | -16.1 | 65 |
| X3R | -12.7 | 76 |
| XTR | -5.9 | 111 |
| XT24 | -12.3 | 71 |
| XOPP | -19.2 | 12 |
| XPS | -14.1 | 52 |
| E7 | -5.2 | 96 |
| E8 | -8.1 | 74 |
| E9 | -14.7 | 57 |

- **Filters that helped on average** against no filter (F0): few. Only D (a strong move then a turn) has a median above F0 by a clear margin; MACD turning (C2) and volume (C3/C17) are slightly better. Most others are worse.
- **Custom indicators A, B, C, E add nothing** (all below F0). C17 is identical to C3.
- **Exits:** trailing exits (E7 chandelier, 2.5 ATR trail, E8) did best; closing on an EMA20 reclaim did worst.
- **Longs lose** at every timeframe.

## Liquidity grouping: the volume error, separately
The run stored each coin's daily dollar volume without the contract value. It was used by **no signal, cost, split or pass rule**, and no table above is grouped by it, so **no result changes**. Had it been used for size groups, 62 of 135 non-major coins would have been in the wrong third, 12 of them small and large swapped.

## What to distrust
- **Thin coins:** the median coin trades only about $42,000 a day. The design charged 2-4 bps slippage on small coins; real fills would be far worse.
- Three delisted coins (PEPE, ATOM, SHIB) include 1-3 weeks of data after delisting.
- Holdout months were seen in earlier research; the random-filter test draws raw events while results are de-duplicated.
- **Not delivered:** results by coin, by coin-size group and by calendar period for every version. The run did not save per-trade returns; only the best-coin share and monthly means of some versions are in the JSON.

## Next step
Stop this family. No scanner strategy is proposed.

---
## Status: completed negative experiment (closed 30 Nov 2026)
Not to be optimised or extended. Branch head `08cedb59a541` (tag `research-confirmation-lab-final`) holds the code and the full JSON. Pull request 7 stays unmerged: its branch also carries live-order-capable scanner changes from pull request 5.

### How to read the 614 survivors
582 of the 614 are shorts and 32 are longs. Of 216 unfiltered short versions, 42 passed the same basic rule with no indicator at all. This **suggests** a broad short-side effect (these coins mostly fell over the window) rather than a demonstrated indicator edge. It is an inference: no market-neutral or market-adjusted test was run.

### Limitation: reporting that is missing
Per-coin, coin-size-group and calendar-period results at trade level were not produced for each version, because trade returns were not saved. Only the best coin's share, and monthly means for some versions, exist. Nothing about size groups or periods can be concluded from this run.
