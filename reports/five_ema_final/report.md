# 5 EMA short: is there a gross edge? (30 Nov 2026)

## Verdict: B, weak or inconclusive: do not develop further until new data arrives

By target: 5R B, 6R B.

Research only. Decision support, not investment advice. **All results are hypothetical.** Gross: no fees, slippage or funding.
Delta India BTCUSD, 2023-12-29 to 2026-11-25; train to 2025-09-26, validation to 2026-04-27. Rules: `preregistration.md`.

## 5R

Check against the earlier engine: 7384 / 7384 trades, mean gross 1.038 / 1.041 bps.

### Test 1: gross quality

| period | trades | gross bps | gross R | PF | win % | max DD (% of one position) | Sharpe | Sortino |
|---|---|---|---|---|---|---|---|---|
| train | 4525 | 0.27 | -0.011 | 1.016 | 17.1 | 36.6 | 0.23 | 0.41 |
| validation | 1470 | 2.73 | 0.0937 | 1.159 | 18.2 | 25.2 | 2.07 | 4.34 |
| final (seen before) | 1389 | 1.76 | 0.1454 | 1.123 | 19.2 | 14.7 | 1.91 | 3.77 |
| all | 7384 | 1.04 | 0.0392 | 1.063 | 17.7 | 36.6 | 0.9 | 1.68 |

### Test 2: random entries (primary: same month and time of day; 1000 simulations, 98.9% of trades placed)

| period | actual bps | random median | random 95th | actual percentile | actual minus median | p (random >= actual) | actual PF | random median PF | PF percentile |
|---|---|---|---|---|---|---|---|---|---|
| train | 0.27 | -2.79 | -1.86 | 100.0 | 3.06 | 0.001 | 1.016 | 0.84 | 100.0 |
| validation | 2.73 | -0.91 | 0.93 | 100.0 | 3.65 | 0.001 | 1.159 | 0.948 | 99.9 |
| final (seen before) | 1.76 | -0.86 | 0.61 | 99.6 | 2.61 | 0.005 | 1.123 | 0.942 | 99.6 |
| all | 1.04 | -2.02 | -1.3 | 100.0 | 3.06 | 0.001 | 1.063 | 0.88 | 100.0 |

### Test 2: random entries (secondary: same day, random time; 1000 simulations, 94.0% of trades placed)

| period | actual bps | random median | random 95th | actual percentile | actual minus median | p (random >= actual) | actual PF | random median PF | PF percentile |
|---|---|---|---|---|---|---|---|---|---|
| train | 0.27 | -1.49 | -0.48 | 99.8 | 1.76 | 0.003 | 1.016 | 0.913 | 99.8 |
| validation | 2.73 | 0.6 | 2.43 | 97.4 | 2.13 | 0.027 | 1.159 | 1.034 | 97.3 |
| final (seen before) | 1.76 | 0.7 | 2.38 | 85.0 | 1.06 | 0.151 | 1.123 | 1.048 | 85.2 |
| all | 1.04 | -0.67 | 0.11 | 100.0 | 1.7 | 0.001 | 1.063 | 0.96 | 100.0 |

### Test 3: without the best trades

**train**

| removed | gross bps | PF |
|---|---|---|
| none | 0.27 | 1.016 |
| best 5 | -0.27 | 0.984 |
| best 10 | -0.71 | 0.958 |
| best 1% of winners (8) | -0.54 | 0.968 |

**validation**

| removed | gross bps | PF |
|---|---|---|
| none | 2.73 | 1.159 |
| best 5 | 1.16 | 1.067 |
| best 10 | -0.03 | 0.998 |
| best 1% of winners (3) | 1.71 | 1.099 |

**final (seen before)**

| removed | gross bps | PF |
|---|---|---|
| none | 1.76 | 1.123 |
| best 5 | 0.7 | 1.049 |
| best 10 | -0.14 | 0.99 |
| best 1% of winners (3) | 1.1 | 1.077 |

**all**

| removed | gross bps | PF |
|---|---|---|
| none | 1.04 | 1.063 |
| best 5 | 0.68 | 1.041 |
| best 10 | 0.4 | 1.024 |
| best 1% of winners (13) | 0.23 | 1.014 |

Months profitable: 20 of 35. Quarters profitable: 8 of 12.

| quarter | trades | gross bps | summed % |
|---|---|---|---|
| 2024Q1 | 611 | -3.25 | -19.9 |
| 2024Q2 | 701 | 0.05 | 0.3 |
| 2024Q3 | 660 | 5.67 | 37.4 |
| 2024Q4 | 665 | -0.52 | -3.4 |
| 2025Q1 | 610 | 0.05 | 0.3 |
| 2025Q2 | 657 | -0.67 | -4.4 |
| 2025Q3 | 636 | 0.04 | 0.3 |
| 2025Q4 | 681 | 5.48 | 37.4 |
| 2026Q1 | 624 | 1.66 | 10.4 |
| 2026Q2 | 565 | 0.91 | 5.2 |
| 2026Q3 | 612 | -1.22 | -7.5 |
| 2026Q4 | 362 | 5.7 | 20.6 |

