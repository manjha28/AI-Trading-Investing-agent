# Failed breakout: validation (2025-10-01 to 2026-03-18)

Research only. Decision support, not investment advice. **All results are hypothetical.** No order, nothing deployed.
Rules: `preregistration.md`. Net is per trade at a fixed position size (1 bp = 0.01%). Drawdown is on summed per-trade returns of one position size; it is NOT an account return.

## Short, 2R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 15044 | 34.4 | 4.54 | -38.14 | -44.0 to -31.8 | 0.68 | -12.74 | -11.01 | 5775.0 | 0.96 | 1.12 | 0.38 | 92.0 | 1.25 | 9.6 | +7.06 (1.3 to 13.1) | +10.90 (5.5 to 16.7) |
| P+OI | 8356 | 34.1 | 3.23 | -40.06 | -46.7 to -33.2 | 0.66 | -12.41 | -10.89 | 3359.0 | 0.94 | 1.12 | 0.39 | 94.0 | 1.25 | 9.9 | +3.93 (-2.4 to 10.2) | +8.34 (2.4 to 14.3) |
| P+funding | 7812 | 34.2 | 2.88 | -32.99 | -40.5 to -25.0 | 0.72 | -9.54 | -9.31 | 2601.0 | 0.94 | 1.12 | 0.33 | 96.0 | 1.25 | 9.7 | +10.43 (3.4 to 18.0) | +13.68 (7.0 to 21.4) |
| P+OI+funding | 4269 | 33.6 | 0.19 | -36.14 | -44.7 to -27.0 | 0.7 | -9.23 | -9.17 | 1553.0 | 0.92 | 1.14 | 0.34 | 99.0 | 1.25 | 10.1 | +6.64 (-1.5 to 15.3) | +11.11 (2.9 to 19.7) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 176 | 149 | 14.8 | -39.16 | — (total is negative) | 0 of 7 |
| P+OI | 173 | 130 | 17.7 | -41.91 | — (total is negative) | 0 of 7 |
| P+funding | 159 | 104 | 20.2 | -34.96 | — (total is negative) | 0 of 7 |
| P+OI+funding | 149 | 85 | 29.4 | -39.75 | — (total is negative) | 0 of 7 |

Complete strategy by instrument (summed % of one position, trades). Best five: EVAAUSD +45.8% (73); COAIUSD +32.4% (63); ZROUSD +29.3% (16); GRIFFAINUSD +26.5% (46); IPUSD +23.2% (18). Worst five: ARCUSD -131.7% (180); HANAUSD -118.8% (96); FARTCOINUSD -108.8% (168); HYPEUSD -84.9% (104); PIPPINUSD -74.5% (42).

## Short, 3R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 13913 | 26.9 | 8.63 | -36.44 | -44.3 to -28.4 | 0.73 | -9.92 | -9.39 | 5133.0 | 0.95 | 1.17 | 0.39 | 93.0 | 1.75 | 9.7 | +6.75 (-0.6 to 14.4) | +9.16 (2.1 to 16.3) |
| P+OI | 7993 | 26.8 | 8.51 | -37.15 | -45.5 to -28.4 | 0.72 | -9.66 | -9.37 | 2996.0 | 0.94 | 1.17 | 0.41 | 94.0 | 1.75 | 9.9 | +4.39 (-3.4 to 12.3) | +7.76 (-0.1 to 15.9) |
| P+funding | 7261 | 26.8 | 7.34 | -28.77 | -37.8 to -19.2 | 0.78 | -6.99 | -7.47 | 2129.0 | 0.94 | 1.18 | 0.35 | 96.0 | 1.75 | 9.8 | +14.84 (6.5 to 23.9) | +13.81 (5.9 to 22.4) |
| P+OI+funding | 4095 | 26.4 | 5.43 | -30.97 | -41.8 to -19.8 | 0.77 | -6.61 | -7.29 | 1288.0 | 0.91 | 1.18 | 0.36 | 98.0 | 1.75 | 10.2 | +12.87 (2.9 to 22.8) | +14.24 (4.3 to 24.9) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 176 | 148 | 21.6 | -37.86 | — (total is negative) | 0 of 7 |
| P+OI | 173 | 128 | 20.3 | -39.62 | — (total is negative) | 0 of 7 |
| P+funding | 159 | 103 | 28.2 | -31.49 | — (total is negative) | 0 of 7 |
| P+OI+funding | 149 | 85 | 37.6 | -35.78 | — (total is negative) | 1 of 7 |

Complete strategy by instrument (summed % of one position, trades). Best five: EVAAUSD +105.3% (61); HUSD +54.2% (80); ZROUSD +36.9% (13); COAIUSD +36.4% (61); AUCTIONUSD +32.9% (10). Worst five: HANAUSD -175.1% (92); ARCUSD -144.3% (177); FARTCOINUSD -110.0% (164); HYPEUSD -86.5% (102); AINUSD -62.4% (45).

