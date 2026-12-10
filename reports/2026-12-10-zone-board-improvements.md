# Zone Board improvements — 10 Dec 2026

Plain-language progress log, updated as each item lands. Blocked items and open questions are called out, not hidden.

## Blocked
- **`page-reviews/2026-12-10-zone-board/` doesn't exist** anywhere in the repo or on this machine — needed for B1's screenshot comparison and a few exact acceptance numbers. Flagged to the user; proceeding with everything else.

## A1: tradeable filter — done
Zones hidden by default when: width < max(0.25xATR14, 0.15% of price); price < Rs 50; 20-session ADTV < Rs 10cr (or unknown — never a free pass). "Show untradeable (n)" toggle added, with a reason chip on each hidden zone. Backend + frontend, 6 new tests, all passing. Committed (`8bbd4a7`).

## A2: day-change vs from-open label — done
Committed (`374155f`).

## A3: clip bad opening-tick wicks — done
A 1-minute bar in the first 5 minutes of a session is clipped to its own body when its high/low sits more than 3x the 1-minute ATR(14) away from BOTH its open and close. Every clip is logged (`logger.info`, symbol + time + before/after values + how many ATRs it was). 2 new tests (clips a genuine bad wick; leaves a similar wick alone outside the first-5-minute window).

**NGLFINE last-price question, answered — not a bug.** Checked the real stored 1-minute bars directly: the 15:29 bar (the session's last minute) genuinely has open=2947.90, high=2947.90, **low=close=2938.80** — price fell and the minute closed at its low. Volume that minute: 39 shares. NGLFINE traded 1-56 shares per *minute* all session — it's essentially untradeable (and is exactly the kind of stock A1's new ADTV filter will hide going forward). The close our board shows (2938.80) is the real stored value, not a low mistakenly read as a close. The mismatch against Yahoo's reported close (2956.10) for the same window is a genuine raw-data difference between Dhan and Yahoo on an extremely illiquid name, not a candle-building defect in this codebase.

## Live-data and Telegram-watcher issues found and fixed along the way (not originally part of this list, but found while working on it today)
- A real syntax bug in `market_data.py` (duplicated keyword argument across 6 call sites, left by an unrelated concurrent change) was blocking the entire backend test suite — fixed before any zone-board test could even run.
- The live Telegram order-block watcher had a dedup bug (keyed zones by array index instead of timestamp, so the same zone re-alerted every ~5 minute cycle) and sent a burst of ~69 messages at today's market open. Killed, root-caused, fixed, verified in isolation, and restarted.
- Live market data is stale across the whole app (Zone Board and Market Watch both), confirmed directly (18-hour-old last bar at today's open) — root cause is no continuous equity-data ingestion on the VM. Attempted a shared fetch-loop fix; **blocked** on a real, reproducible provider error (`provider_symbol_unavailable` for short recent-window requests) that needs further investigation, likely requiring Dhan's live feed rather than the historical-backfill API. Not deployed in a broken state.
- Built and verified a `zone_board_snapshots` table + snapshotter script (the user's explicit "keep storing previous boards" request) — works correctly, just has nothing to capture yet until the live-data blocker above is resolved.

## Still to do
A4, A5, B1-B6 (B1 blocked on the missing screenshots), C1-C6 (mocks needed, will stop for approval before building), tests, deploy, production verification.
