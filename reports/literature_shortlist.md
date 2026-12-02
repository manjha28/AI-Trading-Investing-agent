# Literature shortlist: tests on our data

Research only. Decision support, not investment advice. **Every result below is hypothetical**; no order was placed, nothing was deployed, no live setting changed, and no AI/LLM was used in any rule.

Result tables and figures computed from broker (Dhan) data are retained privately and are not published here. Supporting datasets are private too, so these results cannot be reproduced from the repository alone. Some scripts named here (under `backend/app/delta_lab/`) are not yet in the repository.

## Summary

**0 of 65 variants pass** (final-check 90% interval above zero with at least 100 trades).

## One line on each published claim

| claim | answer |
|---|---|
| A1 daily trend ensemble ("Catching Crypto Trends") | **Not reproduced out of sample.** It made money with far smaller drawdowns than holding over the full history, then lost on BTC and the top-20 in 2025-26. The paper's own figures were not checked. |
| A1 4h Keltner breakout | **Not reproduced.** Positive over 2020-26; in 2025-26 negative on BTC and about flat on ETH (-0.2% to +2.3% a year); intervals include zero. |
| A2 Delta blog, daily straddle PF 1.61 / 66.5% win (2022-23) | **Not testable** for those years: Delta India history starts in 2024. On 2024-26 at a 1.5% half-spread: win about 62%, PF 1.14 (BTC) and 1.06 (ETH; the published test was BTC only), 2025-26 interval includes zero. |
| A2 Deribit weekend strangle +125% (2020-24) | **Not testable** here (period mostly predates Delta; Deribit was not pulled, as Delta does return expired data). On Delta 2024-26 the BTC weekend strangle is positive but unproven; ETH is not. |
| A3 funding factor, out-of-sample Sharpe 0.39 | **Same sign, not proven.** Final-check Sharpe about 0.6 annualised, interval includes zero. |
| A4 long vol around CPI/FOMC (31.6% win, 3.3x) | **Not testable** (no event calendar). |
| B1 stocks-in-play ORB | **Not reproduced**, on partial data. Ranking by first-bar volume did not rescue it. |
| B2 noise-area breakout | **Not reproduced.** The average gross move does not cover cost. |
| B3 last-half-hour momentum | **Not reproduced.** The negative-gamma version is no better. |
| B4 45-DTE NIFTY selling | **Not testable** (data missing). |
| B5 overnight selling (Quantsapp PF 0.99), forecast/priced filter | **No profit found**, on the published window and over the full history. Entry time, trade count and costs differ from the published test. |
| C1 buy when forecast/priced > 1.1 | **Not reproduced.** |
| C2 Friday 10-day-high call (PF 1.58 NIFTY, 3.31 BANKNIFTY) | NIFTY **not testable**. BANKNIFTY **not reproduced** at the published level; too few trades, many exits estimated. |
| C3 expiry-day buying, earlier lead PF 1.14 | **Not reproduced.** The forecast filter did not help. |

**Option buying (section C).** SEBI's FY26 study is reported to show about 90% of option-only buyers losing money. The brief's exact figures (89.9%, median RoCE -114%) were not confirmed against the primary document. Nothing here comes close to the higher bar it implies.

**Nothing passes, so no paper test is proposed.**

## Source check of the published figures (30 Nov 2026)

