"""Writes reports/limit_order_rerun.md from the pickles of the two limit-order runners. Run from backend/:  python -m app.equity_lab.limit_rerun_report"""
from __future__ import annotations

import gc
import pickle
from datetime import date, datetime, timedelta, timezone

import numpy as np

from app.delta_lab import lit_core as K
from app.equity_lab import index_options_common as c
from app.equity_lab import limit_exec as L
from app.services.transaction_costs import get_schedule

DATA = c.ROOT / "data" / "limit_rerun"
PRIOR_TRIALS = 33_824                       # running total in reports/literature_shortlist.md
SCALE = {"bps": 1e4, "% of premium": 100.0, "Rs per lot": 1.0}
RESOLUTION = {"5 EMA": "1m (BTC, ETH 30s from Sep 2025)", "trend + rejection": "1m (BTC, ETH 30s from Sep 2025)", "lower high": "1m (BTC, ETH 30s from Sep 2025)",
              "R3": "1m (BTC, ETH 30s from Sep 2025)", "funding": "1m", "VWAP": "1m", "pump ride": "DAILY", "dump short": "15m", "equity day": "5m",
              "index option": "1m", "spot-driven": "1m", "literature B1": "5m", "literature": "1m"}


def summarise(x: dict) -> tuple[dict, np.ndarray]:
    scale = SCALE[x["unit"]]
    final = [r for r in x["rows"] if r["t"] >= x["cut"]]
    filled = sorted((r for r in final if r["filled"]), key=lambda r: r["t"])
    missed = [r for r in final if not r["filled"]]
    out: dict = {"strategy": x["strategy"], "variant": x["variant"], "unit": x["unit"], "previous": x["previous"], "signalled": len(final), "filled": len(filled), "own": x["own_limit"]}
    if not filled:
        return out, np.empty(0)
    day = np.array([r["day"] for r in filled])
    for name in L.SCENARIOS:
        net = np.array([r[f"net_{name}"] for r in filled]) * scale
        out[name] = float(net.mean())
        if len(np.unique(day)) >= 10:
            out[f"{name}_ci"] = c.day_bootstrap(day, net)
    net = np.array([r["net_B"] for r in filled]) * scale
    equity = np.cumsum(net)
    other = [r["net_B"] for r in x["rows_b"] if r["t"] >= x["cut"] and r["filled"]]
    out |= {"fill %": 100 * len(filled) / len(final), "attempts": [100 * sum(r["attempt"] == k for r in filled) / len(final) for k in range(L.REQUOTES + 1)],
            "delay": float(np.mean([r["delay_min"] for r in filled])), "drift": float(np.mean([r["drift_bps"] for r in filled])),
            "missed %": 100 * len(missed) / len(final), "missed winners %": 100 * float(np.mean([r["missed_B"] > 0 for r in missed])) if missed else None,
            "missed mean": float(np.mean([r["missed_B"] for r in missed])) * scale if missed else None,
            "win": 100 * float((net > 0).mean()), "pf": float(net[net > 0].sum() / -net[net < 0].sum()) if (net < 0).any() else None, "worst": float(net.min()),
            "dd": float((equity - np.maximum.accumulate(np.maximum(equity, 0))).min()), "stop_b": float(np.mean(other)) * scale if other else None,
            "median_slip": float(np.median([r["net_A"] - r["net_B"] for r in filled])) * scale}
    daily = np.bincount(np.unique(day, return_inverse=True)[1], weights=net)

    def passes(name: str) -> bool:
        return f"{name}_ci" in out and out[f"{name}_ci"][0] > 0 and len(filled) >= 100

    if "B_ci" not in out:
        out["verdict"] = "NOT ENOUGH DATA"
    elif passes("B"):
        out["verdict"] = "PASS"
    elif passes("A"):
        out["verdict"] = "A only"
    elif out["B_ci"][1] < 0:
        out["verdict"] = "FAIL"
    else:
        out["verdict"] = "COST-TO-COST"
    return out, daily


def n(x, digits: int = 1) -> str:
    return "—" if x is None else f"{x:.{digits}f}"


