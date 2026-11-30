# EPES: correction and restart of stage one (2026-11-30 05:34 UTC, before any result was looked at)

Approved by prachi. No threshold, weight, entry rule, exit rule, cost or pass criterion changes. The pre-registration and Amendment v2 are unchanged.

## Superseded run
Run 1 (code acdf488) was stopped part-way during stage one. It had written no trade file and no result was read. Its log and event list are kept as superseded (`epes_superseded_run1/` in the session's work folder); this note and git hold its code version.

## X7 benchmark
- Fault: the primary random draw took X7's level from the latest pivot low; EPES uses the pivot low between the event peak and the lower high.
- Fix: both now call one function, `breakdown_level`. X7 has its own draws from bars where that level exists and the signal close is below it, as EPES requires at entry. The other six exits keep their draws. Eligible X7 bars are counted.
- Secondary diagnostics keep their documented definitions.
- Verified on synthetic series (`backend/tests/test_epes_benchmark.py`): same level, same trade from the same bar, no draw already past its exit.

## Volume within the hour
- **No entry-time decision uses volume after the signal.** The liquidity filter sums 15m bars closed by the signal; pump detection and the no-trade rules use closed bars; whether a trade is taken, its stop and its size use prices known at the fill's open.
- **One cost estimate does use it:** slippage on each fill (entry and exits) = max(floor, 100 bps x sqrt(order USD / that clock hour's USD volume)), where the hour includes minutes after the fill. It changes the fill price and so the profit, never the decision. Kept, as the frozen design words it. Tested: multiplying later volume leaves entry, time and stop identical.

## Split boundaries
- An event can use data up to 72h (entry window) + 168h (holding and measurement) + 1h (the fill hour) after it.
- A train event is **dropped** if that reaches the first validation event of its pump definition; a validation event if it reaches the first holdout event. The same rule for strategy and random draws. Nothing is truncated; dropped events are counted.
- The run stops with an error if any trade ends past its boundary.
- Bitcoin regime labels for a train/validation report use no price on or after the holdout start.
- Stage one still reads pump dates of all periods to place the splits, and computes nothing for holdout events.

## Freeze for run 2
| Item | SHA-256 |
|---|---|
| backend/app/delta_lab/epes.py | 69a35becb585f6d96a105e0318b02e3689c4dc29335a1f7673786226213b1e8d |
| backend/app/delta_lab/epes_report.py | f1f909b49880dd3becbd44c3385f0f65f5f102f331947d1b4ea2d45d782fba67 |
| backend/tests/test_epes_benchmark.py | 7b624b934ee3c2df46b8a9e809afef8c42fe2780456e23fc45f4b009cd879c1d |
| reports/epes/config_products.json | d8fff4bee538bc23ae44ec0fe9bb03cf96d157aa3ce815d1488ceaad09bd3041 |
| reports/epes/data_manifest.sha256 (858 files, unchanged) | 7e96ba8ce8d792878a0edf43d4e4a05fc7dd11ccffd2d2629a5b4533c96b87e9 |
| reports/epes/preregistration.md | 96ed30378bb422522c829d1d4ee269c0e0505a53f429f0488f14572334b13f31 |

Checks on this code: look-ahead 179/0; audit on 15m, 30m, 1h 480/0 and detection 100/0; synthetic tests 3 passed.
