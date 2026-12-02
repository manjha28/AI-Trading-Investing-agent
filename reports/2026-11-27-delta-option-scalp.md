# Delta India BTC/ETH option scalp: backtest

Supporting datasets (market data and per-variant result files) are retained privately and are not included in this public repository, so these results cannot be reproduced from the repository alone. The script (`backend/app/delta_lab/option_scalp.py`) is not yet in the repository.

Decision support, not investment advice. Hypothetical results; no order was placed.

## Data and assumptions

- BTC: perpetual 1-minute bars 2024-04-01 to 2026-11-26; 11824 signal entries, 11783 with usable option prices
- ETH: perpetual 1-minute bars 2024-04-01 to 2026-11-26; 12206 signal entries, 12192 with usable option prices
- SOL: Delta India listed no SOL options (no live or expired contracts returned on 2026-11-27), so SOL is not tested.
- Option prices are Delta's 1-minute MARK prices (a model mid), not traded or quoted prices. Historical bid/ask is not available; early periods traded thinly.
- Costs: taker fee 0.01% of notional capped at 3.5% of premium (cap from memory, not re-verified) plus 18% GST. Headline slippage a side: BTC 0.5%, ETH 1.5%.
- Splits by day: train to 2025-07-29, validation to 2026-03-28, final check after that. At most 3 trades per asset per UTC day.

## A. Does the signal predict the coin? (all signal variants, no costs, move in the signal's direction)

| asset | year | signals | 5m avg % | 15m avg % | 30m avg % | 60m avg % | 5m hit % | 15m hit % | 30m hit % | 60m hit % |
|---|---|---|---|---|---|---|---|---|---|---|
| BTC | 2024 | 3653 | 0.0028 | 0.0045 | 0.005 | 0.0005 | 47.2 | 47.5 | 48.6 | 48.1 |
| BTC | 2025 | 4175 | -0.0002 | -0.0043 | -0.0013 | -0.0091 | 47.5 | 47.6 | 48.9 | 47.7 |
| BTC | 2026 | 3955 | 0.0011 | 0.0004 | 0.0021 | 0.0017 | 46.3 | 47.0 | 47.2 | 47.8 |
| ETH | 2024 | 3802 | 0.0089 | 0.0064 | -0.0038 | -0.0104 | 48.1 | 47.2 | 46.6 | 47.8 |
| ETH | 2025 | 4247 | 0.0036 | 0.0059 | 0.013 | 0.0148 | 46.7 | 48.2 | 49.2 | 50.2 |
| ETH | 2026 | 4143 | -0.0013 | -0.0013 | 0.0091 | 0.0183 | 45.2 | 45.1 | 45.8 | 46.8 |

## B. The index study's chosen rule, unchanged

Volume 3x of 20 bars, RSI 14 crossing 55/45, VWAP stop, underlying targets 0.15/0.30/0.50%, hold up to 6 hours.

### BTC

| period | trades | avg net % of premium | win % | profit factor | avg minutes |
|---|---|---|---|---|---|
| train | 614 | 0.82 | 48.7 | 1.06 | 61.3 |
| validation | 316 | -3.86 | 41.1 | 0.78 | 62.3 |
| final check | 328 | 1.36 | 47.0 | 1.08 | 81.2 |
| all | 1258 | -0.22 | 46.3 | 0.99 | 66.7 |
| 2024 | 387 | 2.11 | 50.1 | 1.17 | 59.0 |
| 2025 | 411 | -2.63 | 42.1 | 0.84 | 63.9 |
| 2026 | 460 | -0.01 | 47.0 | 1.0 | 75.8 |
| calls | 613 | 1.9 | 48.6 | 1.13 | 67.3 |
| puts | 645 | -2.23 | 44.2 | 0.86 | 66.3 |

Final check, 90% interval of average net % of premium per trade: -2.60 to 5.52. **Not above zero.**

Cost sensitivity (all data): fees only: 0.81%; half spread 0.5%: -0.22%; half spread 1.5%: -2.24%

### ETH

