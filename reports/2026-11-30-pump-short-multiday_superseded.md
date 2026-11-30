# Multi-day pump short on Delta (30 Nov 2026)

**SUPERSEDED. This run had two faults (dollar volume ignored the contract value; confirmation C4 read the next hour's funding). See `2026-11-30-pump-short-multiday.md`.**

**Verdict: stop shorting pumps. None of the 48 versions passes the rule set before the run.** Many were positive, but not by enough to rule out luck, and the worst trades lost 40-78% of the position.

Research only; hypothetical. No order, no live setting, no deploy. Design: `2026-11-30-pump-short-multiday-preregistration.md`.

## EVAAUSD, 30 Nov 04:39 UTC (read-only snapshot)
| | |
|---|---|
| Price | 11.64, +628% in 24h |
| 24h volume / open interest | $234M / $1.43M |
| Funding | +0.182% every 4h (about 398% a year): shorts are being paid |
| Spread / bids within 0.5, 1, 2, 5% | 6 bps / $0.80M, $1.22M, $1.36M, $1.37M |
| Market short $50, $200, $1,000 | fills fully, about 3 bps from mid |
| Product | live, not reduce-only, max leverage 20x |
| Liquidation of a short | 1x +97.5%, 2x +47.5%, 3x +30.8%, 5x +17.5%, 10x +7.5%, 20x +2.5% |
| Confirmations then | C1 no, C2 no (peak 2h old), C3 yes, C4 yes: no confirmed top |

**Nexus could fill a $200 short easily; to survive a further doubling it needs about 1x or less.**

## Data
Delta only, stored on the VM, 15m made into 1h, to 25 Nov 2026 (EVAA's current pump is not included). 138 events on 75 coins, 8 of them delisted. Buckets by largest 24h gain: +100-200% 52, +200-400% 9, +400%+ 4, 3-day-only 73. Split by event: 82/28/28 (validation from 2026-05-07, holdout from 2026-08-09).

## Results
Of 48 versions: positive in train 46, validation 46, holdout 29, all three 27. Only 6 have enough events (40/15/15). Highest deflated Sharpe 0.852 (needs 0.95). Passing: **0**.

Top 10 by training result. Mean, median, worst are **% of the position**, not of the account.
| Version | Train n / mean | Val n / mean | Holdout n / mean | Median | Win % | Worst | Without top 3 | vs random (train+val) | DSR | Funding % | Share paying |
|---|---|---|---|---|---|---|---|---|---|---|---|
| C1|x1.1|c | 54 / 8.37 | 20 / 10.48 | 15 / 7.72 | 11.36 | 58.4 | -58.9 | 5.85 | 8.94 vs 3.5 | 0.562 | -0.709 | 0.51 |
| C1|x1.1|b | 58 / 7.05 | 21 / 0.24 | 17 / 5.55 | 4.06 | 61.5 | -58.9 | 3.78 | 5.24 vs 1.82 | 0.793 | -0.545 | 0.43 |
| C1|x1.1|a | 58 / 6.63 | 21 / 1.44 | 16 / 5.34 | 3.57 | 57.9 | -58.9 | 3.64 | 5.25 vs 0.85 | 0.705 | -0.581 | 0.49 |
| C1+C3+C4|x1.1|b | 44 / 6.02 | 14 / 2.86 | 7 / 12.23 | 3.34 | 63.1 | -30.8 | 4.48 | 5.26 vs 2.07 | 0.852 | 0.095 | 0.37 |
| C1+C3+C4|x1.05|b | 45 / 5.7 | 15 / 3.67 | 9 / 13.52 | 3.13 | 62.3 | -25.2 | 4.85 | 5.19 vs 2.89 | 0.826 | 0.089 | 0.36 |
| C1+C3+C4|x1.1|c | 43 / 5.43 | 14 / 8.75 | 7 / 21.79 | 15.22 | 62.5 | -57.5 | 4.75 | 6.24 vs 3.34 | 0.352 | 0.17 | 0.48 |
| C1+C3|x1.1|b | 50 / 5.24 | 15 / 6.1 | 11 / 12.34 | 2.8 | 61.8 | -33.0 | 4.84 | 5.44 vs 2.1 | 0.715 | -0.485 | 0.47 |
| C1+C3+C4|x1.1|a | 44 / 5.08 | 14 / 6.08 | 7 / 21.67 | 3.46 | 63.1 | -30.8 | 5.49 | 5.32 vs 0.9 | 0.714 | 0.113 | 0.43 |
| C1+C3+C4|x1.05|a | 45 / 4.89 | 15 / 6.67 | 9 / 21.37 | 3.45 | 63.8 | -25.2 | 5.95 | 5.33 vs 1.37 | 0.696 | 0.097 | 0.43 |
| C1|x1.05|c | 58 / 4.82 | 20 / 9.34 | 17 / -0.19 | -0.8 | 49.5 | -58.9 | 2.05 | 5.98 vs 3.5 | 0.239 | -0.509 | 0.46 |

**Closest to passing:** `C1|x1.1|c` (close below the big pump candle's middle, stop 10% above the peak, exit after 7 days): +8.4% / +10.5% / +7.7%, 89 trades, no coin above 19% of profit, better than random. It fails only the deflated Sharpe (0.56). At the survival size each position was about 1.4% of the account, so its whole two-year result is about $908 on $10,000.

Random entries on the same pumps were also positive on average: much of the gain is that pumps fall, not that the confirmation finds the top.

## Squeeze table: the 15 worst trades
| Coin | Event | Entry | Peak after | Rise against | Loss on position | At 5x | At 10x | At 25x |
|---|---|---|---|---|---|---|---|---|
| BLESSUSD | 2026-08-02 | 0.0137722 | 0.02535 | +84.1% | -78.0% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| MUSD | 2025-08-30 | 0.650866 | 1.1388 | +75.0% | -63.8% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| AINUSD | 2026-10-03 | 0.0400225 | 0.06575 | +64.3% | -58.9% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| AIAUSD | 2025-11-04 | 2.02149 | 3.2338 | +60.0% | -58.9% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| AKEUSD | 2026-09-16 | 0.0207965 | 0.0345568 | +66.2% | -58.3% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| DOGSUSD | 2026-05-05 | 5.47047e-05 | 9.39e-05 | +71.6% | -57.5% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| ZKUSD | 2025-11-02 | 0.0545254 | 0.08429 | +54.6% | -52.0% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| EVAAUSD | 2025-10-16 | 3.80758 | 6.0203 | +58.1% | -51.4% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| XANUSD | 2026-03-15 | 0.0104113 | 0.0155 | +48.9% | -48.3% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| EVAAUSD | 2026-11-15 | 3.21807 | 4.8488 | +50.7% | -46.8% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| JCTUSD | 2026-10-24 | 0.00601849 | 0.00872 | +44.9% | -43.9% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| GRIFFAINUSD | 2025-04-23 | 0.0516493 | 0.07361 | +42.5% | -42.4% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| HANAUSD | 2026-01-21 | 0.0227528 | 0.03321 | +46.0% | -42.4% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| GOATUSD | 2025-05-09 | 0.143678 | 0.20426 | +42.2% | -40.9% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |
| MMTUSD | 2026-11-18 | 0.22194 | 0.3169 | +42.8% | -40.5% | liquidated, margin lost | liquidated, margin lost | liquidated, margin lost |

"liquidated" means the margin would have been lost before the stop. **Every one of these 15 would have been wiped out at 5x or more.** With survival sizing none was liquidated.

## Funding
Mean per trade ranged from -0.709% to 0.245% of the position across versions (negative = the short paid). About half of trades paid funding on balance (median across versions 50%).

## Known fault, found after the run
Delta's candle volume is in **contracts**. The slippage model treated it as coins. Only 23 of the 138 events are on coins where those are the same. For the 107 events with contracts of 10 or more, slippage was **overstated** (results are a little too low); for 8 events with 0.1 contracts it was understated. Orders were about $150, so the effect is small, and the versions fail on sample size and deflated Sharpe, which it does not change much. It has not been rerun: that needs prachi's approval.

## Other limits
Under two years of data; the last months were seen in earlier pump work; last price stands in for mark price; deflated Sharpe counts only these 48 versions, which is generous.

## Next step
Stop shorting pumps. Do not add a scanner.
