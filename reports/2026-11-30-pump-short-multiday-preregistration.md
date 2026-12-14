# Multi-day pump short: pre-registration (30 Nov 2026, before any run)

Research only, paper only. No order, no live setting, no deploy. 8 confirmation sets x 2 stop buffers x 3 exits = 48 versions, one run.

## Definitions the brief left open, fixed here
- **Data:** Delta only. 15m candles stored on the VM (missing ones downloaded from Delta), made into 1h and 4h bars; data to 2026-11-25. Delisted perpetuals included up to their settlement time. EVAAUSD's current pump (from 28 Nov) is therefore not in the sample.
- **Event:** first 1h close at least +100% above the close 24h earlier, or at least +100% above the close 72h earlier (the "3-day" kind). One event per coin per 7 days. Buckets are by the largest 24h gain reached in the 72h after the trigger (for reporting only; not used to trade).
- **Pump window:** from 24h before the trigger. Entry may happen up to 7 days after the trigger, never on a bar that makes a new high of the window.
- **C1:** the 1h close is below the midpoint of the highest-volume candle of the window so far.
- **C2:** pivot = high/low with 2 bars each side (known 2 bars later). After the peak: a pivot low, then a pivot high below the peak, then a close below that pivot low. True while closes stay below it.
- **C3:** volume of the last 6 bars below half the largest 6-bar volume of the window.
- **C4:** latest funding is not below -0.1% per 8h.
- **Fills:** a confirmation on a 1h close fills at the next bar's open (leg 1). Leg 2: limit sell at the C2 bounce low if C2 is in the set, else the C1 midpoint, valid 24h. Leg 3: after the next pivot high below the peak within 48h, at the following open.
- **Stop:** window peak at entry x 1.05 or x 1.10; skip if more than 60% above leg 1. Fills at the worse of stop and open. Mark price history is not used; the last price stands in.
- **Size:** risk 0.5% of USD 10,000 at the stop, split in thirds. Isolated margin of notional x (1 + maintenance margin) or more, so a further doubling cannot liquidate. At most 3 open pump shorts and 1.5% total risk per version.
- **Exits:** (a) limit-buy half at 30% below average entry, trail the stop to each new lower 4h pivot high (1 bar each side); (b) limit-buy all at the pre-pump base (close 24h before the trigger), same trail; (c) market exit after 7 days. (a) and (b) end after 30 days at the latest. Delisting closes at the last price.
- **Costs:** market fills 0.05% + 18% GST, limit fills 0.02% + GST. Slippage on market fills = the larger of a floor and 100 bps x sqrt(order USD / that hour's USD volume); floor 10 bps, 30 bps in the 6h after the trigger. Funding at Delta's recorded rate at every settlement held; where missing, -0.1% per 8h against the short.
- **Net %** is profit divided by the filled notional.
- **Null:** for each event, 20 random entry hours between the trigger and +72h with the same stop, size and exit.
- **Splits:** by event date, 60% / 20% / 20% of events. Holdout read after train and validation.
- **Pass rule:** as in the brief, unchanged. Deflated Sharpe is over the 48 versions; earlier research on pumps (and about 3,000 other trials) is not counted in it and makes it generous.
