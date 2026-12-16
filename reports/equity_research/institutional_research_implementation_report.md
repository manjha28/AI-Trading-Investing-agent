# Institutional research implementation report

**Branch:** `feature/institutional-equity-research`
**Environment:** local Windows checkout. This research milestone made no production changes. Production values referenced below were observed read-only during the separate, previously authorized main deployment task; they are not a feature-branch database snapshot.

## Audit and existing capabilities

The complete code-path and capability inventory is in `institutional_research_audit.md`; the proposed staged architecture is in `institutional_research_implementation_plan.md`. Nexus already has horizon research scoring/verdicts, historical fundamentals, market technicals, news/sentiment, relative valuation, owner-scoped notes/sources, and an NSE XBRL collector. These existing systems were reused; no competing verdict or valuation engine was introduced.

The NSE collector is `backend/app/services/nse_data.py`. It parses filed XBRL results, selected balance-sheet and annual cash-flow facts (including selected working-capital balances, investing/financing cash flows, capex, taxes and dividends where tagged), and ownership/pledge snapshots. Newly parsed noncanonical facts retain source/basis/fetched-time provenance in the existing `extra_metrics` field. It paces requests, caches raw responses, backs off, and stops after repeated failures. Collection is controlled by separate feature flags and must retain its deployment configuration. It is not a complete 5–10-year normalized financial ledger, and it does not cover all governance disclosures. The separate broad governance adapter remains disabled. No second NSE endpoint crawler was added; that would duplicate the existing collector. Additional issuer-page collection should extend the existing robots-aware source registry only for accessible sources whose terms allow automated requests.

## Implemented in this branch

- Added deterministic cash-conversion review to the existing research brief. It requires adjacent annual periods with matching known currency and statement basis, preserves missingness, links evidence fields, labels indicators as provisional, and is not used by the trading verdict.
- Added a Research statements UI for the existing owner-supplied saved-page import endpoint. It displays the import outcome and period coverage and offers a research rerun. It does not trigger an online fetch.
- Corrected audit/plan descriptions to recognize the existing NSE results/shareholding scraper and its limitations.
- No database migration; the new review is stored in the existing JSON brief section, and additional NSE facts use the existing provenance-bearing `extra_metrics` JSON. No APIs were introduced; the existing gap-fill API is used.

## Not implemented / blocked at the earlier implementation baseline

The requested institutional report, broad business/management evidence ledger, multi-method intrinsic valuation and reverse DCF, eight-category long-term scorecard, broader governance-event coverage, screener integration, and cross-sector real-company reconciliation remain incomplete. They need additional sourced facts and substantial model/API/UI work; this branch does not claim institutional-grade coverage. Local Postgres was unreachable, so migration state, `alembic check`, and live database coverage could not be verified. Real-company filing reconciliation was not completed. Production configuration was not inspected or changed.

## Validation at the earlier implementation baseline (superseded below)

- Backend: `tests/test_financial_forensics.py`, `tests/test_nse_data.py`, and `tests/test_screener_import.py`: **55 passed** in the final combined run.
- Frontend: `src/pages/ResearchReport.test.tsx` — **23 passed**.
- Ruff on the changed Python implementation/test paths — **passed**.
- Frontend production build: `npm run build` passed; Vite emitted its existing `lucide-react` `use client` directive notice.
- `alembic check` — not run because Postgres was unreachable.
- Real-company validation — not run; no DB and no source filings ingested for reconciliation in this environment.

## Limits and follow-up

The saved-page import currently accepts the format handled by the existing Screener parser; it is not a general PDF or issuer-website parser. The NSE parser only extracts fields explicitly recognized in its XBRL taxonomy mapping; tag availability and statement format vary by issuer and filing. Broader sources should be added through the existing permitted-access source workflow, with parser-level fixtures and source-period reconciliation before any new metrics are shown as covered.

## Validation and implementation update — 2026-12-17

### Validated and corrected

- Statical migration review: 101 unique revision files form a single chain to `0101_dhan_rate_slots`; no duplicate revisions or missing parents. `0101` is additive by source inspection. A prior read-only production check on main reported that revision at head, but no before/after row baseline exists. Local Postgres is unreachable, so populated-database migration and record-integrity validation remain incomplete. A prior production `alembic check` reported metadata/schema drift; this was left untouched.
- Seven FY25 NSE filing XBRL documents were downloaded through the existing 2.2-second paced NSE client and parsed: Aarti Industries, TCS, Bajaj Finance, HUL, L&T, Cochin Shipyard and HDFC Bank. The annual and Q4 contexts were read separately. The reconciliation table with exact values, deltas and official links is in `real_company_reconciliation.md`.
- Corrected exact conflict handling in `nse_data.py`: any unequal provider value is now logged and NSE's filed value replaces it. This removes the old 2% tolerance that mislabeled different PAT definitions as NSE-confirmed and allowed stale revenue to survive.
- Added the observed bank-specific XBRL aliases for `InterestEarned` and `ProfitLossForThePeriod`/related profit tags. Added HTTPS/NSE-host-validated per-field filing URLs in existing JSON provenance and exposed links in the financial statements and cash-flow review UI. There is no schema migration; older rows need a normal collection re-run to acquire links and correct data.
- Existing user-supplied Screener statement import was exercised via the existing named service test, not a live owner import; no imported user row was available to compare.
- Cash conversion is deterministic Decimal sum(CFO)/sum(PAT) over adjacent annual values and its code tests pass. However, sources/bases are checked at row level, not every individual field, and profit definition is not canonical. This calculation must not be treated as fully institutionally validated until those two gaps are fixed.

### Still incomplete

No validated multi-year standardized statement ledger, forensic governance pipeline, management-execution ledger, competitive advantage analysis, sector-mapped peers, DCF/reverse DCF/scenarios, institutional-only scorecard, comprehensive report generator or screener integration has been completed. The production verdict and scoring logic were not modified. The existing governance adapter is not wired into current verdict composition. Four-quarter aggregation, comprehensive consolidated/standalone reconciliation, CFO cross-checks for every company, data-row preservation against a pre-migration snapshot, and source links for old rows remain incomplete. Institutional conclusions and completion are not claimed.

### Current test and lint status

The validation sections above are the earlier implementation baseline and are superseded by the updated results below. Final results for this update are:

- Backend `test_nse_data.py`, `test_financial_forensics.py`, `test_screener_import.py`: **59 passed**, 2 dependency deprecation warnings.
- Ruff on the changed backend implementation and test files: **passed**.
- Frontend `ResearchReport.test.tsx`: **24 passed**.
- `npm run build`: **passed**; Vite printed the existing `lucide-react` `use client` directive warnings.
- Frontend `npm run lint:tokens`: **could not pass in this checkout**. The script constructs an invalid `C:\\C:\\...` path on Windows from `URL.pathname`; its ignored `lint-tokens.baseline.json` is also absent. No lint infrastructure or ignored baseline was changed. The task's new UI additions use a CSS class and introduce no inline color/style values, but full token-lint status remains unverified.
- `alembic check` and migration upgrade on local populated data: **not run**, because local Postgres is unreachable. The separate prior main deployment check reported schema metadata drift and it remains unresolved.
- Production deployment: **none for this research task**. Current financial values have not been repaired in any database; the exact-source behavior takes effect only when the existing collector runs again.
