# Alpha Discovery Lab: pre-registration (written 2026-11-30, before any test)

Research only. Rules and variants are in `strategy_catalog.md` and `backend/app/alpha_discovery/strategies.json` and are frozen by this commit. 11 strategies, 22 variants, one run.

## Data
- Delta India only: 15m candles stored on the VM, resampled upward (a higher bar needs all its parts); funding (`FUNDING:` series) and open interest (`OI:` series) to be downloaded per coin and stored on the VM. Nothing is substituted from another exchange.
- 2024-12-01 to 2026-11-25. A coin is eligible 30 days after its first candle. Liquidity and universe membership use only the previous 30 days (point in time). Liquidity floor: median daily volume of at least USD 500,000.
- Survivorship: only contracts listed today are available (262 live perpetuals; delisted ones are not served). Every result is therefore biased upward, most for small coins.

## Splits
- Train 2024-12-01 to 2026-01-31, validation 2026-02-01 to 2026-06-30, holdout 2026-07-01 to 2026-11-25. Trades open across a boundary are dropped (embargo = the maximum holding period).
- **The holdout is not untouched** for price-only ideas: this period was used in earlier research. A candidate therefore also needs a forward paper period before any claim of proof.

## Costs and execution
- Signals use completed bars; fills at the next bar's open. Stops fill at the worse of stop and open. Same-bar stop and target counts as stop.
- Taker 0.05% + 18% GST per side. Slippage per side: BTC/ETH/SOL/XRP 2 bps, other coins in the top 40 by volume 5 bps, the rest 10 bps. Funding at Delta's recorded rate at each settlement held. Stress: all costs doubled.
- No maker fills are assumed. Gross exposure capped at 2x; a position whose adverse move reaches the liquidation distance counts as lost at that price.

## Pass criteria (all required)
1. Net return positive in train, validation and holdout.
2. At least 100 trades (portfolio strategies: at least 100 daily returns in validation + holdout and 20 rebalances).
3. Block-bootstrap 90% interval of net mean over validation + holdout above zero.
4. Deflated Sharpe at least 0.95, counting every variant tried here plus the about 3,000 tried in earlier research.
5. Better than random: p below 0.05 against random selections of the same number of trades or the same portfolio sizes.
6. Still positive with doubled costs, without the 3 best trades, and without the best coin; no coin gives more than 25% of net profit.
7. Positive in at least two of bull (BTC 30-day return above +10%), bear (below -10%) and sideways; reported also for high and low BTC volatility.
8. Parameter check: both variants of a strategy have the same sign (control variants: the condition must add at least 2 bps a trade).

## Reporting
Return, annualised, drawdown, Sharpe, Sortino, Calmar, profit factor, win rate, average win and loss, expectancy in bps, trades, exposure, holding time, funding, fees and slippage, long vs short, per coin, per regime. Combinations are studied only among strategies that pass.

A pass is labelled PAPER_CANDIDATE_UNPROVEN and needs prachi's approval before any scanner change.

## Amendment 1 (30 Nov 2026, before any test): use the data already stored
- Delta data already on the VM is used first (15m candles, and funding for the 10 coins that have it); only missing candles, funding and open interest are downloaded, and then stored on the VM.
- **Supplementary replication on stored Binance data** (daily candles and funding, 920 symbols from 2022, some of which stopped trading), for the daily and weekly strategies only: AD-01, AD-02, AD-03, AD-04, AD-08, AD-10. Same rules, costs and liquidity floor; same three splits scaled to its span (60/20/20).
- Binance results are labelled Binance, reported in separate tables and never presented as Delta performance. They cannot make a strategy pass: the pass rule is applied to Delta. A strategy that passes on Delta but loses on Binance is reported as not replicated. This partly addresses survivorship and the short Delta history; it does not remove either.

## Amendment 2 (30 Nov 2026, before any test): universe and survivorship
- Correction: delisted Delta perpetuals ARE available. The products endpoint lists 26 expired contracts and their history is still served. They are part of the universe up to their settlement time. History after settlement is stale and is cut. A delisted contract with no settlement time (FTMUSD) is cut where trading volume stops.
- A position open when a contract is delisted is closed at its last price before settlement, with normal costs.
- Binance: the stored set covers 920 of the 923 USDT perpetuals in the public archive. The Binance window ends 2026-10-31, where the stored data ends; nothing newer is downloaded. Bars with no volume (after a delisting) are cut.
- Approval gate: no strategy is implemented or backtested until prachi explicitly approves the shortlist.
