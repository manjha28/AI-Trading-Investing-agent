# Institutional research implementation plan

**Branch:** `feature/institutional-equity-research`
**Input:** `institutional_research_audit.md`
**Rule:** extend the current component-based research brief and canonical financial data; preserve the daily technical/recommendation pipeline, market-data source priority, news pipeline, execution, and broker code.

## Architecture

```text
Licensed/primary source adapters
        |
        v
Source registry + document/filing metadata + normalized statement facts
        |
        +--> deterministic financial trends and forensic checks
        +--> business / management evidence ledger (facts and dated claims)
        +--> existing technical engine and news/event pipeline (reuse as-is)
        |
        v
Sector-aware valuation methods + scenario calculations
        |
        v
Versioned evidence scorecard + confidence/coverage + governance gates
        |
        +--> stored institutional report / screener snapshot
        +--> existing Research API (additive response fields/routes)
        +--> existing stock detail and report UI
```

### Separation of responsibilities

- **Retrieval:** preserve and extend the existing rate-limited `services/nse_data.py` collector for its current NSE XBRL results/shareholding scope; do not create duplicate NSE polling. For uncovered issuers, use the existing robots-aware, host-rate-limited owner-provided IR source registry, and add parsing only for accessible, permitted statement pages/documents. Keep the existing saved-page import for owner-provided statements. Do not bypass access controls or source terms; no new paid dependency until authorized and configured.
- **Normalization:** canonical `FinancialFact` records carry instrument, metric, value, unit, currency, annual/quarterly period, standalone/consolidated basis, source, filing/publication/retrieval dates, original document identifier, restatement lineage and quality state. Retain raw-source reference/hash where permitted. Existing `InstrumentFundamental` rows remain intact and are adapted into this model; do not overwrite history.
- **Calculation:** pure deterministic Python functions accept normalized facts plus an as-of date. Decimal arithmetic for stored/displayed money and ratio boundaries; explicitly typed statistical transforms may continue to use float internally. No LLM-supplied figures. Every output includes formula/version, input fact references, period/basis/currency, freshness and missing-input reason.
- **Analysis:** separate business evidence, management commitments/outcomes, governance events and forensic accounting flags from numeric health metrics. Store fact/claim/evidence separately from analyst inference. Severity and unresolved/confirmed state are explicit; “no flag” is not “clean”.
- **Valuation:** preserve `services/valuation.py` relative-multiple code and provisional score. Add separate, versioned methods (FCFF DCF for suitable non-financials, residual-income/justified P/B for banks/NBFCs, SOTP only where segment inputs exist). Unsupported models return blocked/unknown. Add reverse DCF and margin-of-safety only after base cash-flow models reconcile.
- **Scoring:** add a distinct long-term investment scorecard with the requested eight dimensions and disclosed weights. Use component-level evidence coverage, confidence and score. A missing dimension reduces evidence coverage/confidence and is not assigned a favorable midpoint. Independent governance restrictions override the weighted total. Existing three-horizon technical recommendation logic remains unchanged.
- **Orchestration:** use existing research runs, job queue, leader controls and stored brief rather than a second worker architecture. Jobs are idempotent by instrument/as-of/model version, resumable, bounded, and failure-isolated by source and instrument. Store the model/data version on each result.
- **API/UI:** add optional report sections and new read-only endpoints without changing existing payload semantics. Extend `ResearchReport.tsx` / `StockFullDetails.tsx`; use existing component design, tables, charting, source links and stale/unknown styles. Screener filters query stored scorecard and canonical metrics; no recalculation on every browser render.

## Modules to modify

