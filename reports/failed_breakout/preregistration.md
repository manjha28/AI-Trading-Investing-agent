# Failed breakout with positioning confirmation: rules fixed before any result (30 Nov 2026)

Research only. Decision support, not investment advice. Separate from the 5 EMA code.

## Data
- Delta India USD perpetuals: 15m candles, hourly open interest (OI, in coins), hourly funding (percent per interval), contract value and funding interval from `reports/epes/config_products.json`.
- **Train:** 2024-12-01 to 2025-09-30. **Validation:** 2025-10-01 to 2026-03-18.
- **Never loaded:** 2026-03-19 onwards (final periods already seen by earlier studies, and the EPES holdout).
- **Untouched confirmation period:** data after 2026-11-30, collected forward.

## Time alignment
An hourly OI or funding row stamped HH:00 is usable only from HH+1:00. The decision time is the close of the rejection candle.

## Data quality (observations are excluded, never filled)
OI is unusable if missing, zero or negative, or if it moved more than 5x (up or down) from the previous hour. A signal needs usable OI for the last completed hour AND the one before it, and a funding value for the last completed hour with 30 days (at least 500 hours) of history.

## Eligibility at the decision time
USD turnover of the previous 96 candles (before the rejection candle) at least $100,000 (contracts x contract value x close), and at most 20% of those candles without a trade.

## Signal (rejection candle i)
- Short: high > highest high of candles i-20..i-1, and close < that level. Long: low < lowest low of i-20..i-1, and close > that level.
- OI expansion: last completed hourly OI > the hourly OI one hour earlier (both directions).
- Funding context: short = last completed funding > 0 OR at/above the 80th percentile of its previous 720 hourly values; long = funding < 0 OR at/below the 20th percentile.
- Entry: stop order at the rejection candle's low (short) / high (long), for the next candle only; fills at the level, or at the open if that is worse in the order's direction of travel.
- Stop: 0.05% beyond the rejection candle's high (short) / low (long). Targets: 2R and 3R, R = |entry - stop|. No time exit (a position still open after 2,000 candles or at the split end is closed at that close).
- One position per instrument, direction and variant.

## Intrabar (15m)
Stop and target in one candle: the stop. A stop touched in the entry candle counts; a target there does not. A gap through the stop fills at the open.

## Costs ($1,000 order)
Entry, stop and forced exits are taker: 0.05% + 18% GST, plus slippage = max(2 bps, 100 bps x sqrt(1000 / average hourly USD turnover over the previous 96 candles)). A target is a resting limit: maker 0.02% + GST, no slippage (optimistic: assumes it fills when touched). Funding at each settlement hour of the contract, using the last completed hourly value.

## Variants (16)
Price rejection alone (P), P + OI, P + funding, P + OI + funding; short and long separately; 2R and 3R. All four use the same set of eligible signals, so differences come from the filters.

## Random benchmarks (20 draws per trade, seeded)
Same instrument, direction and costs; entry at the open of a random eligible candle within 3 days of the trade (not its own candle). (1) same stop distance and target, holding as the path decides; (2) same holding period, exit at that close. "Adds value" = mean of (trade net - mean of its draws), 90% interval resampling whole days.

## Pass rule (all must hold, in train AND validation)
Mean net > 0 with a day-resampled 90% interval above zero; at least 100 train and 40 validation trades; paired difference against both benchmarks above zero with its interval; positive without the 3 best trades; no instrument over 30% of total profit; at least 50% of instruments with 10+ trades positive. The complete strategy must also beat P alone. No threshold is changed after results are seen.

## Not available
Order book, taker buy/sell volume, historical mark price for most coins. Tokenised-stock and metal perpetuals are not separated out.
