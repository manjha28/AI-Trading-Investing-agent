# Intraday short straddle and strangle: backtest

Result tables and figures computed from broker (Dhan) data are retained privately and are not published here. Supporting datasets are private too, so these results cannot be reproduced from the repository alone.

**Partial data (run 29 Nov 2026).** Only strikes near the money were used. The wider strangles and the hedged straddle were NOT tested, nor was BANKNIFTY.

Decision support, not investment advice. Hypothetical results; no order was placed.

## What was tested
- NIFTY and SENSEX, one lot a leg, over entry time, exit time, leg stop, management rule and strikes (a staged grid, not every combination).
- Costs: Rs 20 an order, STT, exchange, SEBI, stamp, GST; slippage 0.5% of premium a side unless stated.
- Return on margin used an estimate, not the broker's margin calculator. Lot sizes, expiry weekdays and older tax rates are from memory.
- Only Budget days and the 2024 election result were tested as events.

## Verdict
**No edge shown.** Neither index's validation-chosen rule had a final-check interval above zero. An unhedged short straddle has open-ended loss: a stop is not a guarantee when price jumps past it.