| Area | Existing home | Planned change |
|---|---|---|
| Financial fact schema / provenance | `backend/app/models/__init__.py`, `backend/app/models/fundamental_snapshots.py`, `backend/app/services/fundamentals.py`, `backend/app/services/screener_import.py` | Add additive normalized facts and filing metadata; bridge current Dhan/Yahoo/manual imports; never replace or delete existing records. |
| Fundamentals ingestion | `backend/app/services/fundamentals_feed.py`, `backend/app/services/fundamentals_backfill.py`, `backend/app/api/market_data.py` | Preserve existing source precedence and provider controls. Add only source adapters for licensed/official data and transparent coverage; don't modify broker integrations or market-data fallback policy. |
| Deterministic financial analysis | New pure module under `backend/app/services/` after exact names/files are approved by implementation step | Build line-item normalization, aggregation, TTM, CAGR, cash conversion, ratios, restatement handling and anomaly checks with strict period/basis/currency validation. |
| Business and management evidence | `backend/app/models/fundamental_snapshots.py` / new additive model module; `backend/app/models/__init__.py` | Add evidence records for segment facts, moat evidence, management claims/guidance, outcomes and capital allocation. Only source-backed assertions receive a score. |
| Governance / forensic review | `GovernanceEvent`, NSE disclosure integration, `backend/app/services/research_scoring.py` | Expand event kinds and status/severity/source references; implement deterministic red-flag checks as indicators, not fraud conclusions; add a non-bypassable research-review gate for critical findings. |
| Valuation | `backend/app/services/valuation.py`, `valuation_inputs.py`, `valuation_scoring.py` | Keep relative valuation intact. Add separately named, tested valuation methods, industry guards and sensitivity. No model emits trading levels. |
| Long-term scorecard | `backend/app/services/research_scoring.py` (new versioned long-term path) | Implement requested eight categories, evidence coverage/confidence, reproducible weights, red-flag restrictions and score explanations. Do not alter current horizon weights or calls. |
| Report orchestration / storage | `backend/app/services/research_pipeline.py`, `research_report.py`, `models/__init__.py`, `job_queue.py` | Add versioned scorecard/report sections and async calculation. Reuse existing run lifecycle and source evidence packs. |
| API | `backend/app/api/research.py`, `backend/app/api/market_data.py` only if existing data endpoints cannot serve it | Add owner-authenticated read APIs for report, financial series, scorecard, valuation scenarios and filters. Existing API responses remain backward compatible. |
| Frontend | `frontend/src/pages/ResearchReport.tsx`, `StockFullDetails.tsx`, `DailyReport.tsx`, `Research.tsx`, existing chart and table components | Extend current company research view with sourced business/governance/management evidence, history charts, valuation range/sensitivities, thesis checks, score explanations and unknown states. |
| Background work | `backend/app/main.py`, existing research job handlers/queue | Add scheduled/versioned work only after evidence jobs are bounded and idempotent; no duplicate polling loops. |
| Tests and validation | Existing `backend/tests/` service/API tests and frontend tests | Add unit tests around pure calculations, API/auth/source provenance tests, then a source-cited real-company reconciliation report. |

## Work already completed after the baseline audit

- Added `financial_forensics.analyze_cash_flow_quality` as an isolated deterministic section in the existing brief. It reuses normalized annual statement rows, requires a known common basis/currency and adjacent periods, exposes source field paths, and never labels a company fraudulent. This is intentionally not scored or connected to the trading verdicts.
- Added backend unit coverage and frontend coverage for both indicator and insufficient-data states. No schema change was necessary because the report already stores additive JSON sections.
- No new provider was enabled. Audit found and preserves the existing NSE XBRL scraper (`services/nse_data.py`), which stores filed financial results and ownership/pledge snapshots under bounded, paced collection. The Research UI now exposes the existing owner-supplied saved-page gap-fill API and can rerun the report after import. For data beyond NSE collector coverage, the next implementation step should extend the existing robots-aware IR source flow only for sources that allow it; the separate NSE governance-event adapter remains disabled.

## Database changes

Additive migrations only; next sequential ID is determined from the current migration directory at implementation time (current observed head: `0100_stock_calls`). Candidate records:

1. `financial_facts`: normalized metric facts and publication/filing/source/unit/basis/currency/restatement identifiers; append-only versions or uniqueness keyed by filing/document/metric/period, not an overwrite of previously reported facts.
2. `research_evidence`: sourced business/moat/industry facts and management claims; includes evidence type, text/value, source URL/document, dates, confidence/reviewer status and unresolved question.
3. `management_outcomes`: normalized commitment, target period/value, actual value/period and evidence links, to compare guidance with subsequent outcomes.
4. `research_findings`: versioned forensic/accounting/governance findings with rule ID, severity, confirmed/indicator/unresolved state, input fact IDs and source IDs.
5. `research_scenarios` and `institutional_research_snapshots`: inputs, method/version, deterministic outputs, coverage/confidence, decision class and as-of. Use JSON only for explainability payloads; keep queryable numeric series in typed columns/facts.
6. `research_peer_groups` / versioned membership only if the current instrument classifications cannot produce reviewed, reproducible peer sets.

All ownership remains consistent with current owner-scoped research routes. Data-source facts may be shared across owners only if the source license permits; user-authored notes/evidence remain owner-scoped. Model modules must be imported in `app/models/__init__.py`. One migration head, no destructive downgrade of populated columns, and `alembic check` required after migrations.

## API changes

- Keep existing `/research/instruments/{id}/brief`, `/daily-report`, `/screener`, and market-data fundamental endpoints compatible.
- Add optional `institutional` section to the stored brief response, including as-of, model version, data coverage, confidence, evidence references and blocked reasons.
- Add read-only endpoints for normalized financial history, institutional scorecard/report, valuation scenarios/sensitivity, and screener filters/comparison only where the existing route cannot return the needed shape efficiently.
- Mutations (evidence review or user notes) use current verified-session, CSRF and owner-scoping patterns. No endpoint accepts LLM-provided numeric outputs.
- Expensive requests enqueue/reuse one job and return status; report reads serve the last stored result with a clear as-of/stale state.

