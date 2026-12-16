# Institutional research implementation report

**Branch:** `feature/institutional-equity-research`
**Environment:** local Windows checkout; production and live VM were not accessed or changed.

## Audit and existing capabilities

The complete code-path and capability inventory is in `institutional_research_audit.md`; the proposed staged architecture is in `institutional_research_implementation_plan.md`. Nexus already has horizon research scoring/verdicts, historical fundamentals, market technicals, news/sentiment, relative valuation, owner-scoped notes/sources, and an NSE XBRL collector. These existing systems were reused; no competing verdict or valuation engine was introduced.

The NSE collector is `backend/app/services/nse_data.py`. It parses filed XBRL results, selected balance-sheet and annual cash-flow facts (including selected working-capital balances, investing/financing cash flows, capex, taxes and dividends where tagged), and ownership/pledge snapshots. Newly parsed noncanonical facts retain source/basis/fetched-time provenance in the existing `extra_metrics` field. It paces requests, caches raw responses, backs off, and stops after repeated failures. Collection is controlled by separate feature flags and must retain its deployment configuration. It is not a complete 5–10-year normalized financial ledger, and it does not cover all governance disclosures. The separate broad governance adapter remains disabled. No second NSE endpoint crawler was added; that would duplicate the existing collector. Additional issuer-page collection should extend the existing robots-aware source registry only for accessible sources whose terms allow automated requests.

## Implemented in this branch

- Added deterministic cash-conversion review to the existing research brief. It requires adjacent annual periods with matching known currency and statement basis, preserves missingness, links evidence fields, labels indicators as provisional, and is not used by the trading verdict.
- Added a Research statements UI for the existing owner-supplied saved-page import endpoint. It displays the import outcome and period coverage and offers a research rerun. It does not trigger an online fetch.
- Corrected audit/plan descriptions to recognize the existing NSE results/shareholding scraper and its limitations.
- No database migration; the new review is stored in the existing JSON brief section, and additional NSE facts use the existing provenance-bearing `extra_metrics` JSON. No APIs were introduced; the existing gap-fill API is used.

## Not implemented / blocked

The requested institutional report, broad business/management evidence ledger, multi-method intrinsic valuation and reverse DCF, eight-category long-term scorecard, broader governance-event coverage, screener integration, and cross-sector real-company reconciliation remain incomplete. They need additional sourced facts and substantial model/API/UI work; this branch does not claim institutional-grade coverage. Local Postgres was unreachable, so migration state, `alembic check`, and live database coverage could not be verified. Real-company filing reconciliation was not completed. Production configuration was not inspected or changed.

## Validation

- Backend: `tests/test_financial_forensics.py`, `tests/test_nse_data.py`, and `tests/test_screener_import.py`: **55 passed** in the final combined run.
- Frontend: `src/pages/ResearchReport.test.tsx` — **23 passed**.
- Ruff on the changed Python implementation/test paths — **passed**.
- Frontend production build: `npm run build` passed; Vite emitted its existing `lucide-react` `use client` directive notice.
- `alembic check` — not run because Postgres was unreachable.
- Real-company validation — not run; no DB and no source filings ingested for reconciliation in this environment.

## Limits and follow-up

The saved-page import currently accepts the format handled by the existing Screener parser; it is not a general PDF or issuer-website parser. The NSE parser only extracts fields explicitly recognized in its XBRL taxonomy mapping; tag availability and statement format vary by issuer and filing. Broader sources should be added through the existing permitted-access source workflow, with parser-level fixtures and source-period reconciliation before any new metrics are shown as covered.
