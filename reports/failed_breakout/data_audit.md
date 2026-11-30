# Data audit (data before 2026-03-19 only)

- Contracts listed: 288; with all three series and 200+ candles: 196; delisted among them: 23.
- Contracts with at least one eligible candle: 190; median share of candles eligible: 24.8%.
- OI rows: 1,568,669. Median coverage 100.00%; contracts below 99%: 0. Off-hour stamps: 0.
- OI zero or missing: 0. Hourly moves over 5x: 1,746 across 141 contracts (excluded).
- Median share of hours with unchanged OI: 9.6% (not excluded). Contracts with median OI under $100,000: 153.
- Units: OI is in coins (checked earlier against Delta's ticker for BTC, SOL and EVAA); funding is percent per interval.
- The latest completed hourly OI includes the rejection candle only when that candle closes on the hour; otherwise it predates part or all of the breakout. This limits what 'OI expanded during the breakout' can mean.
- Per contract: `data_audit.csv`.