| month | trades | gross bps | summed % |
|---|---|---|---|
| 2024-01 | 10 | -8.78 | -0.9 |
| 2024-02 | 256 | -9.51 | -24.4 |
| 2024-03 | 345 | 1.56 | 5.4 |
| 2024-04 | 266 | -0.5 | -1.3 |
| 2024-05 | 211 | 0.03 | 0.1 |
| 2024-06 | 224 | 0.72 | 1.6 |
| 2024-07 | 239 | 5.2 | 12.4 |
| 2024-08 | 203 | 12.39 | 25.2 |
| 2024-09 | 218 | -0.07 | -0.1 |
| 2024-10 | 259 | -1.2 | -3.1 |
| 2024-11 | 180 | -0.82 | -1.5 |
| 2024-12 | 226 | 0.51 | 1.1 |
| 2025-01 | 213 | 2.79 | 6.0 |
| 2025-02 | 171 | 4.91 | 8.4 |
| 2025-03 | 226 | -6.2 | -14.0 |
| 2025-04 | 199 | -2.81 | -5.6 |
| 2025-05 | 254 | -3.29 | -8.4 |
| 2025-06 | 204 | 4.66 | 9.5 |
| 2025-07 | 256 | -1.17 | -3.0 |
| 2025-08 | 205 | 2.13 | 4.4 |
| 2025-09 | 175 | -0.62 | -1.1 |
| 2025-10 | 230 | 6.31 | 14.5 |
| 2025-11 | 239 | 8.6 | 20.5 |
| 2025-12 | 212 | 1.08 | 2.3 |
| 2026-01 | 206 | 8.75 | 18.0 |
| 2026-02 | 203 | -4.3 | -8.7 |
| 2026-03 | 215 | 0.49 | 1.1 |
| 2026-04 | 158 | -2.66 | -4.2 |
| 2026-05 | 190 | 3.69 | 7.0 |
| 2026-06 | 217 | 1.08 | 2.3 |
| 2026-07 | 233 | 0.64 | 1.5 |
| 2026-08 | 217 | -2.83 | -6.1 |
| 2026-09 | 162 | -1.72 | -2.8 |
| 2026-10 | 166 | 5.3 | 8.8 |
| 2026-11 | 196 | 6.03 | 11.8 |

## 6R

Check against the earlier engine: 6629 / 6629 trades, mean gross 1.212 / 1.216 bps.

### Test 1: gross quality

| period | trades | gross bps | gross R | PF | win % | max DD (% of one position) | Sharpe | Sortino |
|---|---|---|---|---|---|---|---|---|
| train | 4116 | 0.2 | -0.02 | 1.011 | 14.6 | 38.9 | 0.15 | 0.28 |
| validation | 1300 | 2.54 | 0.1306 | 1.143 | 16.2 | 20.1 | 1.66 | 3.56 |
| final (seen before) | 1213 | 3.23 | 0.1723 | 1.217 | 16.8 | 12.9 | 2.68 | 5.9 |
| all | 6629 | 1.21 | 0.0447 | 1.071 | 15.3 | 38.9 | 0.91 | 1.76 |

### Test 2: random entries (primary: same month and time of day; 1000 simulations, 98.8% of trades placed)

| period | actual bps | random median | random 95th | actual percentile | actual minus median | p (random >= actual) | actual PF | random median PF | PF percentile |
|---|---|---|---|---|---|---|---|---|---|
| train | 0.2 | -3.43 | -2.4 | 100.0 | 3.63 | 0.001 | 1.011 | 0.808 | 100.0 |
| validation | 2.54 | -1.11 | 1.0 | 99.9 | 3.64 | 0.002 | 1.143 | 0.939 | 99.9 |
| final (seen before) | 3.23 | -1.05 | 0.61 | 100.0 | 4.28 | 0.001 | 1.217 | 0.932 | 100.0 |
| all | 1.21 | -2.54 | -1.69 | 100.0 | 3.75 | 0.001 | 1.071 | 0.855 | 100.0 |

### Test 2: random entries (secondary: same day, random time; 1000 simulations, 92.4% of trades placed)

| period | actual bps | random median | random 95th | actual percentile | actual minus median | p (random >= actual) | actual PF | random median PF | PF percentile |
|---|---|---|---|---|---|---|---|---|---|
| train | 0.2 | -2.21 | -1.18 | 100.0 | 2.41 | 0.001 | 1.011 | 0.875 | 100.0 |
| validation | 2.54 | 0.45 | 2.65 | 93.9 | 2.08 | 0.062 | 1.143 | 1.025 | 93.6 |
| final (seen before) | 3.23 | 0.65 | 2.44 | 99.4 | 2.58 | 0.007 | 1.217 | 1.043 | 99.4 |
| all | 1.21 | -1.18 | -0.28 | 100.0 | 2.39 | 0.001 | 1.071 | 0.932 | 100.0 |