| claim | what was checked |
|---|---|
| A2 Delta blog | PF 1.61, win 66.53%, 723 trades, Jan 2022 to Dec 2023: read on the [article](https://www.delta.exchange/blog/the-algo-trading-strategy-which-made-2860-returns-in-the-past-2-years). |
| A2 Deribit | +124.85%, 2020-01-01 to 2024-08-31, 212 trades, fees and 5% premium slippage: read on the [article](https://insights.deribit.com/education/option-backtest-selling-weekend-vol/). |
| B5 Quantsapp | Before costs PF 1.1, 246 trades, 2025-10-01 to 2026-09-30: read on the [page](https://www.quantsapp.com/backtesting/strategies/overnight-short-options-close-to-open). PF 0.99 after brokerage and slippage (statutory charges excluded) comes from a summary of the same page. |
| SEBI | About 90% of option-only buyers lost money: from search summaries only. 89.9% and -114% not confirmed. |
| A1 paper | [PDF](https://concretumgroup.com/wp-content/uploads/2026/02/Catching-Crypto-Trends.pdf) found but its text was not read; no figure of it is relied on. |
| A3 Sharpe 0.39, A4 31.6% / 3.3x, C2 PF 1.58 / 3.31 | **Source not found.** These figures are as given in the brief and are unverified. |
| B1, B2, B3 | The papers were not opened; the verdicts refer to the rules as described in the brief. |

## How to read the tables

- Splits: India train to 2023, validation 2024, final 2025-26. Crypto the same by date. Delta options: train to Jul 2024, validation to Dec 2024, final 2025-26. C2: final 2023-26. B1: all data falls in the final period.
- `net (90% CI)` is the final check: mean per trade, or per WEEK for the portfolio rows (A1, A3), resampling whole days (India) or whole weeks (crypto). `worst` is the worst single trade; `max DD` is the largest fall in the running sum of `net`.
- PASS: interval above zero with >= 100 trades. COST-TO-COST: mean >= 0 and interval not entirely below zero (includes anything positive with < 100 trades). FAIL: otherwise.
- Variants tried this round: 65. Running total 33,824. DSR = deflated Sharpe, the probability the true Sharpe beats the best expected from luck over that many trials.

## Costs used (`app/equity_lab/shortlist_common.py`)

```
{
 "crypto_taker": 0.0005,
 "gst": 0.18,
 "crypto_slippage": 0.0002,
 "crypto_option_fee": 0.0001,
 "crypto_option_fee_cap": 0.035,
 "crypto_option_half_spread": [
  0.015,
  0.03
 ],
 "xs_per_side": 0.0006,
 "india_option_half_spread": 0.015,
 "equity_slippage": 0.0004,
 "equity_brokerage": 0.0003,
 "equity_stt_sell": 0.00025,
 "equity_exchange": 3.07e-05,
 "equity_sebi": 1e-06,
 "equity_stamp_buy": 3e-05
}
```
India option and futures statutory rates and lot sizes come from `index_options_common.py` and are as recalled, not re-verified. The brief's crypto maker rate (0.02%) was not used: every entry here is a taker.

## A. Crypto

### A1

| rule | unit | all: trades | all: mean | val mean | final: trades | win % | PF | net (90% CI) | worst | max DD | DSR | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Donchian ensemble, BTC | % of capital | 112 | 0.3941 | 0.5319 | 25 | 4.0 | 0.4 | -0.0953 (-0.3523 to 0.1651) | -1.282 | -16.62 | 0.001 | FAIL |
| Donchian ensemble, ETH | % of capital | 122 | 0.2008 | 0.1819 | 29 | 20.7 | 1.29 | 0.0063 (-0.2139 to 0.2523) | -2.132 | -14.51 | 0.005 | COST-TO-COST |
| Donchian ensemble, top-20 perps (1/20 each) | % of capital | 2359 | 0.0826 | 0.0964 | 745 | 14.2 | 0.96 | -0.0136 (-0.1366 to 0.1135) | -0.227 | -5.21 | 0.003 | FAIL |
| 4h Keltner long breakout, BTC, 2 ATR trailing stop | % of capital | 171 | 0.2088 | 0.4687 | 51 | 27.5 | 0.71 | -0.1582 (-0.481 to 0.2113) | -3.974 | -23.87 | 0.002 | FAIL |
| 4h Keltner long breakout, BTC, 2 ATR initial stop, exit below EMA **(val pick)** | % of capital | 155 | 0.2389 | 0.5056 | 46 | 30.4 | 0.72 | -0.1373 (-0.4452 to 0.2184) | -3.974 | -23.33 | 0.002 | FAIL |
| 4h Keltner long breakout, ETH, 2 ATR trailing stop | % of capital | 181 | 0.1709 | 0.2827 | 45 | 28.9 | 1.15 | 0.0571 (-0.2384 to 0.3764) | -3.123 | -16.09 | 0.009 | COST-TO-COST |
| 4h Keltner long breakout, ETH, 2 ATR initial stop, exit below EMA **(val pick)** | % of capital | 152 | 0.2309 | 0.4576 | 42 | 26.2 | 1.03 | 0.01 (-0.3024 to 0.3543) | -3.123 | -18.29 | 0.005 | COST-TO-COST |

- Donchian ensemble: 2015-01-01 to 2026-10-31: CAGR 21.3%, Sharpe 1.27, max DD -23%. 2025 on: CAGR -5.4%, Sharpe -0.44, max DD -17%. Buy and hold, same dates: 2015-01-01 to 2026-10-31: CAGR 59.2%, Sharpe 1.04, max DD -83%. 2025 on: CAGR -9.7%, Sharpe -0.02, max DD -53%
- Donchian ensemble: 2017-08-17 to 2026-10-31: CAGR 10.1%, Sharpe 0.80, max DD -17%. 2025 on: CAGR -0.1%, Sharpe 0.04, max DD -14%. Buy and hold, same dates: 2017-08-17 to 2026-10-31: CAGR 24.4%, Sharpe 0.69, max DD -94%. 2025 on: CAGR -19.3%, Sharpe 0.03, max DD -68%
- Donchian ensemble: 2020-04-01 to 2026-10-31: CAGR 4.2%, Sharpe 0.69, max DD -12%. 2025 on: CAGR -0.9%, Sharpe -0.15, max DD -6%
- 4h Keltner long breakout: 2020-01-01 to 2026-10-31: CAGR 10.3%, Sharpe 0.74, max DD -26%. 2025 on: CAGR -8.7%, Sharpe -0.65, max DD -23%
- 4h Keltner long breakout: 2020-01-01 to 2026-10-31: CAGR 12.0%, Sharpe 0.82, max DD -25%. 2025 on: CAGR -7.7%, Sharpe -0.54, max DD -23%
- 4h Keltner long breakout: 2020-01-01 to 2026-10-31: CAGR 8.2%, Sharpe 0.62, max DD -19%. 2025 on: CAGR 2.3%, Sharpe 0.25, max DD -16%
- 4h Keltner long breakout: 2020-01-01 to 2026-10-31: CAGR 11.6%, Sharpe 0.83, max DD -18%. 2025 on: CAGR -0.2%, Sharpe 0.04, max DD -18%

### A2

| rule | unit | all: trades | all: mean | val mean | final: trades | win % | PF | net (90% CI) | worst | max DD | DSR | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| BTC daily ATM straddle sold 6h before expiry; half-spread 1.5% | USD per 1 BTC | 961 | 22.9693 | 70.476 | 695 | 60.0 | 1.05 | 9.3016 (-20.8464 to 39.0319) | -4720.154 | -11692.23 | 0.018 | COST-TO-COST |
| BTC daily ATM straddle sold 6h before expiry; half-spread 3.0% | USD per 1 BTC | 961 | 14.6386 | 61.9414 | 695 | 59.9 | 1.01 | 0.9567 (-29.1275 to 30.6597) | -4738.39 | -13276.82 | 0.005 | COST-TO-COST |
| BTC weekly 0.35-delta strangle, Friday to Friday; half-spread 1.5% | USD per 1 BTC | 134 | 19.4903 | 472.5439 | 97 | 67.0 | 0.95 | -68.8013 (-710.6194 to 521.7914) | -14243.505 | -36808.5 | 0.002 | FAIL |
| BTC weekly 0.35-delta strangle, Friday to Friday; half-spread 3.0% | USD per 1 BTC | 134 | -14.1572 | 436.7116 | 97 | 67.0 | 0.92 | -102.4276 (-744.3571 to 488.0306) | -14277.534 | -37518.62 | 0.002 | FAIL |
| BTC weekend 0.35-delta strangle, Friday to Sunday; half-spread 1.5% | USD per 1 BTC | 137 | 150.4028 | 297.215 | 99 | 73.7 | 1.58 | 194.4899 (-20.1212 to 386.1926) | -7945.432 | -9244.15 | 0.201 | COST-TO-COST |
| BTC weekend 0.35-delta strangle, Friday to Sunday; half-spread 3.0% | USD per 1 BTC | 137 | 135.3254 | 279.5769 | 99 | 73.7 | 1.53 | 179.9597 (-34.3064 to 371.7992) | -7961.273 | -9273.19 | 0.172 | COST-TO-COST |
| ETH daily ATM straddle sold 6h before expiry; half-spread 1.5% | USD per 1 ETH | 962 | 0.4727 | 1.9441 | 695 | 61.4 | 1.11 | 0.8363 (-0.5392 to 2.1684) | -123.849 | -615.37 | 0.061 | COST-TO-COST |
| ETH daily ATM straddle sold 6h before expiry; half-spread 3.0% | USD per 1 ETH | 962 | 0.0562 | 1.4993 | 695 | 60.7 | 1.05 | 0.4338 (-0.9393 to 1.7619) | -124.354 | -674.23 | 0.020 | COST-TO-COST |
| ETH weekly 0.35-delta strangle, Friday to Friday; half-spread 1.5% | USD per 1 ETH | 136 | -3.7348 | 1.4669 | 98 | 65.3 | 0.94 | -3.86 (-32.9538 to 23.1568) | -664.513 | -1520.19 | 0.002 | FAIL |
| ETH weekly 0.35-delta strangle, Friday to Friday; half-spread 3.0% | USD per 1 ETH | 136 | -5.3624 | -0.2843 | 98 | 65.3 | 0.92 | -5.414 (-34.4567 to 21.5092) | -666.146 | -1619.76 | 0.001 | FAIL |
| ETH weekend 0.35-delta strangle, Friday to Sunday; half-spread 1.5% | USD per 1 ETH | 137 | -1.7533 | 6.9611 | 99 | 73.7 | 1.02 | 0.5775 (-12.5075 to 12.5918) | -416.695 | -755.51 | 0.006 | COST-TO-COST |
| ETH weekend 0.35-delta strangle, Friday to Sunday; half-spread 3.0% | USD per 1 ETH | 137 | -2.4641 | 6.1986 | 99 | 73.7 | 1.0 | -0.1077 (-13.2129 to 11.9059) | -417.699 | -775.01 | 0.004 | FAIL |

- BTC daily ATM straddle sold 6h before expiry; half-spread 1.5%: 961 of 969 dates priced; kept 4.2% of the premium sold over all data.
- BTC daily ATM straddle sold 6h before expiry; half-spread 3.0%: 961 of 969 dates priced; kept 2.7% of the premium sold over all data.
- BTC weekly 0.35-delta strangle, Friday to Friday; half-spread 1.5%: 134 of 137 dates priced; kept 0.9% of the premium sold over all data.
- BTC weekly 0.35-delta strangle, Friday to Friday; half-spread 3.0%: 134 of 137 dates priced; kept -0.7% of the premium sold over all data.
- BTC weekend 0.35-delta strangle, Friday to Sunday; half-spread 1.5%: 137 of 138 dates priced; kept 15.2% of the premium sold over all data.
- BTC weekend 0.35-delta strangle, Friday to Sunday; half-spread 3.0%: 137 of 138 dates priced; kept 13.9% of the premium sold over all data.
- ETH daily ATM straddle sold 6h before expiry; half-spread 1.5%: 962 of 969 dates priced; kept 1.7% of the premium sold over all data.
- ETH daily ATM straddle sold 6h before expiry; half-spread 3.0%: 962 of 969 dates priced; kept 0.2% of the premium sold over all data.
- ETH weekly 0.35-delta strangle, Friday to Friday; half-spread 1.5%: 136 of 137 dates priced; kept -3.5% of the premium sold over all data.
- ETH weekly 0.35-delta strangle, Friday to Friday; half-spread 3.0%: 136 of 137 dates priced; kept -5.1% of the premium sold over all data.
- ETH weekend 0.35-delta strangle, Friday to Sunday; half-spread 1.5%: 137 of 138 dates priced; kept -3.8% of the premium sold over all data.
- ETH weekend 0.35-delta strangle, Friday to Sunday; half-spread 3.0%: 137 of 138 dates priced; kept -5.4% of the premium sold over all data.

Mean net per trade by year (USD per 1 coin):

| rule | 2024 | 2025 | 2026 |
|---|---|---|---|
| BTC daily ATM straddle sold 6h before expiry; half-spread 1.5% | 58.68 | 29.91 | -13.5 |
| BTC daily ATM straddle sold 6h before expiry; half-spread 3.0% | 50.39 | 20.26 | -20.39 |
| BTC weekly 0.35-delta strangle, Friday to Friday; half-spread 1.5% | 250.96 | 159.63 | -322.06 |
| BTC weekly 0.35-delta strangle, Friday to Friday; half-spread 3.0% | 217.25 | 120.57 | -349.67 |
| BTC weekend 0.35-delta strangle, Friday to Sunday; half-spread 1.5% | 35.54 | 166.84 | 225.09 |
| BTC weekend 0.35-delta strangle, Friday to Sunday; half-spread 3.0% | 19.04 | 149.97 | 213.14 |
| ETH daily ATM straddle sold 6h before expiry; half-spread 1.5% | -0.47 | 1.89 | -0.33 |
| ETH daily ATM straddle sold 6h before expiry; half-spread 3.0% | -0.93 | 1.39 | -0.62 |
| ETH weekly 0.35-delta strangle, Friday to Friday; half-spread 1.5% | -3.41 | -4.01 | -3.7 |
| ETH weekly 0.35-delta strangle, Friday to Friday; half-spread 3.0% | -5.23 | -5.94 | -4.82 |
| ETH weekend 0.35-delta strangle, Friday to Sunday; half-spread 1.5% | -7.83 | -6.29 | 8.18 |
| ETH weekend 0.35-delta strangle, Friday to Sunday; half-spread 3.0% | -8.6 | -7.16 | 7.69 |

### A3

| rule | unit | all: trades | all: mean | val mean | final: trades | win % | PF | net (90% CI) | worst | max DD | DSR | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Weekly funding factor: long low-funding tercile, short high (30 most traded perps) | % of gross capital | 6686 | 0.7667 | 1.0323 | 1878 | 49.1 | 1.08 | 0.5442 (-0.6612 to 1.6892) | -14.905 | -64.78 | 0.034 | COST-TO-COST |

- Weekly funding factor: long low-funding tercile: A trade is one coin held for one week.

### A4

**Not run.** There is no CPI/FOMC event calendar in the repo or its data. Skipped as the brief allows.

## B. India and C. Option buying

Tested on broker data (B4 not run: data missing). **No variant passed.** Result tables and notes are retained privately.

## Data check and what to distrust

- **Delta expired options:** yes, candles are returned for expired BTC/ETH symbols (C-BTC-90000-310125 form) at 1m, 1h and 1d, from about January 2024; daily, weekly and monthly expiries; contract size 0.001 BTC / 0.01 ETH. A 1-minute request returned at most about 4,000 candles.
- **Dhan expired options on disk:** NIFTY weekly ATM±10 and BANKNIFTY monthly ATM±2 from April 2021; SENSEX weekly from May 2023. **No NIFTY monthly.** The Dhan token expired during this work.
- **B1 is a partial test:** only 61 of today's 236 F&O stocks have 5-minute history on disk, for one year. "Top 20 of 61" is much weaker selection than the paper's. 5-minute bars cannot order a stop and a trigger inside one bar, so both readings are shown.
- **Index, not futures:** B2 and B3 use the index with futures costs; basis is ignored. B2's VWAP is weighted by constituent traded value.
- **Option prices** are 1-minute trade candles (India) or Delta MARK prices (crypto), not bid/ask. B5 and C2 estimate a missing leg with Black-Scholes at entry volatility; counts are in the notes.
- **My own definitions**, where the brief gave none: the volatility forecast (walk-forward least squares on past absolute moves), "priced move" (straddle premium scaled by the square root of time), the negative-gamma proxy, and the Keltner exit.
- **A2 option fee** is Delta's 0.01% of notional from its product data (premium cap as recalled), not the 0.05% perpetual taker rate. Settlement is approximated from the perpetual's last 30 minutes. The weekly strikes come from an implied volatility fitted at entry.
- **Crypto universe:** every USDT perpetual Binance publishes, delisted ones included; stock, commodity and index contracts removed using Binance's current contract types (a delisted non-crypto contract would slip through). BTC before August 2017 is Yahoo; spot periods carry no funding. Costs are Delta-style but prices are Binance.
- **Many tries:** the deflated Sharpe uses the whole running total, so it is demanding.

Scripts: `backend/app/equity_lab/shortlist_{common,india,report}.py`, `backend/app/delta_lab/shortlist_{crypto,options}.py`. Every variant's trades are in `reports/delta_runs/shortlist_*.json`.
