# Strategy catalogue (as of 2026-11-30)

11 selected of at most 12. All are RESEARCH_ONLY and untested.

| ID | Name | Evidence | Timeframe | Why it might pay | Main weakness |
|---|---|---|---|---|---|
| AD-01 | Donchian ensemble trend | B | 1d | Slow diffusion of information and forced position building make large moves persist | Long only; bull-market dependent; our data is only 2 years so 360-day lookbacks start late |
| AD-02 | BTC-residual momentum | B | 1d, weekly rebalance | Under-reaction to coin-specific news after removing the market move | Plain cross-sectional momentum already failed here; this differs by removing BTC beta |
| AD-03 | Liquidity-split daily reversal/momentum | B | 1d | Liquidity providers are paid in thin coins; large coins trend | Edge sits where spread and slippage are worst |
| AD-04 | Cross-sectional funding carry | B | 8h data, weekly rebalance | Longs or shorts pay to keep crowded leverage; the payer's coin underperforms | Our earlier short-the-highest-funding basket depended on a few small coins; carry is decaying (S11) |
| AD-05 | Crowded-leverage fade | C | 1h | Fast OI growth with extreme funding marks late, fragile positioning | OI units and gaps need checking; trade count may be small |
| AD-06 | Forced-liquidation reversal | C | 1h | A sharp move with a collapse in OI is forced closing, which overshoots | OI drop is a proxy, not liquidation prints; fills are worst exactly then |
| AD-07 | OI-confirmed breakout | C | 4h | A breakout with new positions behind it is more likely to continue than a short-covering one | Overlaps AD-01; only the OI increment matters |
| AD-08 | Lottery (MAX) cross-section | B | 1d, weekly rebalance | Demand for lottery-like coins overprices them | Sources disagree on the sign; we fix the lottery direction in advance |
| AD-09 | Intraday time-series momentum | B | 30m | Late-session hedging and liquidity provision follow the early move | One trade a day against about 14 bps round trip |
| AD-10 | Weakness after a BTC expansion (original) | C | 1d | Coins that cannot rally with a strong BTC day have sellers waiting; they underperform once the impulse fades | Few BTC events in 2 years |
| AD-11 | Funding and price disagreement (original) | C | 4h | Positive funding while price falls means longs are paying to hold a losing position and must eventually sell | May be momentum in disguise; compared with momentum alone |

## Rules

### AD-01 · Donchian ensemble trend
- Sources: S01, S02, S03
- Universe: top 20 by trailing 30-day volume, point in time
- Entry: For each lookback n in {5,10,20,30,60,90,150,250,360}: signal on when close = highest close of last n days; position = share of lookbacks on
- Exit: Each lookback exits on close below its trailing stop = max(previous stop, midpoint of the n-day high-low close channel)
- Stop: the trailing stop
- Sizing: volatility target 25% a year per coin (30-day realised), capped 2x, daily rebalance when weight changes by more than 20%
- Variants (fixed): long only; long/short mirror

### AD-02 · BTC-residual momentum
- Sources: S05, S07
- Universe: top 40 liquid
- Entry: Rank by 14-day return minus beta x BTC return (beta 60 days), divided by residual volatility; long top fifth, short bottom fifth
- Exit: next weekly rebalance
- Stop: none; liquidation check at 2x
- Sizing: dollar neutral, equal risk
- Variants (fixed): 14 days; 30 days

### AD-03 · Liquidity-split daily reversal/momentum
- Sources: S06, S33, S20
- Universe: all eligible, split at the median of trailing volume
- Entry: Thin half: long yesterday's bottom fifth, short top fifth. Liquid half: the reverse
- Exit: next daily close
- Stop: none
- Sizing: dollar neutral, equal weight
- Variants (fixed): thin reversal; liquid momentum

### AD-04 · Cross-sectional funding carry
- Sources: S09, S10, S11, S12, S16
- Universe: all eligible with funding history
- Entry: Rank by mean funding over the last 3 days; long lowest fifth, short highest fifth
- Exit: next weekly rebalance
- Stop: none
- Sizing: dollar neutral, equal weight, funding paid and received at actual rates
- Variants (fixed): 3 days; 7 days

