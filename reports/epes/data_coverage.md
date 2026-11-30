# Delta data coverage (checked 30 Nov 2026)

**The data is good enough for liquid coins. For small coins, thin trading and noisy open interest are serious limits.** Data checks only: no signal or result was computed. Per instrument: `data_coverage.csv`. Script: `backend/app/alpha_discovery/coverage.py`.

## What there is (window 2024-12-01 to 2026-11-25)
- 288 USD perpetuals: 262 live, 26 delisted.
- 286 have 15m candles, funding and open interest. The other 2 (MATICUSD, RNDRUSD) were delisted before the window, so they contribute nothing.
- **265 instruments (241 live, 24 delisted)** have at least 31 days of candles at 98% or better coverage, with funding and open interest at 95% or better.
- 23 do not: the 2 above and 21 recently listed tokenised-stock contracts (5 to 28 days).
- History length: 156 instruments have a year or more, 240 have 90 days or more. Half have under 414 days. Listings are spread through the window (86 from the start, 41 listed in Oct-Nov 2026 alone).
- 30m, 1h and 4h are built from 15m; a higher bar exists only when all its parts do. Delta only. Nothing is filled in.

## Coverage and gaps
| Series | Median coverage | Worst | Instruments >= 99% | Longest gap |
|---|---|---|---|---|
| 15m candles | 100% | 98.2% | 285 of 286 | 312h (RUNEUSD, the only one over 24h) |
| Funding (hourly) | 100% | 95.5% | 274 of 286 | 5h |
| Open interest (hourly) | 100% | 99.4% | 286 of 286 | 96h (RUNEUSD) |

Coverage is measured between each instrument's own first and last candle.

## Quality checks
- **Timestamps:** no duplicates or out-of-order rows in any series; one funding row off the hour.
- **Prices:** 2 bars with impossible high/low (2 instruments). 84 15m moves over 50% (56 instruments); these are kept, since pumps are the subject.
- **After delisting or after the window:** bars exist beyond the cut-off and are excluded. FTMUSD has no settlement date and is cut where its volume stops (5 Jan 2025).
- **Thin trading (important):** the median instrument has **no trades in 32% of its 15m bars** (95th percentile 59%). BTC, ETH, SOL, XRP and DOGE are about 0.1%; EVAA 12%.
- **Open interest (important):** liquid coins look sound. Thin ones jump: 1,243 hourly moves of more than 5x across 206 instruments (89 on GLMUSD, which goes from 10 to 13,020 coins in a few hours), and 37 zero or negative values (19 instruments). A "10% fall in open interest" on such a coin can be noise.
- **Units:** open interest is in coins (matches Delta's ticker for BTC, SOL, EVAA); funding is percent per interval. Intervals differ: 4h on 159 live coins, 8h on 124 contracts, 1h on 5 (live and delisted together).

## Not available (never estimated)
Short liquidations, spot buying pressure and spot volume, taker buy/sell imbalance, order-book history, mark-price history for most coins (last price is used).

## Binance, supplementary only
Intraday candles are stored for 22 coins, without open interest or intraday funding. Too narrow to say anything about extreme small-coin pumps.

## Unresolved limits
- Delisted coverage is only what Delta still lists (24 usable).
- Tokenised stocks and metals are Delta perpetuals and are in the universe as the design says; most are too new to matter.
- EPES entries depend on open interest, which is weakest on exactly the small coins that pump most.
- Version A needs 70 of a possible 75 points and may produce no trades.
- The number of pump events has not been counted: that needs the detection code, which is part of the implementation you have not authorised.
