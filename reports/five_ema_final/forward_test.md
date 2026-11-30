# 5 EMA short, frozen: paper forward test

Paper only. Decision support, not investment advice. All results will be hypothetical. It cannot send an order: it has no order client, live switch or allowlist entry.

- **Frozen on:** 30 Nov 2026. **Code fingerprint:** `c7d446f7bbeb` (SHA-256, first 12, of `app/crypto_delta/five_ema_frozen.py`, `app/delta_lab/five_ema_close.py` and `five_ema_final.py`, in that order). Changing any of them ends this test.
- **Market:** BTCUSD, 5-minute signal candles, fills and exits on 1-minute candles. Only signal candles from 30 Nov 2026 00:00 UTC count.
- **Rules:** signal candle entirely below EMA(5, close); short stop entry at its low during the next candle only (fills at the low, or at the open if that is lower); stop 0.05% above its high; targets 5R and 6R as separate tests; one position per test; stop first on a shared minute and in the entry minute; closed after 10,000 minutes. No filters.
- **Starts flat** at 30 Nov 00:00 UTC.
- **Recorded:** gross bps; net after taker fee with GST on both fills plus 1 bp and, separately, 2 bps entry slippage. **Funding and exit slippage are not included**, so net is still slightly generous.
- **Check:** on BTC 1-10 Nov 2026 (old data) the paper logic reproduced the study's trades exactly (76 of 76 at 5R, 44 of 44 at 6R, inside the window).

## Decision rule, written before any forward trade
Review at **300 closed trades per test**. Bring it back only if net bps per trade (fees and 1 bp slippage) is above zero AND still above zero without the best 10 trades. Otherwise retire it. Nothing is re-tuned in between.

At the study's rate (about 7.0 trades a day at 5R, 6.2 at 6R) the 300th trade would fall around **12 January 2027 (5R)** and **17 January 2027 (6R)**.

## Expectation, stated in advance
The study's gross result was about +1 bp. Fees alone are about 11.8 bps. Unless the forward behaviour is very different, this rule will retire both tests.
