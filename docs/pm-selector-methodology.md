# PM Selector — an independent stock-selection methodology (PROPOSED, UNVALIDATED, 10 Dec 2026)

Research only. Decision support, not investment advice. This is a **fourth, deliberately independent** research arm, built to run alongside the existing Research score (`research_scoring.py`, 5-component weighted blend: fundamental/technical/financial_trends/news_sentiment/valuation) for comparison — not a replacement, not a tweak of its weights. Every number below is a stated hypothesis, not a validated value, following this repo's own convention (see `docs/valuation-scoring-methodology.md`).

## Why structurally different, not just a sixth component
The existing engine blends five weighted components into one additive 0-100 score per horizon. Real institutional stock-selection practice (quality/value/momentum multi-factor screening, per Invesco/quant-investing literature) runs a **sequential pipeline**, not one blended number: hard negative screens first (excluded regardless of score elsewhere), then relative/cross-sectional ranking (percentile within universe and sector, not an absolute anchored threshold), then a practical position-worthiness check (liquidity, concentration) that a PM applies before a pick is even actionable. This design copies that structure deliberately, so the two systems can disagree for structural reasons, not just different weights on the same ingredients.

## Stage 1 — Survival screen (binary veto, not scored)
A stock failing ANY check below is excluded outright, however attractive it looks on everything else — mirrors how PMs avoid blowups before chasing upside. Checks:
- **Altman Z-Score** (India-adapted coefficients) below the distress band.
- **Beneish M-Score** above the earnings-manipulation threshold. (Z-Score and M-Score measure different things — distress vs. manipulation — and must both run; a company can pass one and fail the other.)
- **Promoter pledge** rising quarter-over-quarter, or above an absolute threshold (India-specific governance red flag; well-known practitioner signal, not from a single paper).
- **Serial dilution**: shares outstanding growing materially faster than earnings over 3 years (value-destroying capital raises).
- **Accounting-quality gap**: positive accounting profit with negative free cash flow in 3 of the last 3 years (working-capital/earnings-quality red flag, related to the Beneish accruals logic).
- **Auditor red flag**: qualification, going-concern note, or auditor resignation in the trailing 12 months, if sourced.
A stock that passes is "not a known landmine," not "good." A check that cannot be computed (missing data) is marked **unscreened**, explicitly distinct from **passed** — never silently treated as a pass, matching this codebase's existing missing-data discipline.

## Stage 2 — Relative ranking across three factor sleeves (percentile within universe AND within sector; sector-blind absolute scores are not used)
1. **Quality & capital stewardship** — ROIC vs. a cost-of-capital estimate (the spread, not ROE alone), trend of incremental ROIC on the last 3 years' reinvested capital (is growth value-creating or value-destroying), gross-margin stability (pricing-power/moat proxy), net-debt trend.
2. **Valuation via implied expectations, not peer multiples** — a simple reverse-DCF: back out the growth rate the current price already implies, compare it against the company's own trailing growth and ROIC. Deliberately different from the existing peer-percentile valuation score (which asks "cheap vs. peers"); this asks "is the market's embedded assumption about this company plausible."
3. **Earnings-surprise momentum (SUE proxy)** — last reported quarter's result vs. the trailing-4-quarter trend (seasonal-random-walk-style expectation, the same construction as the academic SUE measure, proxied without analyst consensus data since none is stored). Motivated directly by PEAD/SUE being one of the most consistently evidenced factors in the literature, and not something the existing `financial_trends` component measures the same way.

Each sleeve is a percentile rank (0-100), reported separately — **no blended composite score** at this stage. A stock can rank well on one sleeve and poorly on another; that disagreement is shown, not averaged away.

## Stage 3 — Position-worthiness (a filter/cap, not a factor)
Average daily traded value vs. a hypothetical allocation size, free float, and sector concentration against whatever else is already selected that day. A PM cannot act on a pick they can't build or exit without moving the price, and shouldn't accidentally load one sector. This stage narrows the list; it does not score it.

## Output
A ranked, tiered list of survivors (e.g., top decile = "core candidates," next = "watch"), each with the full auditable trail: which veto checks ran/passed/were unscreened, the three sleeve percentiles, and the position-worthiness result. Never a single number presented as "the" score.

## Validation plan — forward only, no hindsight
This is a brand-new, never-before-run methodology. It has **no history to backtest** — claiming one would be exactly the hindsight-bias mistake already documented at length in `reports/2026-12-10-order-block-backtest.md` for a different system. Validation here is **prospective**: a dated pick log is appended once per trading day going forward (symbol, date, tier, sleeve percentiles, veto results, price at pick-time — written once, never edited after the fact). Compare, after it has run:
- **1 week:** directional sanity check only — explicitly not a verdict, per the pattern already established this session (a handful of days cannot distinguish skill from noise, demonstrated repeatedly in the order-block work).
- **90 days:** the actual decision point, same discipline as everything else this session — net of realistic costs, against a random/do-nothing baseline, and against the existing 5-component Research score's picks over the identical window and universe, not in isolation.

## Known limitations up front
- Promoter pledge, auditor flags, and SUE proxy all depend on data actually present in `InstrumentFundamental`/snapshots; where it isn't, the relevant check is marked unscreened and excluded from that stock's coverage, not defaulted to a pass or neutral score.
- Altman Z-Score and Beneish M-Score were developed on US accounting data; coefficients used here are the commonly-cited India-adapted versions, not re-derived from local data — treat thresholds as provisional, not calibrated to this universe.
- This is one hypothesis about what matters, built from documented institutional practice and factor-investing evidence, not a claim of superiority over the existing engine. The 90-day comparison is what decides that, not this document.
