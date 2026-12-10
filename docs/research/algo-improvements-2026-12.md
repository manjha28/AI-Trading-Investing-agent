# Algorithm research improvements — 2026-12

This branch is a research-only change set. It does not enable live execution, change broker credentials, or alter the live-strategy allowlist.

## Implemented correctness changes

### 1. Purge forward labels at ML time-split boundaries

The stock scanner previously selected train/validation/holdout rows using only the signal date. A sample near a boundary could therefore carry a label whose forward return resolved in the next split. The label outcome was not available at the earlier split's cutoff.

- `label_forward_return` now retains `label_end_d`, the actual per-symbol trading date at which the forward label resolves.
- Each split now admits only samples whose complete label window ends within that split.
- This is a true label-window purge using the symbol's stored trading calendar, rather than a rough fixed calendar-day embargo.
- Added tests for label-end dates and boundary purging.
- Added a 63-session equal-weighted tracked-universe return proxy for up/down regime diagnostics; the training report now includes regime-sliced AUC/top-decile precision and Brier score, plus overall Brier score. This is explicitly a diagnostic proxy, not an index benchmark.

The model, feature set, target thresholds, and published acceptance threshold are otherwise unchanged. Expect sample counts to fall, especially for the 252-session target. Re-run the frozen evaluation and report counts/AUC/precision before interpreting any change as improved predictive performance.

### 2. Keep order-block source candles inside the active session

The equity zone board already passed a session start index to the impulse detector, but its backward source-candle search could reach earlier than that index. A current-session impulse could therefore be assigned an opposite-coloured source candle from the prior session/warm-up history.

- The backward search is now bounded at the first active-session candle.
- Prior-session bars may still warm up ATR and breakout context, but cannot become the zone's source candle.
- Added a regression test with a prior-session source candle and a current-session impulse.

This changes only zone construction; the board remains context-only and does not emit entries or orders.

## Candidate experiments retained as experiments, not promoted rules

The following recommendations require the real candle store and the same execution/cost model used by the existing research. They should not be promoted based on in-sample scores.

1. **RSI(2):** compare the frozen baseline against one-at-a-time volatility-regime and market-trend filters. Preserve long and short results separately; compare against unfiltered RSI(2), buy-and-hold/market regime, and randomized entry controls. Use chronological walk-forward folds and a final untouched period.
2. **56-session momentum:** report separately by broad market regime; test whether the prior falling-market result is a conditional effect or a short-side exposure effect. Include a market benchmark and long-only/short-only ablations.
3. **R3 quiet-range breakout:** replicate the prior positive holdout exactly before changing any parameters. Then test one predeclared filter at a time, with conservative next-bar fills and realistic fees/slippage.
4. **EMA9 + VWAP and order-block entries:** retain as non-promoted baselines until a new test clears net costs and random-entry controls. Do not tune against the already-seen holdout.
5. **ML scanner:** after purging, report base rates, sample counts, AUC, top-decile precision, calibration, and performance by year/regime. Audit point-in-time universe membership/survivorship separately before any claim of stock-selection skill.

## Required before/after report

For each strategy and each fold, save: number of trades/signals, gross and net expectancy, profit factor, Sharpe (with stated sampling convention), max drawdown, exposure, turnover, fees, slippage, long/short split, and benchmark/random-control results. Include confidence intervals or bootstrap uncertainty where trade counts permit. Do not compare raw AUC or gross returns with net strategy P&L.

## Data limitation

No local production candle database or the user's private historical dataset is available to this GitHub-only change. Consequently, this branch does not fabricate a post-change backtest table. The code changes can be regression-tested in CI; the market-data experiments must be run against the user's stored, timestamped candles to produce valid before/after performance figures.
