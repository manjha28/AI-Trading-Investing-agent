"""Writes reports/literature_shortlist.md from the runners' JSON. Research only. Run from backend/:  python -m app.equity_lab.shortlist_report"""
from __future__ import annotations

import json
from datetime import date

import numpy as np

from app.delta_lab import lit_core as K
from app.equity_lab import index_options_common as c
from app.equity_lab import shortlist_common as S

PRIOR_TRIALS = 33759                      # running total in reports/2026-11-27-spot-driven-option-strategy.md
SECTIONS = (("A. Crypto", ("A1", "A2", "A3", "A4")), ("B. India", ("B1", "B2", "B3", "B4", "B5")), ("C. Option buying", ("C1", "C2", "C3")))
SKIPPED = {
    "A4": "**Not run.** There is no CPI/FOMC event calendar in the repo or its data. Skipped as the brief allows.",
    "B4": "**Not run (data missing).** No NIFTY monthly option history is on disk, and none could be downloaded during this work (the data login had expired). "
          "Also: the downloader takes strikes by offset from the money (ATM±10 is the widest used here); a 16-delta strike 45 days out is far outside that, so the strangles "
          "may not be obtainable from this source at all. That was not probed.",
}
EXTRA = {"C2": "NIFTY half: **not run (data missing)**, no NIFTY monthly options on disk. The final check here is 2023-26, as the brief asks."}


CLAIMS = """## One line on each published claim

| claim | answer |
|---|---|
| A1 daily trend ensemble ("Catching Crypto Trends") | **Not reproduced out of sample.** It made money with far smaller drawdowns than holding over the full history, then lost on BTC and the top-20 in 2025-26. The paper's own figures were not checked. |
| A1 4h Keltner breakout | **Not reproduced.** Positive over 2020-26; in 2025-26 negative on BTC and about flat on ETH (-0.2% to +2.3% a year); intervals include zero. |
| A2 Delta blog, daily straddle PF 1.61 / 66.5% win (2022-23) | **Not testable** for those years: Delta India history starts in 2024. On 2024-26 at a 1.5% half-spread: win about 62%, PF 1.14 (BTC) and 1.06 (ETH; the published test was BTC only), 2025-26 interval includes zero. |
| A2 Deribit weekend strangle +125% (2020-24) | **Not testable** here (period mostly predates Delta; Deribit was not pulled, as Delta does return expired data). On Delta 2024-26 the BTC weekend strangle is positive but unproven; ETH is not. |
| A3 funding factor, out-of-sample Sharpe 0.39 | **Same sign, not proven.** Final-check Sharpe about 0.6 annualised, interval includes zero. |
| A4 long vol around CPI/FOMC (31.6% win, 3.3x) | **Not testable** (no event calendar). |
| B1 stocks-in-play ORB | **Not reproduced**, on partial data. Ranking by first-bar volume did not rescue it. |
| B2 noise-area breakout | **Not reproduced.** The average gross move does not cover cost. |
| B3 last-half-hour momentum | **Not reproduced.** The negative-gamma version is no better. |
| B4 45-DTE NIFTY selling | **Not testable** (data missing). |
| B5 overnight selling (Quantsapp PF 0.99), forecast/priced filter | **No profit found**, on the published window and over the full history. Entry time, trade count and costs differ from the published test. |
| C1 buy when forecast/priced > 1.1 | **Not reproduced.** |
| C2 Friday 10-day-high call (PF 1.58 NIFTY, 3.31 BANKNIFTY) | NIFTY **not testable**. BANKNIFTY **not reproduced** at the published level; too few trades, many exits estimated. |
| C3 expiry-day buying, earlier lead PF 1.14 | **Not reproduced.** The forecast filter did not help. |

**Option buying (section C).** SEBI's FY26 study is reported to show about 90% of option-only buyers losing money. The brief's exact figures (89.9%, median RoCE -114%) were not confirmed against the primary document. Nothing here comes close to the higher bar it implies.

**Nothing passes, so no paper test is proposed.**

## Source check of the published figures (30 Nov 2026)

| claim | what was checked |
|---|---|
| A2 Delta blog | PF 1.61, win 66.53%, 723 trades, Jan 2022 to Dec 2023: read on the [article](https://www.delta.exchange/blog/the-algo-trading-strategy-which-made-2860-returns-in-the-past-2-years). |
| A2 Deribit | +124.85%, 2020-01-01 to 2024-08-31, 212 trades, fees and 5% premium slippage: read on the [article](https://insights.deribit.com/education/option-backtest-selling-weekend-vol/). |
| B5 Quantsapp | Before costs PF 1.1, 246 trades, 2025-10-01 to 2026-09-30: read on the [page](https://www.quantsapp.com/backtesting/strategies/overnight-short-options-close-to-open). PF 0.99 after brokerage and slippage (statutory charges excluded) comes from a summary of the same page. |
| SEBI | About 90% of option-only buyers lost money: from search summaries only. 89.9% and -114% not confirmed. |
| A1 paper | [PDF](https://concretumgroup.com/wp-content/uploads/2026/02/Catching-Crypto-Trends.pdf) found but its text was not read; no figure of it is relied on. |
| A3 Sharpe 0.39, A4 31.6% / 3.3x, C2 PF 1.58 / 3.31 | **Source not found.** These figures are as given in the brief and are unverified. |
| B1, B2, B3 | The papers were not opened; the verdicts refer to the rules as described in the brief. |"""

