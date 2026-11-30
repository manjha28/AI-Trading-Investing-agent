# Failed breakout with positioning: result (30 Nov 2026)

Research only. Decision support, not investment advice. **All results are hypothetical.** Rules: `preregistration.md` (unchanged after results). Data checks: `data_audit.md`. Tables: `train.md`, `validation.md`.

## Verdict: fails the pass rule
- **Net:** every one of the 16 variants loses after costs in both periods (about -29 to -61 bps a trade). Median cost is about 37 bps, mostly modelled slippage on small coins.
- **Gross, short side:** positive in train and validation (0.2 to 8.6 bps) and ahead of random entries (about +4 to +15 bps).
- **Gross, long side:** mostly negative, and clearly negative in validation (-10 to -20 bps).
- **Majors (BTC, ETH, SOL, XRP):** the short side has no gross edge (-4 to +4 bps).
- **Positioning:** open-interest expansion adds nothing consistent. The complete strategy beats price rejection alone in train (short 3R: 7.0 against 4.0) and trails it in validation (5.4 against 8.6). Funding context helps the short side's comparison with random, not reliably its gross.
- **Limit:** the latest completed hourly OI often predates the breakout candle.
- Periods used: Dec 2024 to 18 Mar 2026. Later data were not read.
