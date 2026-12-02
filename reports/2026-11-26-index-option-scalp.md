# Index option scalp: backtest

Result tables and figures computed from broker (Dhan) data are retained privately and are not published here. Supporting datasets are private too, so these results cannot be reproduced from the repository alone.

Decision support, not investment advice. Hypothetical results; no order was placed.

## What was tested
- NIFTY, SENSEX and BANKNIFTY: a volume-spike and RSI trigger on the index, buying the at-the-money option in three lots.
- Variants over volume source, volume multiple, RSI setting, stop, targets and time stop. Chosen on validation, judged once on a final check.
- Costs: Rs 20 an order, STT, exchange, SEBI, stamp, GST; slippage 0.5% of premium a side unless stated. No historical bid/ask exists, so slippage is assumed.
- Lot sizes, expiry weekdays and older tax rates are from memory of circulars, not re-verified.

## Verdict
**Not proven.** The version chosen on validation did not beat costs with confidence on the final check. The futures-volume source had too few validation trades for a verdict. The test assumes fills that a live retail trader would often not get.