| period | trades | avg net % of premium | win % | profit factor | avg minutes |
|---|---|---|---|---|---|
| train | 719 | -3.18 | 48.4 | 0.77 | 57.3 |
| validation | 316 | -5.6 | 45.3 | 0.65 | 55.8 |
| final check | 378 | -5.7 | 41.8 | 0.67 | 63.6 |
| all | 1413 | -4.4 | 45.9 | 0.71 | 58.6 |
| 2024 | 512 | -3.86 | 48.0 | 0.73 | 59.3 |
| 2025 | 383 | -2.97 | 47.0 | 0.79 | 54.3 |
| 2026 | 518 | -5.98 | 43.1 | 0.65 | 61.2 |
| calls | 691 | -5.49 | 44.4 | 0.66 | 63.9 |
| puts | 722 | -3.35 | 47.4 | 0.77 | 53.6 |

Final check, 90% interval of average net % of premium per trade: -9.11 to -2.33. **Not above zero.**

Cost sensitivity (all data): fees only: -1.43%; half spread 0.5%: -2.43%; half spread 1.5%: -4.40%

## C. Tuned on crypto: chosen on validation only

3072 variants. Positive after headline costs over all data: 0. Positive with fees only (no spread): 7. Median variant: -5.05% of premium per trade. Positive in train, validation and final check: 0.

**Chosen:** volume 3.0x of 20 bars, RSI 7 cross 50, stop 40%, targets index 0.15/0.30/0.50%, hold 30 min.

### BTC and ETH together

| period | trades | avg net % of premium | win % | profit factor | avg minutes |
|---|---|---|---|---|---|
| train | 766 | -2.44 | 47.8 | 0.79 | 25.1 |
| validation | 310 | 0.24 | 48.4 | 1.02 | 23.5 |
| final check | 392 | -4.75 | 39.8 | 0.65 | 24.2 |
| all | 1468 | -2.49 | 45.8 | 0.79 | 24.5 |
| 2024 | 556 | -3.08 | 47.3 | 0.72 | 25.8 |
| 2025 | 383 | -0.33 | 48.0 | 0.97 | 23.6 |
| 2026 | 529 | -3.43 | 42.5 | 0.73 | 23.7 |
| calls | 722 | -3.2 | 45.4 | 0.75 | 24.5 |
| puts | 746 | -1.81 | 46.1 | 0.84 | 24.5 |

Final check, 90% interval of average net % of premium per trade: -7.61 to -2.04. **Not above zero.**

Cost sensitivity (all data): fees only: -0.37%; half spread 0.5%: -1.39%; half spread 1.5%: -3.38%

### BTC

| period | trades | avg net % of premium | win % | profit factor | avg minutes |
|---|---|---|---|---|---|
| train | 309 | -2.59 | 47.9 | 0.78 | 26.0 |
| validation | 160 | 1.32 | 49.4 | 1.11 | 24.4 |
| final check | 186 | -2.62 | 42.5 | 0.8 | 25.2 |
| all | 655 | -1.64 | 46.7 | 0.86 | 25.4 |
| 2024 | 190 | -2.73 | 48.9 | 0.75 | 27.0 |
| 2025 | 211 | -0.72 | 47.4 | 0.94 | 24.8 |
| 2026 | 254 | -1.6 | 44.5 | 0.87 | 24.7 |
| calls | 319 | -1.41 | 48.0 | 0.89 | 25.3 |
| puts | 336 | -1.86 | 45.5 | 0.84 | 25.5 |

Final check, 90% interval of average net % of premium per trade: -6.08 to 0.97. **Not above zero.**

Cost sensitivity (all data): fees only: -0.63%; half spread 0.5%: -1.64%; half spread 1.5%: -3.64%

### ETH

| period | trades | avg net % of premium | win % | profit factor | avg minutes |
|---|---|---|---|---|---|
| train | 457 | -2.34 | 47.7 | 0.79 | 24.5 |
| validation | 150 | -0.92 | 47.3 | 0.91 | 22.5 |
| final check | 206 | -6.67 | 37.4 | 0.54 | 23.2 |
| all | 813 | -3.17 | 45.0 | 0.73 | 23.8 |
| 2024 | 366 | -3.26 | 46.4 | 0.71 | 25.2 |
| 2025 | 172 | 0.13 | 48.8 | 1.01 | 22.2 |
| 2026 | 275 | -5.13 | 40.7 | 0.6 | 22.9 |
| calls | 403 | -4.61 | 43.4 | 0.64 | 24.0 |
| puts | 410 | -1.76 | 46.6 | 0.84 | 23.6 |

Final check, 90% interval of average net % of premium per trade: -9.73 to -3.54. **Not above zero.**

Cost sensitivity (all data): fees only: -0.17%; half spread 0.5%: -1.18%; half spread 1.5%: -3.17%
