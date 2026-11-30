# Failed breakout: train (2024-12-01 to 2025-09-30)

Research only. Decision support, not investment advice. **All results are hypothetical.** No order, nothing deployed.
Rules: `preregistration.md`. Net is per trade at a fixed position size (1 bp = 0.01%). Drawdown is on summed per-trade returns of one position size; it is NOT an account return.

## Short, 2R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 28189 | 33.8 | 1.8 | -40.7 | -45.5 to -35.5 | 0.63 | -12.9 | -11.07 | 11523.0 | 0.97 | 1.12 | 0.4 | 86.0 | 1.25 | 9.9 | +6.46 (1.4 to 11.9) | +12.42 (7.9 to 17.3) |
| P+OI | 15526 | 34.1 | 3.33 | -40.02 | -45.3 to -34.4 | 0.64 | -11.96 | -10.6 | 6243.0 | 0.99 | 1.12 | 0.42 | 86.0 | 1.25 | 9.9 | +6.82 (1.3 to 12.5) | +12.66 (7.7 to 17.9) |
| P+funding | 16855 | 33.8 | 0.85 | -38.56 | -44.1 to -32.4 | 0.65 | -10.83 | -9.88 | 6559.0 | 0.96 | 1.12 | 0.38 | 87.0 | 1.25 | 10.2 | +6.83 (1.1 to 12.9) | +12.41 (7.2 to 18.0) |
| P+OI+funding | 9068 | 34.3 | 2.46 | -37.71 | -43.9 to -31.1 | 0.66 | -9.95 | -9.37 | 3457.0 | 0.99 | 1.12 | 0.4 | 87.0 | 1.25 | 10.4 | +8.31 (2.0 to 14.8) | +13.17 (7.4 to 19.3) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 147 | 139 | 11.5 | -41.38 | — (total is negative) | 0 of 10 |
| P+OI | 146 | 131 | 11.5 | -40.95 | — (total is negative) | 0 of 10 |
| P+funding | 144 | 118 | 11.0 | -39.48 | — (total is negative) | 0 of 10 |
| P+OI+funding | 142 | 104 | 16.3 | -38.83 | — (total is negative) | 0 of 10 |

Complete strategy by instrument (summed % of one position, trades). Best five: ALTUSD +22.2% (7); BIDUSD +18.7% (62); NEIROUSD +18.4% (50); TSTUSD +17.2% (40); OMUSD +14.9% (65). Worst five: PEPEUSD -199.6% (258); AVAAIUSD -169.0% (135); ALGOUSD -158.2% (229); POPCATUSD -152.2% (262); FARTCOINUSD -144.8% (278).

## Short, 3R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 26293 | 26.1 | 3.97 | -40.82 | -47.6 to -33.9 | 0.67 | -9.97 | -9.39 | 10771.0 | 0.98 | 1.17 | 0.42 | 86.0 | 1.75 | 9.9 | +6.69 (-0.2 to 13.7) | +12.04 (6.0 to 18.6) |
| P+OI | 14914 | 26.6 | 6.06 | -39.61 | -46.6 to -32.1 | 0.68 | -9.41 | -9.03 | 5923.0 | 0.99 | 1.17 | 0.44 | 86.0 | 1.75 | 9.9 | +8.13 (0.9 to 15.6) | +13.11 (6.8 to 20.2) |
| P+funding | 15928 | 26.3 | 4.04 | -36.83 | -44.4 to -28.8 | 0.7 | -8.1 | -8.11 | 5989.0 | 0.97 | 1.17 | 0.4 | 87.0 | 1.75 | 10.3 | +9.50 (1.8 to 17.7) | +14.12 (7.0 to 21.8) |
| P+OI+funding | 8788 | 27.1 | 7.04 | -34.42 | -42.6 to -26.0 | 0.72 | -7.3 | -7.58 | 3123.0 | 0.99 | 1.17 | 0.42 | 87.0 | 1.75 | 10.4 | +11.84 (3.9 to 19.9) | +15.84 (8.4 to 23.7) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 147 | 138 | 16.7 | -41.57 | — (total is negative) | 0 of 10 |
| P+OI | 146 | 131 | 19.8 | -40.63 | — (total is negative) | 0 of 10 |
| P+funding | 144 | 117 | 20.5 | -37.85 | — (total is negative) | 0 of 10 |
| P+OI+funding | 142 | 103 | 22.3 | -35.73 | — (total is negative) | 0 of 10 |

Complete strategy by instrument (summed % of one position, trades). Best five: PNUTUSD +38.8% (60); BAKEUSD +35.1% (7); AIXBTUSD +29.4% (23); MEUSD +28.7% (1); TSTUSD +26.8% (38). Worst five: PEPEUSD -179.2% (247); AVAAIUSD -171.5% (131); AI16ZUSD -153.1% (155); ALGOUSD -146.5% (222); POPCATUSD -122.1% (260).