LIMITS = """## Data check and what to distrust

- **Delta expired options:** yes, candles are returned for expired BTC/ETH symbols (C-BTC-90000-310125 form) at 1m, 1h and 1d, from about January 2024; daily, weekly and monthly expiries; contract size 0.001 BTC / 0.01 ETH. A 1-minute request returned at most about 4,000 candles.
- **Dhan expired options on disk:** NIFTY weekly ATM±10 and BANKNIFTY monthly ATM±2 from April 2021; SENSEX weekly from May 2023. **No NIFTY monthly.** The Dhan token expired during this work.
- **B1 is a partial test:** only 61 of today's 236 F&O stocks have 5-minute history on disk, for one year. "Top 20 of 61" is much weaker selection than the paper's. 5-minute bars cannot order a stop and a trigger inside one bar, so both readings are shown.
- **Index, not futures:** B2 and B3 use the index with futures costs; basis is ignored. B2's VWAP is weighted by constituent traded value.
- **Option prices** are 1-minute trade candles (India) or Delta MARK prices (crypto), not bid/ask. B5 and C2 estimate a missing leg with Black-Scholes at entry volatility; counts are in the notes.
- **My own definitions**, where the brief gave none: the volatility forecast (walk-forward least squares on past absolute moves), "priced move" (straddle premium scaled by the square root of time), the negative-gamma proxy, and the Keltner exit.
- **A2 option fee** is Delta's 0.01% of notional from its product data (premium cap as recalled), not the 0.05% perpetual taker rate. Settlement is approximated from the perpetual's last 30 minutes. The weekly strikes come from an implied volatility fitted at entry.
- **Crypto universe:** every USDT perpetual Binance publishes, delisted ones included; stock, commodity and index contracts removed using Binance's current contract types (a delisted non-crypto contract would slip through). BTC before August 2017 is Yahoo; spot periods carry no funding. Costs are Delta-style but prices are Binance.
- **Many tries:** the deflated Sharpe uses the whole running total, so it is demanding.

Scripts: `backend/app/equity_lab/shortlist_{common,india,report}.py`, `backend/app/delta_lab/shortlist_{crypto,options}.py`. Every variant's trades are in `reports/delta_runs/shortlist_*.json`."""


def load() -> list[S.Result]:
    return [S.Result(**r) for name in ("crypto", "options", "india") for r in json.loads((S.OUT / f"shortlist_{name}.json").read_text())]


def units(r: S.Result) -> np.ndarray:
    """Final-check net per unit of time: weekly for portfolios and crypto, daily sums for India."""
    val_end = S.SPLITS[r.market][1]
    rows = r.periods if r.periods is not None else r.trades
    got: dict = {}
    for d, x in rows:
        day = date.fromisoformat(d)
        if day > val_end:
            key = day.isocalendar()[:2] if r.market.startswith("crypto") else day
            got[key] = got.get(key, 0.0) + x
    return np.array(list(got.values()), float)


def fmt(x) -> str:
    return "—" if x is None else str(x)


