# Failed-breakout short: paper forward test

Paper only. Decision support, not investment advice. It cannot send an order: no order client, live switch or allowlist entry.

- **Rules (frozen):** variant "price rejection alone", short, 3R, from `preregistration.md`, run with the study's own functions. 15-minute candles; every live Delta USD perpetual that passes the same eligibility test; one position per coin; same modelled costs.
- **Counts from:** signal candles at or after 2026-11-30 10:30 UTC.
- **Fingerprint:** shown on the page (SHA-256, first 12, of `app/crypto_delta/failed_breakout_paper.py` and `app/delta_lab/failed_breakout.py`).
- **Differences from the study:** only coins live now (no delisted ones); a coin whose candles, open interest or funding cannot be read is skipped for that candle.

## Decision rule, written before any forward trade
Review at 2,000 closed trades. Keep researching only if gross bps per trade is above zero, gross profit factor above 1, and gross is still above zero without the 5 best trades. It is not a candidate for real money unless net after modelled costs is also above zero. Nothing is re-tuned before then.

## Expectation
Gross was +4.0 bps (train) and +8.6 bps (validation); median modelled cost about 37 bps. Net is expected to be clearly negative.

## Not independent
Picked from 16 variants after both periods were seen. The study's later data are unread; this forward period is the first unseen test.