## Long, 2R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 29698 | 31.8 | -2.89 | -43.87 | -49.8 to -37.3 | 0.58 | -11.0 | -10.64 | 13133.0 | 0.87 | 1.15 | 0.41 | 86.0 | 1.25 | 9.6 | +5.70 (-0.4 to 13.3) | +8.68 (2.7 to 15.6) |
| P+OI | 15253 | 31.0 | -5.88 | -46.76 | -51.9 to -41.5 | 0.55 | -12.94 | -11.13 | 7179.0 | 0.84 | 1.16 | 0.43 | 83.0 | 1.25 | 9.7 | +3.12 (-2.0 to 8.4) | +5.80 (0.4 to 11.0) |
| P+funding | 19114 | 32.9 | 2.39 | -37.9 | -43.9 to -31.0 | 0.62 | -9.24 | -9.53 | 7346.0 | 0.91 | 1.14 | 0.42 | 84.0 | 1.25 | 9.6 | +12.87 (6.7 to 20.9) | +15.50 (9.2 to 22.9) |
| P+OI+funding | 9745 | 32.2 | -0.39 | -40.57 | -46.4 to -34.5 | 0.59 | -10.51 | -9.8 | 3998.0 | 0.88 | 1.15 | 0.43 | 81.0 | 1.25 | 9.9 | +9.07 (3.4 to 15.4) | +13.21 (7.4 to 19.3) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 148 | 141 | 4.3 | -44.34 | — (total is negative) | 0 of 10 |
| P+OI | 147 | 127 | 3.9 | -47.33 | — (total is negative) | 0 of 10 |
| P+funding | 148 | 134 | 6.0 | -38.56 | — (total is negative) | 0 of 10 |
| P+OI+funding | 146 | 117 | 6.0 | -41.18 | — (total is negative) | 0 of 10 |

Complete strategy by instrument (summed % of one position, trades). Best five: SOLVUSD +14.0% (12); MEUSD +8.7% (1); SAGAUSD +8.6% (5); MUSD +7.0% (30); GALAUSD +6.4% (9). Worst five: SHIBUSD -229.2% (217); PEPEUSD -179.4% (236); ALGOUSD -175.9% (307); ATOMUSD -121.5% (198); FLOKIUSD -114.6% (146).

## Long, 3R

| variant | trades | win % | gross bps | net bps | net 90% CI | PF | Sharpe | Sortino | max DD (% of one position) | MFE R (median) | MAE R (median) | cost/R (median) | stop bps (median) | hours (median) | exit in entry candle % | vs random, same stop/target | vs random, same holding |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P | 27631 | 24.1 | -3.9 | -46.72 | -53.6 to -39.8 | 0.61 | -10.6 | -9.85 | 13034.0 | 0.88 | 1.2 | 0.43 | 87.0 | 1.5 | 9.5 | +4.08 (-2.6 to 11.6) | +8.13 (1.1 to 16.0) |
| P+OI | 14832 | 23.4 | -6.06 | -48.56 | -55.2 to -41.8 | 0.58 | -11.23 | -10.23 | 7270.0 | 0.84 | 1.21 | 0.45 | 83.0 | 1.5 | 9.7 | +2.06 (-4.2 to 8.5) | +5.31 (-1.1 to 11.7) |
| P+funding | 17897 | 24.9 | 1.12 | -40.71 | -47.8 to -33.2 | 0.65 | -8.83 | -8.84 | 7403.0 | 0.91 | 1.2 | 0.44 | 85.0 | 1.5 | 9.5 | +11.71 (4.8 to 19.9) | +15.04 (7.4 to 23.5) |
| P+OI+funding | 9479 | 24.3 | -1.44 | -42.98 | -50.0 to -35.5 | 0.61 | -9.46 | -9.16 | 4139.0 | 0.88 | 1.2 | 0.46 | 82.0 | 1.5 | 9.9 | +8.47 (1.9 to 16.0) | +13.26 (6.3 to 20.7) |

Contribution and stability:

| variant | instruments traded | with 10+ trades | of them positive % | net without 3 best trades, bps | largest instrument share of profit % | months positive |
|---|---|---|---|---|---|---|
| P | 148 | 140 | 5.0 | -47.44 | — (total is negative) | 0 of 10 |
| P+OI | 147 | 127 | 4.7 | -49.4 | — (total is negative) | 0 of 10 |
| P+funding | 148 | 134 | 5.2 | -41.65 | — (total is negative) | 0 of 10 |
| P+OI+funding | 146 | 117 | 5.1 | -43.77 | — (total is negative) | 0 of 10 |

Complete strategy by instrument (summed % of one position, trades). Best five: MUSD +19.4% (30); SOLUSD +19.1% (233); GALAUSD +14.7% (9); SAHARAUSD +8.9% (2); DEEPUSD +7.2% (9). Worst five: SHIBUSD -228.0% (207); ALGOUSD -178.5% (301); PEPEUSD -173.7% (229); ATOMUSD -126.2% (192); FLOKIUSD -115.0% (143).
