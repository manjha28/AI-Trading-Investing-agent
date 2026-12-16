# Real-company NSE filing reconciliation

**Run:** 2026-12-17, feature branch working tree. **Scope:** seven real consolidated FY2024-25 NSE results XBRL documents fetched through Nexus's existing `PoliteNse` collector at its 2.2-second request interval, parsed with `parse_results_xbrl`, and checked against issuer/exchange audited statements. Values are INR crore unless stated. No expected values were hardcoded in the parser. `Difference = Nexus extracted value − official value`; no tolerance was applied.

The parser was also run on each actual FY25 XBRL's Q4 and full-year contexts. This confirms context selection and annual-versus-quarter tagging for these filing documents. It does **not** prove that four separately filed quarters sum to the annual report; that reconciliation remains incomplete.

| Company / industry | FY | Metric and basis | Value extracted by Nexus | Value in official filing | Difference | Explanation |
|---|---:|---|---:|---:|---:|---|
| Aarti Industries — specialty chemicals | 2025 | Revenue from operations, consolidated | 7,271.32 | 7,271 (issuer's audited results published in whole crore) | +0.32 | Source precision differs; the issuer's presentation is rounded to whole crore. A previous production-stored value was 7,129.42, a real stale-value discrepancy; the exact-conflict correction will replace it on reprocessing. |
| Aarti Industries — specialty chemicals | 2025 | PAT, consolidated | 330.87 | 331 (whole-crore presentation) | -0.13 | Whole-crore report display versus precise XBRL value. Previous stored value 330.87 agrees with XBRL. |
| TCS — IT services | 2025 | Revenue from operations, consolidated | 255,324 | 255,324 | 0 | Exact match to audited annual report. |
| TCS — IT services | 2025 | Profit for year, consolidated total | 48,797 | 48,797 | 0 | Exact match to total PAT. Profit attributable to shareholders is 48,553. A previous stored 48,553 value was kept under a generic `net_income` field and falsely labelled NSE-confirmed by the old 2% rule. |
| Bajaj Finance — NBFC | 2025 | Revenue from operations, consolidated | 69,683.51 | 69,683.51 | 0 | Exact match; total income is a separate 69,724.78 including 41.27 other income. |
| Bajaj Finance — NBFC | 2025 | Profit after tax, consolidated total | 16,779.48 | 16,779.48 | 0 | Exact match. Owner-attributable profit is 16,637.82; a previous stored 16,637.82 was silently retained and marked NSE-confirmed under the old 2% rule. |
| Hindustan Unilever — consumer | 2025 | Revenue from operations, consolidated | 63,121 | 63,121 | 0 | Exact match to NSE integrated filing. |
| Hindustan Unilever — consumer | 2025 | Total profit for period, consolidated | 10,671 | 10,671 | 0 | Exact match. Profit attributable to owners is 10,649; a previous stored 10,649 was retained and marked NSE-confirmed under the old tolerance. |
| Larsen & Toubro — infrastructure / engineering | 2025 | Revenue from operations, consolidated | 255,734.45 | 255,734.45 | 0 | Exact match to audited consolidated statement. A previous production-stored value was 254,208.65; reprocessing will replace it and retain the old value in conflict evidence. |
| Larsen & Toubro — infrastructure / engineering | 2025 | Profit attributable to owners, consolidated | 15,037.11 | 15,037.11 | 0 | Exact match. XBRL tag semantics differ from issuers whose generic period-profit tag yields total PAT. |
| Cochin Shipyard — shipbuilding / manufacturing | 2025 | Turnover, consolidated | 4,819.9588 | 4,819.95 | +0.0088 | The annual report's summary gives 2 decimals; conventional rounding of the XBRL value would show 4,819.96, so this small difference is **not explained by display precision alone**. Keep the discrepancy visible pending reconciliation to the precise audited statement table. |
| Cochin Shipyard — shipbuilding / manufacturing | 2025 | PAT, consolidated | 827.3305 | 827.33 | +0.0005 | Difference is consistent with display precision at two decimals. |
| HDFC Bank — banking | 2025 | Interest earned (bank-specific revenue proxy), consolidated | 336,367.43 | 336,367.43 | 0 | Exact match to the audited statement. `InterestEarned` was missing from the previous generic parser; bank taxonomy alias added. Total income is 470,915.93 and should not be confused with interest earned. |
| HDFC Bank — banking | 2025 | Net profit for period, consolidated | 70,792.25 | 70,792.25 | 0 | Exact match to the audited consolidated financial results. This is not comparable with the previous stored 67,350.83, which had no field-level source and appears near the standalone bank result (67,347.36). |

## Primary filing references

- [Aarti Industries audited FY25 results](https://www.aarti-industries.com/Upload/PDF/Audited%20Financial%20Results%20for%20the%20quarter%20and%20year%20ended%20on%20March%2031%2C.pdf) and [NSE iXBRL filing](https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_89892_08052025234220_iXBRL_WEB.html).
- [TCS FY25 annual report — consolidated statements](https://nsearchives.nseindia.com/corporate/TCS_CORPCS_27052025232337_ARSEint27052025_signed.pdf).
- [Bajaj Finance audited FY25 results — consolidated](https://nsearchives.nseindia.com/corporate/BAJFINANCE_29042025174946_BoardMeetingOutcomeApril2025.pdf).
- [Hindustan Unilever NSE integrated filing — FY25 consolidated](https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_86636_24042025200605_iXBRL_WEB.html).
- [L&T FY25 annual report — consolidated statements](https://investors.larsentoubro.com/upload/AnnualRep/FY2025AnnualRepL%26T-ANNUAL%20REPORT%202024-25%20-%20LOW%202.pdf).
- [Cochin Shipyard FY25 annual report](https://nsearchives.nseindia.com/annual_reports/AR_28151_COCHINSHIP_2024_2025_A_14033307_02092025162535.pdf).
- [HDFC Bank FY25 annual report](https://nsearchives.nseindia.com/annual_reports/AR_26889_HDFCBANK_2024_2025_A_14072025075626.pdf) and [consolidated FY25 results](https://www.hdfc.bank.in/tamil/content/dam/hdfcbankpws/in/en/pdf/financial-results/2024-2025/quarter-4/financial-results-for-the-quarter-and-year-ended-March-31-2025.pdf).

## Validation findings and limits

1. **Profit semantics are not canonical.** Depending on taxonomy, the parsed `net_income` may mean total PAT or profit attributable to owners. The XBRL parser now captures observed bank tags, but the application still needs an explicit profit-definition field before comparing growth, cash conversion or valuation across companies.
2. **The previous exact-source claim was unreliable.** A stored `filed_on` date identifies filing availability, not provenance for every value. Some rows had no field-level source; several near-match provider values were falsely recorded as NSE-confirmed. The collector now records each numeric conflict and chooses the exact NSE value.
3. **Balance and cash-flow extraction is not fully reconciled across the sample.** Actual CFO values were parsed from the XBRL; source-level checks against consolidated cash-flow statements were not completed for every company. Banks and NBFCs remain excluded from the operating cash-conversion review; their lending cash flows are not comparable to industrial CFO.
4. **Quarterly-to-annual aggregation remains open.** The parser selected the Q4 and annual contexts in each filed XBRL. A separate cross-quarter sum check and restatement-lineage check are still needed.
5. **Production record integrity is unverified.** The stored values above were observed read-only during a separate main deployment operation; no pre-migration row-count baseline exists, and no branch-specific local database was reachable. No data repair/backfill was executed during this task.

## Validation conclusion

Seven actual filings show the XBRL parser is useful and accurate on most tested annual P&L values, with explicit stale-data and profit-definition problems now exposed instead of hidden. This is not a complete institutional research validation: normalized multi-year statements, full cash-flow/forensic reconciliation, governance and management evidence, appropriate bank/NBFC ratios, peer mapping, DCF and scorecard remain incomplete.