def main() -> None:
    results = load()
    stats = {id(r): S.split_rows(r) for r in results}
    picked = set()
    groups: dict = {}
    for r in results:
        groups.setdefault(r.group, []).append(r)
    for rows in groups.values():
        have = [r for r in rows if "mean" in stats[id(r)]["validation"]]
        if have:
            picked.add(id(max(have, key=lambda r: stats[id(r)]["validation"]["mean"])))
    total = PRIOR_TRIALS + len(results)
    sharpe = {}
    for r in results:
        x = units(r)
        if len(x) >= 30 and x.std() > 0:
            sharpe[id(r)] = x.mean() / x.std(ddof=1)
    var = {kind: float(np.var([sharpe[id(r)] for r in results if id(r) in sharpe and r.market.startswith("crypto") == kind])) for kind in (True, False)}

    def row(r: S.Result) -> dict:
        s = stats[id(r)]
        f, v, a = s["final"], s["validation"], s["all"]
        dsr = K.dsr_prob(units(r), total, var[r.market.startswith("crypto")]) if id(r) in sharpe else None
        ci = f"{f['low']} to {f['high']}" if "low" in f else None
        return {"rule": r.variant + (" **(val pick)**" if id(r) in picked and len(groups[r.group]) > 1 else ""), "unit": r.unit, "all: trades": a.get("trades"), "all: mean": fmt(a.get("mean")),
                "val mean": fmt(v.get("mean")), "final: trades": f.get("trades"), "win %": fmt(f.get("win %")), "PF": fmt(f.get("PF")), "net (90% CI)": f"{fmt(f.get('mean'))} ({fmt(ci)})",
                "worst": fmt(f.get("worst")), "max DD": fmt(f.get("max DD")), "DSR": "—" if dsr is None else f"{dsr:.3f}", "verdict": S.verdict(f)}

    columns = ["rule", "unit", "all: trades", "all: mean", "val mean", "final: trades", "win %", "PF", "net (90% CI)", "worst", "max DD", "DSR", "verdict"]
    passes = [r for r in results if S.verdict(stats[id(r)]["final"]) == "PASS"]
    lines = ["# Literature shortlist: tests on our data", "", "Research only. Decision support, not investment advice. **Every result below is hypothetical**; no order was placed, nothing was deployed, "
             "no live setting changed, and no AI/LLM was used in any rule.", "",
             "Supporting datasets (market data and per-variant result files) are retained privately and are not included in this public repository, so these results cannot be reproduced from the repository alone. Some scripts named here (under `backend/app/delta_lab/`) are not yet in the repository.", "", "## Summary", ""]
    lines += [f"**{len(passes)} of {len(results)} variants pass** (final-check 90% interval above zero with at least 100 trades)." + (" " + "; ".join(r.variant for r in passes) + "." if passes else ""), ""]
    lines += [CLAIMS, ""]
    lines += ["## How to read the tables", "",
              "- Splits: India train to 2023, validation 2024, final 2025-26. Crypto the same by date. Delta options: train to Jul 2024, validation to Dec 2024, final 2025-26. C2: final 2023-26. B1: all data falls in the final period.",
              "- `net (90% CI)` is the final check: mean per trade, or per WEEK for the portfolio rows (A1, A3), resampling whole days (India) or whole weeks (crypto). `worst` is the worst single trade; `max DD` is the largest fall in the running sum of `net`.",
              "- PASS: interval above zero with >= 100 trades. COST-TO-COST: mean >= 0 and interval not entirely below zero (includes anything positive with < 100 trades). FAIL: otherwise.",
              f"- Variants tried this round: {len(results)}. Running total {total:,}. DSR = deflated Sharpe, the probability the true Sharpe beats the best expected from luck over that many trials.",
              "", "## Costs used (`app/equity_lab/shortlist_common.py`)", "", "```", json.dumps(S.COSTS, indent=1), "```",
              "India option and futures statutory rates and lot sizes come from `index_options_common.py` and are as recalled, not re-verified. The brief's crypto maker rate (0.02%) was not used: every entry here is a taker.", ""]
    for title, items in SECTIONS:
        lines += [f"## {title}", ""]
        for item in items:
            mine = [r for r in results if r.item == item]
            lines += [f"### {item}", ""]
            if item in SKIPPED:
                lines += [SKIPPED[item], ""]
                continue
            lines += [c.table([row(r) for r in mine], columns), ""]
            notes = list(dict.fromkeys(f"- {r.variant.split(',')[0] if item != 'A2' else r.variant}: {r.note}" for r in mine if r.note))
            if item in ("C1",):
                notes = list(dict.fromkeys(f"- {r.variant}: {r.note}" for r in mine if r.note))
            lines += notes + ([""] if notes else [])
            if item == "A2":
                years = [{"rule": r.variant} | {y: round(float(np.mean([x for d, x in r.trades if d[:4] == y])), 2) for y in ("2024", "2025", "2026")} for r in mine]
                lines += ["Mean net per trade by year (USD per 1 coin):", "", c.table(years, ["rule", "2024", "2025", "2026"]), ""]
            if item in EXTRA:
                lines += [EXTRA[item], ""]
    lines += [LIMITS, ""]
    PRIVATE_OUT = c.ROOT / "diagnostics" / "private_reports"      # the full report holds broker-derived figures: the public copy is redacted by hand
    PRIVATE_OUT.mkdir(parents=True, exist_ok=True)
    (PRIVATE_OUT / "literature_shortlist.md").write_text("\n".join(lines))
    for r in results:
        s = stats[id(r)]
        print(r.item, "*" if id(r) in picked else " ", r.variant[:80], "|", S.verdict(s["final"]), s["final"].get("mean"), s["final"].get("trades"), "| all", s["all"].get("mean"), s["all"].get("PF"),
              s["all"].get("win %"), "| val", s["validation"].get("mean"), flush=True)
        if r.item == "A1":
            print("     ", r.note)


if __name__ == "__main__":
    main()