### Test 3: without the best trades

**train**

| removed | gross bps | PF |
|---|---|---|
| none | 0.2 | 1.011 |
| best 5 | -0.5 | 0.972 |
| best 10 | -1.07 | 0.939 |
| best 1% of winners (6) | -0.62 | 0.965 |

**validation**

| removed | gross bps | PF |
|---|---|---|
| none | 2.54 | 1.143 |
| best 5 | 0.53 | 1.03 |
| best 10 | -0.85 | 0.953 |
| best 1% of winners (2) | 1.62 | 1.091 |

**final (seen before)**

| removed | gross bps | PF |
|---|---|---|
| none | 3.23 | 1.217 |
| best 5 | 1.62 | 1.108 |
| best 10 | 0.38 | 1.025 |
| best 1% of winners (2) | 2.52 | 1.169 |

**all**

| removed | gross bps | PF |
|---|---|---|
| none | 1.21 | 1.071 |
| best 5 | 0.75 | 1.044 |
| best 10 | 0.38 | 1.022 |
| best 1% of winners (10) | 0.38 | 1.022 |

Months profitable: 19 of 35. Quarters profitable: 8 of 12.

| quarter | trades | gross bps | summed % |
|---|---|---|---|
| 2024Q1 | 567 | -4.83 | -27.4 |
| 2024Q2 | 616 | 1.92 | 11.8 |
| 2024Q3 | 574 | 6.14 | 35.2 |
| 2024Q4 | 627 | 0.48 | 3.0 |
| 2025Q1 | 541 | -1.45 | -7.8 |
| 2025Q2 | 620 | -1.39 | -8.6 |
| 2025Q3 | 586 | 0.1 | 0.6 |
| 2025Q4 | 586 | 4.48 | 26.3 |
| 2026Q1 | 569 | 2.67 | 15.2 |
| 2026Q2 | 496 | 2.23 | 11.1 |
| 2026Q3 | 549 | -0.68 | -3.7 |
| 2026Q4 | 298 | 8.31 | 24.8 |

| month | trades | gross bps | summed % |
|---|---|---|---|
| 2024-01 | 10 | -6.36 | -0.6 |
| 2024-02 | 238 | -11.19 | -26.6 |
| 2024-03 | 319 | -0.04 | -0.1 |
| 2024-04 | 224 | 3.66 | 8.2 |
| 2024-05 | 205 | 0.45 | 0.9 |
| 2024-06 | 187 | 1.45 | 2.7 |
| 2024-07 | 208 | 5.0 | 10.4 |
| 2024-08 | 169 | 14.39 | 24.3 |
| 2024-09 | 197 | 0.26 | 0.5 |
| 2024-10 | 242 | -0.33 | -0.8 |
| 2024-11 | 165 | -2.35 | -3.9 |
| 2024-12 | 220 | 3.5 | 7.7 |
| 2025-01 | 219 | -1.02 | -2.2 |
| 2025-02 | 111 | 5.04 | 5.6 |
| 2025-03 | 211 | -5.31 | -11.2 |
| 2025-04 | 186 | -5.12 | -9.5 |
| 2025-05 | 242 | -2.6 | -6.3 |
| 2025-06 | 192 | 3.73 | 7.2 |
| 2025-07 | 233 | -1.76 | -4.1 |
| 2025-08 | 187 | 2.63 | 4.9 |
| 2025-09 | 166 | -0.14 | -0.2 |
| 2025-10 | 207 | 4.54 | 9.4 |
| 2025-11 | 220 | 9.92 | 21.8 |
| 2025-12 | 159 | -3.13 | -5.0 |
| 2026-01 | 183 | 10.29 | 18.8 |
| 2026-02 | 181 | -4.32 | -7.8 |
| 2026-03 | 205 | 2.04 | 4.2 |
| 2026-04 | 138 | -3.31 | -4.6 |
| 2026-05 | 153 | 6.88 | 10.5 |
| 2026-06 | 205 | 2.49 | 5.1 |
| 2026-07 | 212 | 1.17 | 2.5 |
| 2026-08 | 197 | -2.99 | -5.9 |
| 2026-09 | 140 | -0.22 | -0.3 |
| 2026-10 | 141 | 2.93 | 4.1 |
| 2026-11 | 157 | 13.13 | 20.6 |

## Test 4: multiple testing

- The 5 EMA family has been run in roughly 750 earlier variants, and today in 48 close-signal, 32 corrected-rule, 6 midpoint-stop and 8 filtered versions.
- 5R was the best fixed target of the corrected short over ALL data, including the final period; 6R was added after seeing that. Neither is an independent discovery.
- With that many looks, a one-sided 5% result is expected by luck several times. The pre-set bar was therefore 1%, and even that does not fully correct for the search.