## Long, 2R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 16044 | 30.8 | -9.96 | -50.85 | -57.6 to -43.7 | 0.55 | -14.29 | -12.13 | 8176.0 | 0.84 | 1.15 | 0.4 | 89.0 | 1.25 | 10.3 | +4.12 (-2.5 to 11.4) | +6.76 (0.1 to 14.0) |
| P+OI | 8024 | 30.5 | -11.7 | -52.28 | -59.8 to -44.1 | 0.53 | -13.61 | -11.84 | 4203.0 | 0.84 | 1.15 | 0.42 | 84.0 | 1.25 | 10.6 | +2.78 (-4.5 to 11.0) | +3.61 (-3.6 to 11.5) |
| P+funding | 10913 | 30.6 | -11.74 | -51.73 | -59.2 to -43.7 | 0.53 | -13.12 | -11.41 | 5669.0 | 0.84 | 1.15 | 0.42 | 86.0 | 1.25 | 10.4 | +4.72 (-2.5 to 12.9) | +7.34 (0.1 to 15.2) |
| P+OI+funding | 5440 | 30.0 | -16.06 | -55.89 | -64.3 to -47.0 | 0.49 | -12.78 | -11.18 | 3044.0 | 0.83 | 1.16 | 0.44 | 82.0 | 1.25 | 10.7 | +1.43 (-6.8 to 10.7) | +1.50 (-6.7 to 10.5) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 181 | 161 | 5.6 | -51.51 | — (total is negative) | 0 of 7 |
| P+OI | 177 | 119 | 5.0 | -53.09 | — (total is negative) | 0 of 7 |
| P+funding | 178 | 147 | 6.1 | -52.42 | — (total is negative) | 0 of 7 |
| P+OI+funding | 172 | 105 | 2.9 | -56.97 | — (total is negative) | 0 of 7 |

Complete strategy by instrument (summed % of one position, trades). Best five: ARCUSD +22.6% (32); HYPEUSD +7.0% (77); SWARMSUSD +6.7% (14); BLURUSD +5.3% (6); RAREUSD +4.0% (2). Worst five: ADAUSD -134.2% (184); ATOMUSD -98.9% (86); PIPPINUSD -86.9% (82); SUIUSD -82.1% (118); DOTUSD -80.0% (171).

## Long, 3R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 15108 | 22.9 | -11.13 | -53.68 | -62.0 to -45.0 | 0.58 | -12.48 | -11.39 | 8180.0 | 0.84 | 1.2 | 0.42 | 90.0 | 1.75 | 10.2 | +2.72 (-5.4 to 11.6) | +6.05 (-2.1 to 14.9) |
| P+OI | 7792 | 22.6 | -13.76 | -55.76 | -64.9 to -46.0 | 0.55 | -12.01 | -11.18 | 4369.0 | 0.84 | 1.21 | 0.44 | 85.0 | 1.5 | 10.6 | +1.25 (-7.9 to 11.1) | +3.59 (-5.8 to 13.6) |
| P+funding | 10324 | 22.7 | -14.24 | -55.31 | -64.1 to -45.8 | 0.56 | -11.96 | -10.86 | 5768.0 | 0.84 | 1.2 | 0.44 | 88.0 | 1.75 | 10.3 | +3.11 (-5.4 to 12.2) | +6.58 (-2.0 to 16.0) |
| P+OI+funding | 5290 | 21.9 | -19.98 | -60.77 | -70.5 to -50.7 | 0.5 | -12.04 | -10.89 | 3224.0 | 0.82 | 1.21 | 0.46 | 82.0 | 1.5 | 10.8 | -2.77 (-12.3 to 7.6) | +0.11 (-9.5 to 10.6) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 181 | 161 | 5.0 | -54.72 | — (total is negative) | 0 of 7 |
| P+OI | 177 | 118 | 9.3 | -57.02 | — (total is negative) | 0 of 7 |
| P+funding | 178 | 147 | 8.8 | -56.37 | — (total is negative) | 0 of 7 |
| P+OI+funding | 172 | 104 | 10.6 | -62.38 | — (total is negative) | 0 of 7 |

Complete strategy by instrument (summed % of one position, trades). Best five: ARCUSD +34.0% (31); HUSD +21.5% (53); AIXBTUSD +7.7% (22); LDOUSD +6.4% (3); SAGAUSD +4.6% (6). Worst five: ADAUSD -136.2% (179); PIPPINUSD -114.8% (78); ATOMUSD -95.6% (86); ALGOUSD -94.9% (124); DOTUSD -94.2% (163).
