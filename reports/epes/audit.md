# EPES: audit and freeze (30 Nov 2026)

Stage one (train and validation) was running while this was written. **No EPES result has been looked at. Holdout results have not been computed.**

## 1. The look-ahead failures found before the first run
The first check (179 comparisons) found 2 mismatches, both in the 24-hour liquidity filter on 15m:

| Case | Old rule, full data | Old rule, future removed | Committed rule, both |
|---|---|---|---|
| 1000SATSUSD 2025-05-14 05:45 | 642,023 (passes) | 466,989 (fails) | 618,505 (passes) |
| ACTUSD 2026-06-30 14:45 | 503,620 (passes) | 484,978 (fails) | 527,683 (passes) |

- **Cause:** the old line summed hourly bars: `x["usd1h"][now - 24h : now - 1ns]`. The hour containing `now` was included whole, with minutes that had not happened.
- **Correction (before the first run, in commit acdf488):** `x["usd15"][now - 24h : now - 1ns]`, 15m bars closed by now. The old line was never committed.
- The ACTUSD bar is in June 2026; only data values were compared, no trade or outcome.

## 2. Post-commit audit (`epes_audit.py`, imports the committed code unchanged)
- 12 coins not used by the first check, events before 2026-05-01, **15m, 30m and 1h**: 160 checks each, with everything after the signal bar removed and, separately, replaced by noise. Peak, lower high, signals, structure, score, no-trade conditions, data filter and 24h USD volume: **0 mismatches**. Pump detection (P1-P5): 100 checks, 0 mismatches.
- The first audit attempt reported 212 mismatches. That was a fault in the audit script: it listed all bar states before reading them, and the states share growing containers. The run reads each state as it is produced. The script was fixed; `epes.py` was not touched.

**Two things the audit does not clear, left as they are (frozen):**
- Slippage uses the full volume of the hour containing a fill, including minutes after it. The design says "that hour's volume". It affects costs, not which trades are taken.
- Splits are by event date with no embargo: a train or validation trade can run up to 7 days past the boundary, so the last validation trades use prices from the first holdout week.
- Stage one also detects the pump dates of all periods (needed to place the split). It computes no signal, trade or outcome for holdout events.

## 3. Benchmark
- In `epes_report.py`, `PRIMARY = "strict"` is the only benchmark used by "beats random" (train and validation) and by the squeeze "at most half" test. Causal, borrowed, after-peak and broad are written under "diagnostics" and enter no check.
- Strict draws (in `epes.py`) are bars with a confirmed lower high and the same stop formula as the strategy, same data and 25% limits.
- **One difference found:** for exit X7 only, a random trade's breakdown level is the latest confirmed pivot low, while the strategy uses the pivot low between the peak and the lower high. So X7's comparison is not identical. The other six exits are. Not changed; prachi to decide.
- The evaluation code was **written after stage one started**, before any result was read, and tested only on synthetic rows.

## 4. Contract volume to USD
Candle volume is in contracts: USD = volume x contract value x price. Checked on 30 Nov against Delta's product specifications, using 24h of 1m candles against Delta's own ticker:

| Symbol | Contract value | Base volume, candles / ticker | USD, candles / ticker |
|---|---|---|---|
| BTCUSD | 0.001 | 1.002 | 1.002 |
| BCHUSD | 0.01 | 0.998 | 0.998 |
| BNBUSD | 0.1 | 1.002 | 1.002 |
| AAVEUSD | 1 | 1.005 | 1.005 |
| ARIAUSD | 10 | 0.995 | 0.995 |
| AIOTUSD | 100 | 0.994 | 0.995 |
| JCTUSD | 1000 | 1.015 | 1.015 |
| AKEUSD | 10000 | 1.000 | 1.000 |

Independent of market data: the account's own 1-contract BTCUSD trade of 30 Nov (59,219 to 60,221) realised $1.002, which is 1,002 points x 0.001. Limit: today's contract values are assumed for the whole history.

## 5. Freeze
| Item | SHA-256 |
|---|---|
| `backend/app/delta_lab/epes.py` (commit acdf488) | 0298a8c8a5f709431af075eb9eb2c820e2afa9546268ccb15bcedbb97c17a8ce |
| `backend/app/delta_lab/epes_report.py` | ea71edc440c35eda883443c7fb2c4ffc7839d1e3f5907e202edc05ee11866dd2 |
| `reports/epes/config_products.json` (contract values, settlement, funding interval) | d8fff4bee538bc23ae44ec0fe9bb03cf96d157aa3ce815d1488ceaad09bd3041 |
| `reports/epes/data_manifest.sha256` (every input data file) | 7e96ba8ce8d792878a0edf43d4e4a05fc7dd11ccffd2d2629a5b4533c96b87e9 |
| `reports/epes/preregistration.md` | 96ed30378bb422522c829d1d4ee269c0e0505a53f429f0488f14572334b13f31 |

No threshold, weight, entry, exit or pass criterion was changed. Holdout is computed only by `--stage holdout` and `epes_report --include-holdout`; neither runs without prachi's approval.