## Dependencies and data gates

- Add no third-party package until a specific licensed source or parser requires it and the package is justified. Current numeric calculations can use existing Python/Decimal/pandas stack.
- The existing NSE results/shareholding collector remains in use. Any new issuer-page crawler must go through the existing robots-aware and rate-limited source registry and must respect the publisher's access terms; unsupported formats or blocked URLs use the existing saved-page import and remain visibly incomplete. Do not claim broader coverage than the collector/parser actually stores.
- Owner-provided statement uploads must preserve the original document, units, basis and period and be visibly marked as user-provided until reconciled.
- Build the scorecard/valuation on the current stored source facts first. Do not fabricate 5–10-year history or company-level expected returns to satisfy presentation requirements.

## Implementation sequence and acceptance gates

1. **Audit complete** — current state and gaps are recorded in `institutional_research_audit.md`; no application code changed before it.
2. **Data contract** — define canonical fact metrics, units, basis, lineage and source states; reconcile existing Dhan/Yahoo/manual records in fixtures; migration and `alembic check` pass.
3. **Financial analysis** — implement annual/quarterly/TTM, CAGR, ratios and financial red flags as pure functions. Tests cover negative earnings, zero/missing denominator, financial companies, corporate actions, restated periods, mixed units and incomplete histories.
4. **Business/management/governance evidence** — persist and render source-linked facts. Governance critical gates tested independently of total score. No unsupported “management quality” or “moat” score.
5. **Valuation** — validate relative metrics first; add model-specific intrinsic valuation with sensitivities and fail-closed industry/data guards; test negative FCF, financial firms, and sensitivity monotonicity.
6. **Scorecard/report** — versioned eight-category score and separate confidence/coverage; report classifications, thesis invalidation, monitor list and risks. Test reproducibility, no double counting and missingness.
7. **Screener/frontend** — query stored results, add filters/comparison, extend existing detail/report pages and financial charts. Test owner data, unknown states and API compatibility.
8. **Real-company reconciliation** — select cross-sector listed companies only when source statements are available; compare normalized facts to source filings with periods/basis noted. Report reconciliation deltas and coverage; do not hardcode expected investment scores.
9. **Regression / definition of done** — run relevant named tests and regression suite requested, frontend build, Ruff/lint, migration check, verify no changes to order execution, broker integrations, strategies, provider priority or production.

## Scope limits and non-goals

- No changes to order execution, strategies, live switches, broker endpoints, market-data fallback policy or production deployment.
- No promise of full-universe 10-year coverage until a licensed source and coverage audit support it.
- No automatic fraud determination, buy/sell execution implication or numeric output from AI.
- No high-confidence forecasts or classifications when supporting data is missing or unverified.
- No global dependency on AI; all numeric calculations must work with `AI_ENABLED=false`.

## Validation-driven corrections and sequencing update — 2026-12-17

Actual seven-company NSE XBRL reconciliation is now documented in `real_company_reconciliation.md`. It demonstrated that the existing 2% provider comparison tolerance is not safe: it can retain a different PAT definition and still claim NSE provenance. The immediate implementation is limited to four validated defects: exact conflict handling, aliases for observed bank filing taxonomy tags, validated per-field official NSE source URLs, and frontend links to those filings. These use the existing paced NSE collector and JSON provenance fields; no new crawler, schema, provider priority, score or verdict logic is introduced.

Before building broader analysis layers, normalize these distinctions in the existing fundamentals pipeline:

1. Define canonical profit semantics (total consolidated PAT versus profit attributable to owners) and carry that definition in per-field provenance. Do not combine them in growth, ratio or valuation calculations.
2. Persist filing-specific context identifiers/period start and end so an annual fact cannot be confused with a 3-month Q4 fact sharing the same end date. Keep quarterly, YTD and annual facts distinct.
3. Expand bank/NBFC statement mapping and test against actual source filings. Treat operating cash flow, debt, margins and free cash flow according to the financial business model.
4. Add an auditable source/evidence table and issuer-specific governance/management evidence ingestion. Current governance adapter is not connected to verdict composition; no status should be interpreted as a clean governance screen.
5. Extend existing historical trend/valuation components only after source/basis semantics are stable. DCF, reverse DCF, scenarios, peer comparisons, management/moat analysis, institutional scorecard, report generation and screener integration remain separate milestones. Institutional scores must remain isolated from existing trading verdicts pending a fully tested integration approval.

No historical database data was backfilled by this task. No migration is needed for the current corrections because source URLs and conflict evidence fit existing JSON fields. A later migration may be needed for canonical metric definitions, XBRL context, normalized evidence and peer mappings; it must be additive and must preserve existing history.
