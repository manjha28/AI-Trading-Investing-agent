# Source research (as of 2026-11-30)

**Verdict so far: no source shows a strategy I would trust without reproducing it. The best leads are slow trend, cross-sectional funding carry, and ideas that use open interest, which we can now get from Delta.** Nothing has been tested.

34 sources. How far each was read: **text** = I downloaded and read the page or paper text (abstract and parts, not every page); **code** = read the source file; **search** = only a search-result summary, so treat its numbers as unverified.

**Not accessed:** Reddit (blocked for this tool), so no Reddit thread was reviewed. X was not opened; one thread is known only from a search summary. Google Scholar and SSRN full texts were mostly not retrieved.

Grades rate the evidence, not profitability.

## S01 · Zarattini, Pagani, Barbon: Catching Crypto Trends (SFI 25-80)
[https://ideas.repec.org/p/chf/rpseri/rp2580.html](https://ideas.repec.org/p/chf/rpseri/rp2580.html) · paper · read: text · grade **B**
- Reported: Donchian ensemble on top-20 liquid coins: net Sharpe above 1.5, alpha 10.8% a year vs BTC; survivorship-free data since 2015
- Assessment: Strongest trend evidence found. Exact stop and sizing rules not read (full PDF not retrieved). Long-only.

## S02 · Authors' page for Catching Crypto Trends
[https://abarbon.com/papers/catching-crypto-trends](https://abarbon.com/papers/catching-crypto-trends) · paper · read: text · grade **B**
- Reported: Ensemble of Donchian lookbacks with volatility-based sizing
- Assessment: Confirms the construction.

## S03 · Concretum summary of the same paper
[https://concretumgroup.com/catching-crypto-trends-a-tactical-approach-for-bitcoin-and-altcoins/](https://concretumgroup.com/catching-crypto-trends-a-tactical-approach-for-bitcoin-and-altcoins/) · research note · read: search · grade **C**
- Reported: Lookbacks 5,10,20,30,60,90,150,250,360 days; costs tested at 0.10-0.50%
- Assessment: Secondary; used only for the lookback list.

## S04 · AdaptiveTrend (arXiv 2602.11708)
[https://arxiv.org/abs/2602.11708](https://arxiv.org/abs/2602.11708) · paper · read: text · grade **C**
- Reported: 6-hour trend with trailing stop, monthly coin selection, 70/30 long/short: Sharpe 2.41, drawdown -12.7%, 150+ pairs 2022-2024
- Assessment: Many chosen components and one short window; Sharpe that high with that drawdown is suspect until reproduced.

## S05 · Liu, Tsyvinski, Wu: Common risk factors in cryptocurrency (NBER w25882)
[https://www.nber.org/papers/w25882.pdf](https://www.nber.org/papers/w25882.pdf) · paper · read: text · grade **B**
- Reported: Weekly quintile long-short: 1-4 week momentum about 2.5-4.1% excess per week
- Assessment: Old sample, gross of costs, many tiny coins that cannot be traded on Delta.

## S06 · Zaremba et al.: Up or down? Short-term reversal, momentum, liquidity
[https://ideas.repec.org/a/eee/finana/v78y2021ics1057521921002349.html](https://ideas.repec.org/a/eee/finana/v78y2021ics1057521921002349.html) · paper · read: text · grade **B**
- Reported: Daily reversal across 3600+ coins, driven by illiquidity; the largest coins show daily momentum instead
- Assessment: Useful and testable split by liquidity; reversal sits where costs are highest.

## S07 · Han, Kang, Ryu: momentum under realistic assumptions (SSRN)
[https://acfr.aut.ac.nz/__data/assets/pdf_file/0009/918729/Time_Series_and_Cross_Sectional_Momentum_in_the_Cryptocurrency_Market_with_IA.pdf](https://acfr.aut.ac.nz/__data/assets/pdf_file/0009/918729/Time_Series_and_Cross_Sectional_Momentum_in_the_Cryptocurrency_Market_with_IA.pdf) · paper · read: search · grade **B**
- Reported: With costs and intraday moves many momentum portfolios are liquidated; time-series stronger than cross-sectional
- Assessment: Contradicts S5 and S1's optimism; reason to model liquidation and costs.

## S08 · A trend factor for the cross-section of crypto returns (JFQA 2024)
[https://jfqa.org/wp-content/uploads/2024/09/24955-trend-factor-cross-section-crypto-returns.pdf](https://jfqa.org/wp-content/uploads/2024/09/24955-trend-factor-cross-section-crypto-returns.pdf) · paper · read: search · grade **B**
- Reported: Multi-moving-average trend signal survives costs, including in large coins
- Assessment: PDF returned 404 to me; rules unverified, so not implemented.

## S09 · He, Manela, Ross, von Wachter: Fundamentals of perpetual futures
[https://arxiv.org/abs/2212.06888](https://arxiv.org/abs/2212.06888) · paper · read: text · grade **A**
- Reported: Perp-spot deviations are large, co-move and are shrinking; funding arbitrage is not risk free
- Assessment: Theory for why carry exists and why it is not free money.

## S10 · Christin, Routledge, Soska: The crypto carry trade
[https://www.andrew.cmu.edu/user/azj/files/CarryTrade.v1.0.pdf](https://www.andrew.cmu.edu/user/azj/files/CarryTrade.v1.0.pdf) · paper · read: text · grade **B**
- Reported: Short futures + long spot: in-sample Sharpe 7-10
- Assessment: In-sample, early years.

## S11 · Cryptocurrency as an investable asset class (arXiv 2510.14435)
[https://arxiv.org/pdf/2510.14435](https://arxiv.org/pdf/2510.14435) · paper · read: text · grade **B**
- Reported: BTC carry Sharpe 6.45 over 2020-2025, 4.06 from 2024, negative in 2025
- Assessment: Carry has decayed; strongest contradiction to funding-harvest claims.

## S12 · Alpha research paper 2: funding carry (30 Binance perps, 2023-2026)
[https://bryanvine.github.io/alpha-research/paper2.html](https://bryanvine.github.io/alpha-research/paper2.html) · audit blog · read: text · grade **B**
- Reported: Cash-and-carry +5.6%/yr and decaying. Cross-sectional funding factor (long low, short high) net out-of-sample Sharpe 0.39, deflated 0.63, overfit probability 0.81
- Assessment: Careful and self-critical, but one unreviewed author. Basis of AD-04.

## S13 · Alpha research paper 3: statistical arbitrage
[https://bryanvine.github.io/alpha-research/paper3.html](https://bryanvine.github.io/alpha-research/paper3.html) · audit blog · read: text · grade **B**
- Reported: PCA reversion and cointegration pairs: no net edge; 210 pairs that pass in sample lose out of sample
- Assessment: Matches our own pairs failure. Pairs rejected.

## S14 · Tadi, Kortchemski: dynamic cointegration pairs (arXiv 2109.10662)
[https://arxiv.org/abs/2109.10662](https://arxiv.org/abs/2109.10662) · paper · read: text · grade **C**
- Reported: Beats buy-and-hold on BitMEX
- Assessment: Beating buy-and-hold is a weak bar.

## S15 · Quantitative Finance 26(5): crypto pairs
[https://econpapers.repec.org/RePEc:taf:quantf:v:26:y:2026:i:5:p:799-821](https://econpapers.repec.org/RePEc:taf:quantf:v:26:y:2026:i:5:p:799-821) · paper · read: search · grade **C**
- Reported: Best out-of-sample Sharpe per pair 0.69, drawdown 15%
- Assessment: Modest; conflicts with S13.

## S16 · Funding-crowding edge survives only in panic regimes
[https://askrubyai.github.io/blog/posts/2026-02-26-funding-regime-filter/index.html](https://askrubyai.github.io/blog/posts/2026-02-26-funding-regime-filter/index.html) · blog · read: text · grade **C**
- Reported: Funding mean reversion on BTC/ETH 2022-2026 with 4 bps round trip: edge only in high-stress periods
- Assessment: Two coins and cheap costs. Supports testing a regime split.

## S17 · I built a delta-neutral funding arbitrage bot
[https://jyotirmoy17.github.io/post-crypto-bot.html](https://jyotirmoy17.github.io/post-crypto-bot.html) · blog · read: text · grade **C**
- Reported: Persistence filter removed 96% of entries; four trades made 69% of profit
- Assessment: Concentration warning.

## S18 · PietroC21/Crypto-PerpetualFutures strategy.py
[https://raw.githubusercontent.com/PietroC21/Crypto-PerpetualFutures/main/strategy.py](https://raw.githubusercontent.com/PietroC21/Crypto-PerpetualFutures/main/strategy.py) · code · read: code · grade **C**
- Reported: Funding z-score carry with OI, order-book and SPY filters; 4 bps taker
- Assessment: Many filters; order-book history needed that we do not have.

## S19 · codein123-afk cross-sectional momentum
[https://raw.githubusercontent.com/codein123-afk/Cross_Sectonal_Momentum_Cryptocurrency/main/README.md](https://raw.githubusercontent.com/codein123-afk/Cross_Sectonal_Momentum_Cryptocurrency/main/README.md) · code · read: text · grade **D**
- Reported: 7 coins hourly; test Sharpe 2.81; 'all returns are gross of transaction costs'
- Assessment: Rejected: gross of costs with hourly turnover.

## S20 · Jamestilfords/statarb-crypto
[https://raw.githubusercontent.com/Jamestilfords/statarb-crypto/main/README.md](https://raw.githubusercontent.com/Jamestilfords/statarb-crypto/main/README.md) · code · read: text · grade **C**
- Reported: 12-hour reversal Sharpe 3.6 at 20 bps costs, 0.16 at 40 bps; momentum negative
- Assessment: Shows how a headline Sharpe disappears with costs.

## S21 · abailey81/Crypto-Statistical-Arbitrage
[https://raw.githubusercontent.com/abailey81/Crypto-Statistical-Arbitrage/main/README.md](https://raw.githubusercontent.com/abailey81/Crypto-Statistical-Arbitrage/main/README.md) · code · read: text · grade **C**
- Reported: Multi-strategy stat-arb write-up
- Assessment: Not reproduced; nothing taken.

## S22 · Yaskoi optimal market making on crypto
[https://raw.githubusercontent.com/Yaskoi/Optimal-Market-Making-on-Crypto-Markets/main/README.md](https://raw.githubusercontent.com/Yaskoi/Optimal-Market-Making-on-Crypto-Markets/main/README.md) · code · read: text · grade **C**
- Reported: Cartea-Jaimungal with order-flow imbalance on 1-second BTC; frictions exceed gross for plain Avellaneda-Stoikov
- Assessment: Needs tick and book data.

## S23 · Maker fill likelihood vs post-fill returns (arXiv 2502.18625)
[https://arxiv.org/abs/2502.18625](https://arxiv.org/abs/2502.18625) · paper · read: text · grade **A**
- Reported: Live experiment: orders that fill easily tend to lose after filling
- Assessment: Strong reason not to model market making from candles.

## S24 · Explainable patterns in crypto microstructure (arXiv 2602.00776)
[https://arxiv.org/abs/2602.00776](https://arxiv.org/abs/2602.00776) · paper · read: text · grade **B**
- Reported: Order-flow imbalance predicts very short returns on 1-second Binance data
- Assessment: Data we lack.

## S25 · Lim: October 2025 liquidation cascade on Hyperliquid
[https://journals.lincoln.ac.nz/index.php/JFDA/article/view/1395](https://journals.lincoln.ac.nz/index.php/JFDA/article/view/1395) · paper · read: text · grade **C**
- Reported: Spreads recovered quickly, depth stayed 66-79% of before
- Assessment: One event, one venue. Informs slippage stress.

## S26 · FTI: the crypto crash of October 2025
[https://www.fticonsulting.com/insights/articles/crypto-crash-october-2025-leverage-met-liquidity](https://www.fticonsulting.com/insights/articles/crypto-crash-october-2025-leverage-met-liquidity) · consultancy · read: search · grade **C**
- Reported: Top-of-book depth fell over 90%; auto-deleveraging
- Assessment: Context for tail risk.

## S27 · Shen, Urquhart, Wang: Bitcoin intraday time-series momentum
[https://centaur.reading.ac.uk/100181](https://centaur.reading.ac.uk/100181) · paper · read: search · grade **B**
- Reported: Early high-volume sessions predict later-session returns
- Assessment: Testable; costs likely decisive.

## S28 · Ozdamar, Akdeniz, Sensoy: lottery preferences and the MAX effect
[https://ideas.repec.org/a/spr/fininn/v7y2021i1d10.1186_s40854-021-00291-9.html](https://ideas.repec.org/a/spr/fininn/v7y2021i1d10.1186_s40854-021-00291-9.html) · paper · read: search · grade **B**
- Reported: Coins with extreme daily gains are priced differently (MAX effect)
- Assessment: Direction of the portfolio rule must be fixed before testing; sources disagree (see S29).

## S29 · MAX momentum in cryptocurrency markets
[https://research.birmingham.ac.uk/en/publications/max-momentum-in-cryptocurrency-markets/](https://research.birmingham.ac.uk/en/publications/max-momentum-in-cryptocurrency-markets/) · paper · read: search · grade **C**
- Reported: High-MAX coins continue to outperform
- Assessment: Opposite sign to the equity lottery effect: a real contradiction.

## S30 · Glassnode: inferring leveraged positioning from price and open interest
[https://insights.glassnode.com/leverage-position-openings-and-closures](https://insights.glassnode.com/leverage-position-openings-and-closures) · industry · read: search · grade **C**
- Reported: Price with rising or falling OI separates new positions from forced or voluntary closing
- Assessment: A framework, not a tested strategy. Basis of AD-05 to AD-07.

## S31 · CoinGecko/Animoca/Messari listing studies (via CryptoSlate and others)
[https://cryptoslate.com/tokens-display-up-to-negative-70-median-returns-after-cex-listing-animoca-research/](https://cryptoslate.com/tokens-display-up-to-negative-70-median-returns-after-cex-listing-animoca-research/) · industry · read: search · grade **C**
- Reported: Most newly listed tokens fall heavily within a year
- Assessment: Spot listings, not perps; delisted contracts are not available to us.

## S32 · X thread: funding-rate carry (vendor)
[https://x.com/Hypercroc_xyz/status/2020778896933720177](https://x.com/Hypercroc_xyz/status/2020778896933720177) · social · read: search · grade **D**
- Reported: Funding positive 84-87% of the time
- Assessment: Vendor, unaudited. I did not open X itself.

## S33 · CERGE-EI WP730: returns from liquidity provision
[https://www.cerge-ei.cz/pdf/wp/Wp730.pdf](https://www.cerge-ei.cz/pdf/wp/Wp730.pdf) · paper · read: search · grade **C**
- Reported: Short-term reversal returns concentrate in particular conditions
- Assessment: Supports splitting reversal tests by volatility.

## S34 · Delta India public API (products, history candles incl. OI: and FUNDING:)
[https://api.india.delta.exchange/v2/products/BTCUSD](https://api.india.delta.exchange/v2/products/BTCUSD) · exchange data · read: text · grade **A**
- Reported: Taker 0.05%, maker 0.02%; open-interest and funding history for listed contracts
- Assessment: Verified by request on 30 Nov for BTCUSD and SOLUSD back to Dec 2024. Corrects our earlier statement that Delta publishes no OI history.