def main() -> None:
    rows, series = [], []
    for path in sorted(DATA.glob("*.pkl")):
        if "_30s" in path.name:
            continue
        with open(path, "rb") as handle:                                   # written by our own runners
            results = pickle.load(handle)
        for x in results:
            summary, daily = summarise(x)
            summary["note"] = x.get("note", "")
            rows.append(summary)
            series.append(daily)
        del results
        gc.collect()
    total = PRIOR_TRIALS + len(rows)
    sharpes = [d.mean() / d.std(ddof=1) for d in series if len(d) >= 30 and d.std() > 0]
    var = float(np.var(sharpes))
    for r, d in zip(rows, series):
        r["dsr"] = K.dsr_prob(d, total, var) if len(d) >= 30 else None
    passes = [r for r in rows if r.get("verdict") == "PASS"]
    a_only = [r for r in rows if r.get("verdict") == "A only"]
    ranked = sorted((r for r in rows if r["filled"] >= 100 and "B_ci" in r and r["unit"] != "Rs per lot"),
                    key=lambda r: r["B"] / max((r["B_ci"][1] - r["B_ci"][0]) / 2, 1e-9), reverse=True)[:5]
    sensitivity = []
    for r in ranked:
        per_bp = 1.0 if r["unit"] == "bps" else 0.01
        row = {"strategy": r["strategy"], "variant": r["variant"], "unit": r["unit"], "B": n(r["B"], 2), "verdict": r["verdict"], "DSR": n(r["dsr"], 3)}
        for extra in (0.5, 1.0, 2.0):
            low, high = r["B_ci"]
            row[f"+{extra} bps"] = f"{r['B'] - extra * per_bp:.2f} ({low - extra * per_bp:.2f} to {high - extra * per_bp:.2f})"
        sensitivity.append(row)

    count = {v: sum(r.get("verdict") == v for r in rows) for v in ("PASS", "A only", "COST-TO-COST", "FAIL", "NOT ENOUGH DATA")}
    label = lambda r: f"{r['strategy']}: {r['variant']} ({r['B']:.2f} {r['unit']}, {r['filled']} fills, stop-market version {n(r.get('stop_b'), 2)})"
    flag = ("**Queue warning.** Every fill here assumes that a trade strictly through the limit fills us, with no queue position and no partial fills. "
            + ("These rows pass only under that assumption and must be read with the adverse-selection table: " + "; ".join(label(r) for r in passes) + "." if passes
               else "No row passes even with that generous assumption.")
            + (" Passing in scenario A only, so resting entirely on free at-limit fills: " + "; ".join(
                f"{r['strategy']}: {r['variant']} (A {r['A']:.1f}, B {r['B']:.1f} bps with a B interval of {r['B_ci'][0]:.1f} to {r['B_ci'][1]:.1f}, {r['filled']} fills; deflated Sharpe {n(r['dsr'], 3)})" for r in a_only) + "." if a_only else ""))
    lines = ["# Last week's strategies, re-run with limit-order costs", "", "Research only. Decision support, not investment advice. **All results are hypothetical.** No order was placed, nothing deployed, no live setting changed.", "",
             "Supporting datasets (market data and per-variant result files) are retained privately and are not included in this public repository, so these results cannot be reproduced from the repository alone. Some scripts named here (under `backend/app/delta_lab/`) are not yet in the repository.", "",
             flag, "", "## Summary", "",
             f"{len(rows)} rows on the final-check period: **{count['PASS']} PASS**, {count['A only']} A only, {count['COST-TO-COST']} cost-to-cost, {count['FAIL']} FAIL, {count['NOT ENOUGH DATA']} without enough data.", ""]
    if a_only:
        lines += ["A only (passes without slippage, not with it): " + "; ".join(f"{r['strategy']}: {r['variant']}" for r in a_only) + ".", ""]
    lines += ["## What was and was not re-run", "",
              "**Re-run:** 5 EMA exit variants and entry/pullback variants; trend + rejection; lower-high + volume; R3 frozen (BTC+ETH and the breadth set); funding extremes (family F3); "
              "VWAP band fade (Smith script, mean and 5-bar exits); pump ride; dump / short-after-failure; the 26 Nov equity day-trade set; the index option scalp (3 variants and its "
              "expiry-day slice); the spot-driven model (its chosen candidate); literature B1, B2, B3, B5, C1 (straddle), C2.", "",
             "**NOT re-run**, so no claim is made about them:",
             "- The 26 Nov trend-filter / 5 EMA / VWAP-band study (446 variants), including its pooled limit-entry versions that looked positive on newly listed coins.",
             "- The AlgoTest-script and two-order 5 EMA comparison; the 17 R3 variations; the Delta-data repeats; the intraday 15m/30m pump and absorption rules; the Smith 'ratchet' exit.",
             "- Straddle-selling family (`short_straddle.py`): not re-run under this model. Its own results are in `reports/2026-11-26-short-straddle.md`.",
             "- Literature A1 and A3 (daily/weekly rebalancing of a large coin universe, no intraday bars on disk), A2 (option selling), C1 debit spreads, C3's forecast filter, A4/B4 (never run).",
             "- The Nexus swing/positional page, as instructed.", "",
              "Also: the R3 breadth row covers its whole period (the original treated every one of those coins as out of sample). B1's `previous` is the version that ignored the stop in the entry bar. "
              "Where Delta does not list a coin, its tick size is estimated from its price.", "",
             "## Funding limitations", "",
              "- Dump short applies funding only every 8 hours although many contracts settle every 4 hours or hourly; VWAP band fade charges none. Not corrected.", "",
              "## Execution model (`app/equity_lab/limit_exec.py`)", "",
             "- Entry limit at the signal price (last trade stands in for bid/ask: there is no order-book history). One attempt per bar; re-priced one tick beyond the current price; 4 re-prices, then missed.",
             "- A fill needs a trade STRICTLY through the limit. Targets rest as limits. Time and rule exits are limits chased every bar until filled.",
             "- Stops: **primary (a)** a limit at the stop price from the bar after it is touched, then chased (a gap grows the loss). **(b)** stop-market at the stop (taker fee in crypto), shown beside it.",
             "- **Net is measured from the actual fill**, as a fraction of the signal price. `drift` is what the fill gave away (or gained) against the signal price. I read the brief's 'from the signal price' as 'so that waiting is charged'.",
             "- Stop and target levels are those the signal set. Strategies whose own entry is a resting limit (5 EMA pullback) keep it, with no re-pricing.",
             "- Where the original exit is a bar-close rule or a trailing stop that could not be rebuilt, its exit TIME is reused and a limit placed then (5 EMA trailing, lower-high rules).",
             "- Breakout (stop-entry) strategies cannot use a stop order here: the limit goes in at the level AFTER price has traded through it, so it fills mostly on pullbacks. This changes those strategies materially.",
             "- Option minutes with no print are estimated from the index (Black-Scholes at the last implied volatility), as before: fills against estimated bars are weaker evidence.", "",
             "Bar resolution used: " + "; ".join(f"{k}: {v}" for k, v in RESOLUTION.items()) + ". Pump ride on daily bars is a very coarse stand-in for a 30-second rule.", "",
             "## Costs", ""]
    equity = get_schedule("dhan_nse_intraday_2026_11")
    option_rates = c.rates("NIFTY", date(2026, 11, 26))
    lines += [f"- India equity intraday (`transaction_costs`, {equity.id}): {getattr(equity, 'params', '')}. Applied: brokerage min(Rs 20, 0.03%) an order, STT 0.025% sell, exchange 0.0030699%, SEBI 0.0001%, stamp 0.003% buy, GST 18%, order size Rs 50,000.",
              f"- India index options (current): {option_rates} (older dates use the rate of the day).",
              "- India index futures proxy: brokerage Rs 20 an order, STT on sells 0.0125% to Sep 2024, 0.02% to Mar 2026, 0.05% after; exchange 0.00225% a side; stamp 0.002% buy; GST 18%. As recalled, not re-verified.",
              "- Crypto: maker 0.02% a side (taker 0.05% only for the stop-market version) plus 18% GST, plus funding where a funding history exists.",
              "- **Scenario A:** charges only. **B:** plus Rs 0.50 a unit (India) or one tick (crypto) on each side. **B-bps:** plus Rs 0.50 / Reliance's price that day, on each side, for every instrument (crypto too).",
              "- Reliance price and the matching bps used: " + "; ".join(
                  f"{d}: Rs {L.reliance_price((d - date(1970, 1, 1)).days):,.0f} = {0.5 / L.reliance_price((d - date(1970, 1, 1)).days) * 1e4:.2f} bps"
                  for d in (date(2023, 1, 2), date(2024, 1, 1), date(2025, 1, 1), date(2026, 1, 1), date(2026, 11, 25))) + ".",
              "- **Read B with care:** a flat Rs 0.50 is huge on low-priced shares and cheap options. On cheap shares it dominates the result.", ""]
    lines += ["## Sensitivity: the 5 best rows, with extra adverse selection per filled trade", "",
              "Ranked by scenario B mean relative to its uncertainty, at least 100 fills. For option rows, '1 bps' is 0.01% of premium.", "",
              c.table(sensitivity, ["strategy", "variant", "unit", "B", "verdict", "DSR", "+0.5 bps", "+1.0 bps", "+2.0 bps"]) if sensitivity else "No row qualifies.", "",
              f"Variants in this re-run: {len(rows)}. Running total {total:,}; DSR (deflated Sharpe) uses it.", "", "## Results by strategy (final-check period only)", "",
              "`previous` = net per trade under the old cost model on the same period. A, B, B-bps = net per filled trade. `stop-mkt` = B with stop version (b). "
              "`fills by attempt` = % of signals filled on try 1/2/3/4/5."]
    result_columns = ["variant", "previous", "A", "B", "B 90% CI", "B-bps", "stop-mkt", "win %", "PF", "worst", "max DD", "verdict"]
    fill_columns = ["variant", "signalled", "filled", "fill %", "fills by attempt", "delay min", "drift bps", "missed %", "missed winners %", "missed net"]
    for strategy in dict.fromkeys(r["strategy"] for r in rows):
        mine = [r for r in rows if r["strategy"] == strategy]
        notes = {r["note"] for r in mine if r["note"]}
        lines += ["", f"### {strategy}  ({mine[0]['unit']})", ""]
        if notes:
            lines += ["Note: " + "; ".join(sorted(notes)) + ".", ""]
        a = [{"variant": r["variant"].replace("|", ", "), "previous": n(r["previous"], 2), "A": n(r.get("A"), 2), "B": n(r.get("B"), 2),
              "B 90% CI": f"{r['B_ci'][0]:.2f} to {r['B_ci'][1]:.2f}" if "B_ci" in r else "—", "B-bps": n(r.get("Bbps"), 2), "stop-mkt": n(r.get("stop_b"), 2), "win %": n(r.get("win")),
              "PF": n(r.get("pf"), 2), "worst": n(r.get("worst")), "max DD": n(r.get("dd"), 0), "verdict": r.get("verdict", "NOT ENOUGH DATA")} for r in mine]
        b = [{"variant": r["variant"].replace("|", ", "), "signalled": r["signalled"], "filled": r["filled"], "fill %": n(r.get("fill %")),
              "fills by attempt": "/".join(f"{v:.0f}" for v in r["attempts"]) if "attempts" in r else "—", "delay min": n(r.get("delay")), "drift bps": n(r.get("drift")),
              "missed %": n(r.get("missed %")), "missed winners %": n(r.get("missed winners %")), "missed net": n(r.get("missed mean"), 2)} for r in mine]
        lines += [c.table(a, result_columns), "", c.table(b, fill_columns)]
    lines += ["", "Scripts: `backend/app/equity_lab/limit_exec.py`, `limit_rerun_india.py`, `limit_rerun_report.py`, `backend/app/delta_lab/limit_rerun_crypto.py`. "
              f"Written {datetime.now(timezone.utc) + timedelta(0):%Y-%m-%d %H:%M} UTC."]
    PRIVATE_OUT = c.ROOT / "diagnostics" / "private_reports"      # the full report holds broker-derived figures: the public copy is redacted by hand
    PRIVATE_OUT.mkdir(parents=True, exist_ok=True)
    (PRIVATE_OUT / "limit_order_rerun.md").write_text("\n".join(lines))
    print("rows", len(rows), count)
    for r in passes + a_only + ranked:
        print(r.get("verdict"), r["strategy"], r["variant"], "A", n(r.get("A"), 2), "B", n(r.get("B"), 2), r.get("B_ci"), "n", r["filled"], "stopb", n(r.get("stop_b"), 2), "prev", n(r["previous"], 2), "dsr", n(r["dsr"], 3), "missed", n(r.get("missed %")), n(r.get("missed mean"), 2))
    better = [r for r in rows if r["previous"] is not None and "B" in r and r["B"] > r["previous"]]
    print("B better than previous:", len(better), "of", sum(r["previous"] is not None and "B" in r for r in rows), "| B mean>0:", sum(r.get("B", -1) > 0 for r in rows), "| A mean>0:", sum(r.get("A", -1) > 0 for r in rows))


if __name__ == "__main__":
    main()
