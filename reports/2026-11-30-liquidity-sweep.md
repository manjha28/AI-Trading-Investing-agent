# Liquidity-sweep (stop-run) reversal: backtest, 30 Nov 2026 IST

**Verdict: no edge. 0 of 240 versions are positive in train, validation and the final week together. Do not paper-trade it.**

Research only; nothing places orders, nothing deployed. Script: `backend/app/delta_lab/liquidity_sweep.py`.

## What was tested
- **Stop clusters (levels):** swing highs/lows (5-bar pivots), equal highs/lows (two pivots within 0.15%), round numbers (BTC 1000s, ETH 100s, untouched 20 bars), previous-day high/low, and all combined.
- **Sweep:** wick through the level, close back inside on the same bar (N=1) or within 3 bars (N=3). A close outside for the whole window = real breakout, no trade.
- **Confirmation:** none, or sweep-bar volume >= 1.5x its 20-bar average. **Book imbalance and OI could not be tested:** Nexus shows Delta depth live but stores no order-book history, and Delta publishes no open-interest history (same finding as round 4).
- **Trade:** enter next bar open against the sweep; stop 0.1 ATR beyond the spike; skip if risk < 0.25%; target 1.5R / 2R / 3R; 48-bar cap.
- **Project rule:** no longs unless the higher timeframe is bullish (4h EMA50 for 1h bars, 1h EMA50 for 15m). H2 versions also block shorts in a bullish HTF.
- **Costs per trade:** taker 0.05% + 18% GST each side (11.8 bps), slippage 1+2 bps majors / 2+4 bps alts, funding 1 bp per 8h held.
- **Grid:** 5 level types x 2 windows x 2 volume filters x 3 targets x 2 HTF rules x 2 timeframes = 240 versions, 30 Delta-listed coins.

## Data caveat
This cloud session cannot reach the Delta API (proxy 403; also Binance/OKX/Bybit). The run used **Yahoo spot candles** as a proxy: 1h for 2 years (Dec 2024 to Nov 2026) and 15m for 60 days. Spot and Delta perp prices track closely at these timeframes, but wicks can differ, and sweeps are about wicks. To rerun on real Delta candles: `python -m app.delta_lab.liquidity_sweep --source delta --out reports/liquidity_sweep_delta.json` after `delta_lab.data.download_all` for the coins.

## Results (net bps per trade, after costs)
| Slice | Versions | Train + | Val + | Final week + | All three + | Median net train / val / final | Median gross |
|---|---|---|---|---|---|---|---|
| 1h (train to Mar 2026, val Apr to 21 Nov, final 22-29 Nov) | 120 | 10 | 0 | 117 | 0 | -7.5 / -16.5 / +53.7 | +7.2 |
| 15m (60 days, 60/40 split + last 7 days) | 120 | 4 | 49 | 5 | 0 | -19.3 / -3.6 / -32.1 | +2.6 |

Best versions by train mean:
| Version | Train (n, bps) | Validation (n, bps, 95% CI) | Final week (n, bps) |
|---|---|---|---|
| 15m prev-day H/L, N1, vol 1.5x, 3R | 111, +8.0 | 62, +22.6 (-18.5..+66.2) | 38, -33.8 |
| 1h equal H/L, N3, vol 1.5x, 3R, H2 | 720, +6.0 | 678, -14.6 (-30.8..+0.6) | 33, +177 |
| 1h swing, N3, vol 1.5x, 3R | 5,328, +4.4 | 3,090, -10.4 (-19.0..-1.3) | 120, +88 |
| 1h all levels, N1, no filter, 2R | 8,982, -7.7 | 5,658, -16.5 (-20.9..-11.9) | 212, +7.3 |

## Reading it
- **Gross edge is real but small:** 1h sweeps make about +7 bps before costs, but a round trip costs about 15-20 bps. Same wall as 5 EMA, VWAP fade and trend-rejection.
- **Longs are much worse than shorts** (1h all-levels: longs -28 bps, shorts +2 bps, n=10,658, ~breakeven). Swept highs fail more often than swept lows, but not enough to pay costs.
- **The 1h final week looks great (117/120 positive) because of one week's market move,** not the rule: the same versions lost money across the 8-month validation. One week is not evidence.
- **15m prev-day high/low** is the only family positive in validation, on 20-60 trades, and it failed both train-period consistency and the final week.
- **Volume confirmation helps a little** (about +3 to +5 bps), 3R targets beat 1.5R, N=3 beats N=1. None of it crosses zero reliably.
- **Multiple testing:** 240 versions tried; deflated Sharpe of the best train version is 0.002 (needs > 0.95). Nothing survives.

## Not done (needs data that does not exist yet)
Book-imbalance and OI confirmation. If wanted, Nexus would first need to **record** Delta depth (top-20 imbalance every few seconds) and OI for a few weeks; only then could that filter be tested. That is a small recorder job, not a strategy.

## Low timeframes: 1m, 3m, 5m (added 30 Nov 03:35 IST)
Same rules, costs and 30 coins. Yahoo proxy data: 1m and 3m (built from 1m) cover 28 days, 5m covers 60 days. Split: first 60% train, rest validation, last 7 days final week. Run twice: stop at least 0.25% away (as above), and at least 0.10% away (tighter stops suit low timeframes). Only versions with 30+ trades in every period are counted.

| Timeframe | Min stop | Versions counted | Train + | Val + | Final + | All three + | Median net train / val / final | Median gross |
|---|---|---|---|---|---|---|---|---|
| 1m | 0.25% | 84 | 0 | 0 | 0 | **0** | -17.5 / -17.7 / -15.7 | +0.2 |
| 1m | 0.10% | 96 | 0 | 0 | 0 | **0** | -16.4 / -17.0 / -15.8 | +0.7 |
| 3m | 0.25% | 96 | 0 | 0 | 0 | **0** | -13.6 / -12.0 / -20.4 | +2.2 |
| 3m | 0.10% | 96 | 0 | 0 | 0 | **0** | -13.8 / -13.1 / -17.0 | +2.0 |
| 5m | 0.25% | 105 | 0 | 5 | 0 | **0** | -21.8 / -10.4 / -30.7 | -1.7 |
| 5m | 0.10% | 105 | 0 | 3 | 0 | **0** | -19.3 / -11.7 / -25.0 | -0.3 |

- On 1m to 5m a sweep has **no edge even before costs** (gross about 0 bps), so every version loses roughly the cost of a round trip.
- Not one version is positive in training on any of these timeframes. One 3m prev-day-high/low version shows positive in all three periods, but on fewer than 30 trades per period, which is noise.
- Results: `reports/liquidity_sweep_lowtf_yahoo_proxy.json` (0.25%) and `reports/liquidity_sweep_lowtf_r10_yahoo_proxy.json` (0.10%). Rerun on Delta DB candles: `--source db --tfs 1m,3m,5m` (add `--min-risk 0.001` for the tight-stop run).
