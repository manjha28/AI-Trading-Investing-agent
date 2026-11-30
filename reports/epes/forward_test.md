# EPES version A: paper forward test (ahead of any verdict)

Paper only. Decision support, not investment advice. It cannot send an order: no order client, live switch or allowlist entry.

- **Started on the owner's instruction** (30 Nov 2026) before stage one was read and before the holdout. This is outside the pre-registration, which says only a Version A pass can support paper testing.
- **What runs:** version A (strict) only, every definition (P1-P5), timeframe (15m, 30m, 1h) and exit (X1-X7), with the research functions for detection, entry, filters, exits and costs. Nothing is selected.
- **Counts from:** pump events at or after 2026-11-30 11:00 UTC. Checked hourly across live Delta USD perpetuals.
- **Differences from the research:** a first screen on Delta's hourly candles decides which coins get the full data; history is the last 45 days; funding intervals are current ones; delisted coins are not covered; a position still open is shown as open.
- **Rule:** nothing is promoted on this test alone. If the research does not pass version A, the test is retired whatever it shows.
