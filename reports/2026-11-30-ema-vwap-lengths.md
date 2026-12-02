# 9 EMA + VWAP retest with 3, 5, 7 and 9 EMA, 3m candles

Supporting datasets (market data and per-variant result files) are retained privately and are not included in this public repository, so these results cannot be reproduced from the repository alone. The script that produced this report is not in the repository either.

Research only. Decision support, not investment advice. **All results are hypothetical.** No order was placed.

**Verdict: no EMA length works.** All four (3, 5, 7, 9) lose before costs or break even at best, and lose about 14 to 15 bps a trade after costs; every 90% interval is entirely below zero.

- Rule: the code of PR #3 (`app/delta_scanner/ema9_vwap.py`), only the EMA length changed: cross of EMA and VWAP, retest within 10 candles, skip if another cross in the previous 20, exit on a close back through the same EMA. No stop, no target.
- Fills at the next candle's open. Costs: Delta taker 0.05% + 18% GST each fill, plus 1 bp slippage each fill (about 13.8 bps a round trip). Funding ignored.
- 3m candles built from Delta 1m history on disk. 90% interval: bootstrap by day. 1 bp = 0.01% of position value.
- BTCUSD: 2023-12-29 to 2026-11-25, 499,704 3m bars (0.0% built from fewer than three 1m bars)
- ETHUSD: 2024-02-06 to 2026-11-25, 489,142 3m bars (0.0% built from fewer than three 1m bars)
- SOLUSD: 2024-04-08 to 2026-11-25, 461,245 3m bars (0.0% built from fewer than three 1m bars)

## All data, three coins pooled

| EMA | trades | gross bps/trade | net bps/trade | 90% interval (net) | win rate | avg minutes |
|---|---|---|---|---|---|---|
| 3 | 9,712 | -1.00 | -14.80 | -15.39 to -14.20 | 14.2% | 9 |
| 5 | 9,286 | -1.00 | -14.80 | -15.47 to -14.13 | 14.6% | 12 |
| 7 | 8,571 | -0.17 | -13.97 | -14.71 to -13.20 | 14.2% | 13 |
| 9 | 7,662 | -0.44 | -14.24 | -15.05 to -13.38 | 13.4% | 15 |

## Last 12 months (from 2025-11-25), three coins pooled

| EMA | trades | gross bps/trade | net bps/trade | 90% interval (net) | win rate | avg minutes |
|---|---|---|---|---|---|---|
| 3 | 3,755 | -0.44 | -14.24 | -15.13 to -13.34 | 12.8% | 9 |
| 5 | 3,635 | -0.62 | -14.42 | -15.42 to -13.35 | 12.7% | 12 |
| 7 | 3,382 | -0.64 | -14.44 | -15.51 to -13.30 | 12.0% | 13 |
| 9 | 3,024 | -1.54 | -15.34 | -16.37 to -14.25 | 11.5% | 14 |

## Last 12 months by coin

| EMA | trades | gross bps/trade | net bps/trade | 90% interval (net) | win rate | avg minutes |
|---|---|---|---|---|---|---|
| 3 BTCUSD | 1,254 | -0.57 | -14.37 | -15.29 to -13.40 | 10.9% | 9 |
| 3 ETHUSD | 1,257 | -1.12 | -14.92 | -16.08 to -13.80 | 11.7% | 9 |
| 3 SOLUSD | 1,244 | +0.38 | -13.42 | -14.95 to -11.79 | 15.9% | 9 |
| 5 BTCUSD | 1,170 | -0.86 | -14.66 | -15.64 to -13.69 | 10.9% | 12 |
| 5 ETHUSD | 1,261 | -1.04 | -14.84 | -16.22 to -13.40 | 13.1% | 11 |
| 5 SOLUSD | 1,204 | +0.05 | -13.75 | -15.71 to -11.57 | 14.1% | 11 |
| 7 BTCUSD | 1,104 | -1.87 | -15.67 | -16.62 to -14.65 | 9.3% | 13 |
| 7 ETHUSD | 1,170 | -0.36 | -14.16 | -15.73 to -12.49 | 12.6% | 13 |
| 7 SOLUSD | 1,108 | +0.29 | -13.51 | -15.56 to -11.28 | 14.0% | 13 |
| 9 BTCUSD | 981 | -0.95 | -14.75 | -15.77 to -13.72 | 10.9% | 14 |
| 9 ETHUSD | 1,062 | -2.79 | -16.59 | -17.96 to -15.09 | 10.8% | 14 |
| 9 SOLUSD | 981 | -0.78 | -14.58 | -16.73 to -12.19 | 12.8% | 14 |