### AD-05 · Crowded-leverage fade
- Sources: S30, S16
- Universe: all eligible with OI and funding
- Entry: Short when funding is above its 30-day 90th percentile AND OI rose more than 15% in 24h AND close breaks below the prior 12h low (mirror for longs)
- Exit: 24 hours, or funding back to its median
- Stop: 1.5 ATR(14) beyond the 24h extreme
- Sizing: 0.5% risk per trade
- Variants (fixed): 15% OI; 25% OI

### AD-06 · Forced-liquidation reversal
- Sources: S25, S26, S30
- Universe: all eligible with OI
- Entry: Long when the 1h return is below -3 ATR AND OI fell more than 5% in that hour AND the next bar closes up (mirror for shorts)
- Exit: 12 bars or return to the pre-move close
- Stop: below the cascade low
- Sizing: 0.5% risk per trade
- Variants (fixed): 5% OI drop; 10% OI drop

### AD-07 · OI-confirmed breakout
- Sources: S30
- Universe: all eligible with OI
- Entry: Close beyond the 20-bar high/low AND OI up more than 5% over those 6 bars; compared with the same breakout without the OI condition
- Exit: 10-bar opposite channel
- Stop: 2 ATR trail
- Sizing: 0.5% risk per trade
- Variants (fixed): with OI; without (control)

### AD-08 · Lottery (MAX) cross-section
- Sources: S28, S29
- Universe: all eligible above the liquidity floor
- Entry: Short the fifth with the largest single-day gain in the past 7 days, long the smallest
- Exit: next weekly rebalance
- Stop: none; 2x liquidation check
- Sizing: dollar neutral
- Variants (fixed): 7-day MAX; 30-day MAX

### AD-09 · Intraday time-series momentum
- Sources: S27
- Universe: BTC, ETH, SOL, XRP
- Entry: Sign of the first 30 minutes after 00:00 UTC, entered for the last 30 minutes of the UTC day, only when that first bar's volume is in the top third of 30 days
- Exit: day close
- Stop: 1 ATR
- Sizing: 0.5% risk per trade
- Variants (fixed): volume filter; no filter (control)

### AD-10 · Weakness after a BTC expansion (original)
- Sources: original
- Universe: top 40 liquid
- Entry: After BTC gains more than 4% in a day, short the fifth of coins with the weakest same-day return relative to beta, long BTC for the same notional
- Exit: 3 days
- Stop: none
- Sizing: market neutral
- Variants (fixed): 4% day; 6% day

### AD-11 · Funding and price disagreement (original)
- Sources: original, S09
- Universe: all eligible with funding
- Entry: Short when 3-day return < -5% and 3-day mean funding is above its 30-day 75th percentile (mirror long)
- Exit: 3 days
- Stop: 2 ATR
- Sizing: 0.5% risk per trade
- Variants (fixed): with funding; momentum alone (control)

## Rejected, and why

| Idea | Reason |
|---|---|
| Cointegration pairs | S13, S14, S15; and our own failed pairs test |
| Delta-neutral cash-and-carry | needs a spot leg this system does not trade; decayed to negative in 2025 (S11, S12) |
| Market making | S23, S24: needs trade and order-book history. Data-limited; our recorder keeps BTC/ETH depth only |
| Squeeze/ATR/Donchian single-lookback breakouts, funding contrarian, plain cross-sectional momentum | already failed on Delta data (report of 26 Nov) |
| Liquidity sweeps, R3 and pump-failure filters | under test now in the Confirmation Lab; not repeated |
| AdaptiveTrend | too many fitted parts to reproduce faithfully |
| CTREND trend factor | method not retrievable |
| New-listing drift | delisted contracts unavailable, so survivorship cannot be removed |
| Hourly momentum repositories reporting gross results | no costs (S19) |
