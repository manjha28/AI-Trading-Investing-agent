"""5 EMA close-signal stop-entry backtest, BTCUSD 5m (owner's rules, 30 Nov 2026). Research only: stored candles, no orders, no broker.

Long: a candle closes above EMA(5, close); buy stop at its high; stop-loss below its low. Short mirrored. Exits vary, entry and stop do not.
Fills and exits are walked on 1-minute bars; in a minute that touches both stop and target (or is the entry minute and touches the stop) the stop is taken.
Floats: research statistics, not money. Run from backend/:  PYTHONPATH=. python -m app.delta_lab.five_ema_close
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

STORE = Path("/tmp/market_store/delta/BTCUSD")
OUT = Path(__file__).resolve().parents[3] / "reports" / "2026-11-30-five-ema-close-signal.md"
FEE, SLIP = 0.0005 * 1.18, 0.0001                 # a side: taker 0.05% + GST, and 1 bp slippage
EXITS = ["1R", "1.5R", "2R", "3R", "4R", "5R", "prior candle trail", "close back across EMA", "ATR trail 3x", "half at 1R, rest prior-candle trail", "after 12 candles", "after 48 candles"]


def load():
    m = pd.read_csv(STORE / "1m.csv.gz")
    m["t"] = pd.to_datetime(m.t, utc=True, format="ISO8601")
    m = m.drop_duplicates("t").sort_values("t").set_index("t")
    b = m.resample("5min").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
    tr = np.maximum(b.h - b.l, np.maximum((b.h - b.c.shift()).abs(), (b.l - b.c.shift()).abs()))
    b["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    b["ema"] = b.c.ewm(span=5, adjust=False).mean()
    b["smooth"] = b.ema.ewm(span=5, adjust=False).mean()
    mt = m.index.as_unit("s").asi8
    bt = b.index.as_unit("s").asi8
    b["a"], b["z"] = np.searchsorted(mt, bt), np.searchsorted(mt, bt + 300)
    f = pd.read_csv(STORE / "funding_1h.csv.gz")
    f["t"] = pd.to_datetime(f.t, utc=True, format="ISO8601")
    f = f[(f.t >= b.index[0]) & (f.t.dt.hour % 8 == 0) & (f.t.dt.minute == 0)].drop_duplicates("t").sort_values("t")
    col = "c" if "c" in f else f.columns[-1]
    return m, mt, b, bt, f.t.dt.as_unit("s").astype("int64").to_numpy(), f[col].to_numpy(float) / 100


def orders(b, rule: str, line: str):
    """(first 5m bar the order is live, last bar + 1, side, signal bar)."""
    above = (b.c > b[line]).to_numpy()
    below = (b.c < b[line]).to_numpy()
    n = len(b)
    if rule == "whole candle":                     # corrected rule: the entire candle beyond the EMA; the order lives for the following candle only
        up, down = (b.l > b[line]).to_numpy(), (b.h < b[line]).to_numpy()
        return [(i + 1, i + 2, 1 if up[i] else -1, i) for i in range(30, n - 1) if up[i] or down[i]]
    if rule == "latest candle":                    # every closing candle sets the order for the next candle only
        return [(i + 1, i + 2, 1 if above[i] else -1, i) for i in range(30, n - 1) if above[i] or below[i]]
    state = np.where(above, 1, np.where(below, -1, 0))
    cross = [i for i in range(30, n - 1) if state[i] and state[i] != state[i - 1]]
    return [(i + 1, min(n, j + 1), int(state[i]), i) for i, j in zip(cross, cross[1:] + [n - 1])]      # first close across; waits until the next cross


def simulate(data, plan, exit_name: str, buf: float, stops: np.ndarray | None = None, entry_minute_stop: bool = True):
    m, mt, b, bt, ft, fr = data
    mo, mh, ml = m.o.to_numpy(), m.h.to_numpy(), m.l.to_numpy()
    bo, bh, bl, bc, atr, ema, ba, bz = (b[k].to_numpy() for k in ("o", "h", "l", "c", "atr", "ema", "a", "z"))
    n = len(bc)
    out, busy = [], -1
    for first, last, side, s in plan:
        if bz[s] <= busy:
            continue
        level = bh[s] if side > 0 else bl[s]
        stop = stops[s] if stops is not None else bl[s] * (1 - buf) if side > 0 else bh[s] * (1 + buf)
        a, z = ba[first], bz[last - 1]
        a = max(a, busy + 1)
        if a >= z:
            continue
        hit = (mh[a:z] >= level) if side > 0 else (ml[a:z] <= level)
        if not hit.any():
            continue
        k = a + int(hit.argmax())
        entry = max(mo[k], level) if side > 0 else min(mo[k], level)
        risk = (entry - stop) * side
        if risk <= 0:
            continue
        j0 = int(np.searchsorted(bz, k, side="right"))            # the 5m bar holding the entry minute
        rr = float(exit_name[:-1]) if exit_name.endswith("R") else None
        target = entry + side * rr * risk if rr else None
        hold = int(exit_name.split()[1]) if exit_name.startswith("after") else 2000
        cur, left, got, exit_k = stop, 1.0, 0.0, None
        half = entry + side * risk if exit_name.startswith("half") else None
        best = entry
        for j in range(j0, min(n, j0 + hold + 1)):
            lo, hi = max(k if entry_minute_stop else k + 1, ba[j]), bz[j]
            if lo >= hi:
                continue
            reach_stop = (ml[lo:hi].min() <= cur) if side > 0 else (mh[lo:hi].max() >= cur)
            want = target if target is not None else half if (half is not None and left == 1.0) else None
            reach_tp = want is not None and ((mh[lo:hi].max() >= want) if side > 0 else (ml[lo:hi].min() <= want))
            if reach_stop or reach_tp:
                for q in range(lo, hi):
                    if (ml[q] <= cur) if side > 0 else (mh[q] >= cur):
                        fill = cur if q == k else (min(cur, mo[q]) if side > 0 else max(cur, mo[q]))
                        got, left, exit_k = got + left * fill, 0.0, q
                        break
                    if want is not None and q > k and ((mh[q] >= want) if side > 0 else (ml[q] <= want)):
                        if target is not None:
                            got, left, exit_k = got + left * want, 0.0, q
                            break
                        got, left, want = got + 0.5 * want, 0.5, None
                if left == 0.0:
                    break
            if j == j0 + hold or j == n - 1:
                got, left, exit_k = got + left * bc[j], 0.0, bz[j] - 1
                break
            if j > j0:                                            # rules judged on completed candles after the entry candle
                if exit_name == "close back across EMA" and (bc[j] - ema[j]) * side < 0:
                    got, left, exit_k = got + left * bo[j + 1], 0.0, ba[j + 1]
                    break
                if exit_name.startswith(("prior", "half")) and (exit_name.startswith("prior") or left < 1.0):
                    cur = max(cur, bl[j]) if side > 0 else min(cur, bh[j])
                if exit_name == "stop trailed at EMA":
                    cur = max(cur, ema[j]) if side > 0 else min(cur, ema[j])
                if exit_name.startswith("ATR"):
                    best = max(best, bh[j]) if side > 0 else min(best, bl[j])
                    cur = max(cur, best - 3 * atr[j]) if side > 0 else min(cur, best + 3 * atr[j])
        if left:
            got, exit_k = got + left * bc[-1], len(mt) - 1
        gross = side * (got - entry) / entry
        lo_f, hi_f = np.searchsorted(ft, [mt[k], mt[exit_k]], side="right")
        funding = side * float(fr[lo_f:hi_f].sum())
        out.append((mt[k], side, gross, gross - 2 * (FEE + SLIP) - funding, risk / entry, exit_k == k))
        busy = exit_k
    return pd.DataFrame(out, columns=["t", "side", "gross", "net", "risk", "same_minute"])


def stats(x: pd.DataFrame) -> dict:
    if not len(x):
        return {"trades": 0}
    net = x.net.to_numpy() * 1e4
    gain, loss = net[net > 0].sum(), -net[net < 0].sum()
    return {"trades": len(x), "win %": round(float((net > 0).mean() * 100), 1), "gross bps": round(float(x.gross.mean() * 1e4), 2), "net bps": round(float(net.mean()), 2),
            "PF": round(float(gain / loss), 2) if loss else None}


def table(rows: list[dict]) -> str:
    cols = list(rows[0])
    return "\n".join(["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(str(r.get(c, "—")) for c in cols) + " |" for r in rows])


def main() -> None:
    data = load()
    b = data[2]
    start, end = data[3][30], data[3][-1]
    cut1, cut2 = start + (end - start) * 0.6, start + (end - start) * 0.8
    day = lambda s: str(pd.to_datetime(int(s), unit="s").date())
    lines = ["# 5 EMA close-signal stop entry: BTCUSD 5m backtest", "", "Research only. Decision support, not investment advice. **All results are hypothetical.** No order was placed; paper and live are unchanged.", "",
             "## Rules tested", "", "- A candle closes above EMA(5, close): buy stop at its high, stop-loss below its low. Below the EMA: sell stop at its low, stop-loss above its high.",
             "- One position at a time. Fills and exits walked on 1-minute bars; if a minute touches both stop and target, the stop is taken.",
             "- Costs a side: taker 0.05% + 18% GST, plus 1 bp slippage (13.8 bps a round trip), and funding at 8-hour settlements.",
             f"- Delta India data {day(start)} to {day(end)}. Train to {day(cut1)}, validation to {day(cut2)}, final check after.",
             "- 1 bp = 0.01% of position value. Figures are per trade at 1x; leverage multiplies them, it does not change their sign.", ""]
    results, risk_note = {}, None
    variants = [("latest candle", "ema", 0.0005), ("first close across", "ema", 0.0005), ("latest candle", "ema", 0.0), ("latest candle", "smooth", 0.0005)]
    for rule, line, buf in variants:
        plan = orders(b, rule, line)
        label = f"{rule}; {'EMA line' if line == 'ema' else 'smoothing line'}; stop buffer {buf * 100:.2f}%"
        rows = []
        for ex in EXITS:
            x = simulate(data, plan, ex, buf)
            tr, va, fin = x[x.t < cut1], x[(x.t >= cut1) & (x.t < cut2)], x[x.t >= cut2]
            results[(label, ex)] = (x, tr, va, fin)
            s = stats(x)
            rows.append({"exit": ex} | s | {"train net": stats(tr).get("net bps"), "validation net": stats(va).get("net bps"), "final net": stats(fin).get("net bps")})
            print(label, "|", ex, s, flush=True)
            if risk_note is None:
                risk_note = float(x.risk.median() * 1e4)
        lines += [f"## {label}", "", table(rows), ""]
    best = max(results, key=lambda k: stats(pd.concat(results[k][1:3])).get("net bps", -1e9))
    x, tr, va, fin = results[best]
    positive = sum(stats(v[0]).get("net bps", -1) > 0 for v in results.values())
    gross_pos = sum(stats(v[0]).get("gross bps", -1) > 0 for v in results.values())
    lines += ["## Best exit, chosen on train and validation only", "", f"**{best[1]}** ({best[0]}).", "",
              table([{"period": n} | stats(v) for n, v in (("train", tr), ("validation", va), ("final check", fin), ("all", x), ("longs", x[x.side > 0]), ("shorts", x[x.side < 0]))]), "",
              f"- {positive} of {len(results)} combinations are positive after costs over all data; {gross_pos} are positive before costs.",
              f"- Median stop distance on the first variant is {risk_note:.1f} bps, against 13.8 bps of costs a round trip.", ""]
    OUT.write_text("\n".join(lines))
    print("BEST", best, stats(x), "| final", stats(fin), "| positive", positive, "of", len(results), "| gross positive", gross_pos, "| median risk bps", round(risk_note, 1))


def corrected() -> None:
    """The owner's corrected rule. Longs and shorts are simulated separately, each holding one position of its own."""
    data = load()
    start, end = data[3][30], data[3][-1]
    cut1, cut2 = start + (end - start) * 0.6, start + (end - start) * 0.8
    day = lambda s: str(pd.to_datetime(int(s), unit="s").date())
    exits = ["1R", "1.5R", "2R", "3R", "4R", "5R", "close back across EMA", "stop trailed at EMA"]
    plan = orders(data[2], "whole candle", "ema")
    lines = ["# Corrected 5 EMA strategy: BTCUSD 5m backtest", "", "Research only. Decision support, not investment advice. **All results are hypothetical.** No order was placed; paper and live are unchanged.", "",
             "## Rules tested", "", "- Long: a candle entirely above EMA(5, close); buy stop at its high for the next candle only; stop-loss below its low.",
             "- Short: a candle entirely below the EMA; sell stop at its low for the next candle only; stop-loss above its high.",
             "- Longs and shorts are separate backtests, each with one position at a time. Fills and exits walked on 1-minute bars; stop first on a tie.",
             "- Costs a side: taker 0.05% + 18% GST and 1 bp slippage (13.8 bps a round trip), plus funding at 8-hour settlements.",
             f"- Delta India {day(start)} to {day(end)}. Train to {day(cut1)}, validation to {day(cut2)}, final after. 1 bp = 0.01% of position value, at 1x.", ""]
    for buf in (0.0005, 0.0):
        for side, name in ((1, "LONG"), (-1, "SHORT")):
            rows, risk = [], None
            for ex in exits:
                x = simulate(data, [o for o in plan if o[2] == side], ex, buf)
                parts = (x[x.t < cut1], x[(x.t >= cut1) & (x.t < cut2)], x[x.t >= cut2])
                net = x.net.to_numpy() * 100                      # % of position, summed at a constant position size
                rows.append({"exit": ex} | stats(x) | {"total net %": round(float(net.sum()), 0), "worst %": round(float(net.min()), 2),
                             "train net bps": stats(parts[0]).get("net bps"), "validation net bps": stats(parts[1]).get("net bps"), "final net bps": stats(parts[2]).get("net bps")})
                risk = risk or round(float(x.risk.median() * 1e4), 1)
                print(name, buf, "|", ex, rows[-1], flush=True)
            lines += [f"## {name}, stop {buf * 100:.2f}% beyond the candle" + ("" if buf else " (sensitivity)"), "", table(rows), "", f"Median stop distance {risk} bps.", ""]
    OUT.with_name("2026-11-30-five-ema-corrected.md").write_text("\n".join(lines))


# ───────────────────────── shorts only: three stop rules, 5R and 6R (owner's brief, 30 Nov 2026) ─────────────────────────
SHORT_STOPS = ("A: midpoint if the signal candle is large, else high + 0.05%", "B: always the midpoint", "C: high + 0.05% (baseline)")


def short_stops(b: pd.DataFrame) -> dict[str, np.ndarray]:
    rng = b.h - b.l
    large = (rng > 2 * rng.rolling(20).mean().shift(1)).to_numpy()          # the 20 completed candles BEFORE the signal candle
    mid, above = ((b.h + b.l) / 2).to_numpy(), (b.h * 1.0005).to_numpy()
    return {SHORT_STOPS[0]: np.where(large, mid, above), SHORT_STOPS[1]: mid, SHORT_STOPS[2]: above, "large": large}


def full_stats(x: pd.DataFrame) -> dict:
    if not len(x):
        return {"trades": 0}
    net = x.net.to_numpy() * 100                                           # % of position per trade
    total = np.cumsum(net)
    equity = np.cumprod(1 + x.net.to_numpy())
    peak = np.maximum.accumulate(np.maximum(equity, 1.0))
    return stats(x) | {"cumulative P&L, % of one position": round(float(total[-1]), 1), "max DD of it, % points": round(float((np.maximum.accumulate(np.maximum(total, 0)) - total).max()), 1),
                       "compounded %": round(float((equity[-1] - 1) * 100), 2), "max DD compounded %": round(float((1 - equity / peak).max() * 100), 2),
                       "median stop bps": round(float(x.risk.median() * 1e4), 1), "closed in entry minute %": round(float(x.same_minute.mean() * 100), 1)}


def shorts(until: float = 1.0) -> None:
    """`until` < 0.8 cuts the data off before the final period (used while checking the code)."""
    data = load()
    m, mt, b, bt, ft, fr = data
    start, end = bt[30], bt[-1]
    cut1, cut2 = start + (end - start) * 0.6, start + (end - start) * 0.8
    if until < 1.0:
        keep = int(np.searchsorted(bt, start + (end - start) * until))
        b = b.iloc[:keep]
        data = (m, mt, b, bt[:keep], ft, fr)
    day = lambda s: str(pd.to_datetime(int(s), unit="s").date())
    plan = [o for o in orders(b, "whole candle", "ema") if o[2] < 0]
    stops = short_stops(b)
    periods = (("train", start, cut1), ("validation", cut1, cut2), ("final", cut2, end + 1), ("all", start, end + 1))
    got = {}
    for rule in SHORT_STOPS:
        for target in ("5R", "6R"):
            x = simulate(data, plan, target, 0.0005, stops=stops[rule])
            got[(rule, target)] = x
            if until < 1.0:
                x = x[x.t < cut2]
                print("check", rule[0], target, "trades", len(x), "train/val net bps", stats(x[x.t < cut1]).get("net bps"), stats(x[x.t >= cut1]).get("net bps"), "same minute %", round(x.same_minute.mean() * 100, 1))
    if until < 1.0:
        return
    columns = ["stop", "target", "trades", "win %", "gross bps", "net bps", "PF", "cumulative P&L, % of one position", "max DD of it, % points", "compounded %",
               "max DD compounded %", "median stop bps", "closed in entry minute %"]
    lines = ["# 5 EMA short only, midpoint stop variants: BTCUSD 5m backtest (30 Nov 2026)", "",
             "Research only. Decision support, not investment advice. **All results are hypothetical.** No order was placed; paper, live and production are unchanged.", "",
             "## Rules", "", "- Signal: a candle entirely below EMA(5, close). Entry: sell stop at its low, valid for the following candle only. One position at a time. Shorts only.",
             "- Stop A: if the signal candle's range is over 2 x the mean range of the 20 completed candles before it, its midpoint; otherwise 0.05% above its high. Stop B: always the midpoint. Stop C: 0.05% above the high.",
             "- Target: 5R or 6R, R measured from the actual entry fill to the stop. Positions with neither are closed after 2,000 candles.",
             "- Fills walked on 1-minute bars. Stop and target in one minute: the stop. A stop touched in the entry minute counts, even if that high may have come before the entry.",
             "- Costs a side: taker 0.05% + 18% GST and 1 bp slippage (13.8 bps a round trip), plus funding at 8-hour settlements.",
             f"- Delta India BTCUSD, {day(start)} to {day(end)} (a gap of about 10 days from 31 Dec 2023). Train to {day(cut1)}, validation to {day(cut2)}, final after.",
             f"- Signal candles below the EMA: {len(plan):,}; of those, {int(stops['large'][[o[3] for o in plan]].sum()):,} are large by the 2 x rule.",
             "- 1 bp = 0.01% of position value, at 1x. 'Cumulative P&L, % of one position' adds each trade's % at the same position size and is NOT an account return; 'compounded' reinvests the whole equity each time.",
             "- **The final period is not untouched:** the baseline's 5R and the two earlier versions of this strategy were already run over it. No setting here was chosen from it.", ""]
    for label, lo, hi in periods:
        rows = [{"stop": rule[0], "target": target} | full_stats(x[(x.t >= lo) & (x.t < hi)]) for (rule, target), x in got.items()]
        lines += [f"## {label.capitalize()}", "", table([{c: r.get(c, "—") for c in columns} for r in rows]), ""]
        print("==", label)
        for r in rows:
            print(" | ".join(str(r.get(c, "—")) for c in columns))
    rows = []
    for rule in SHORT_STOPS[:2]:
        for target in ("5R", "6R"):
            base, x = got[(SHORT_STOPS[2], target)], got[(rule, target)]
            row = {"stop": rule[0], "target": target}
            for label, lo, hi in periods:
                a, c = x[(x.t >= lo) & (x.t < hi)], base[(base.t >= lo) & (base.t < hi)]
                row[f"{label}: net bps vs C"] = round(float((a.net.mean() - c.net.mean()) * 1e4), 2)
            row["total % vs C"] = round(float((x.net.sum() - base.net.sum()) * 100), 1)
            row["trades vs C"] = len(x) - len(base)
            rows.append(row)
    bound = [{"stop": rule[0], "target": target} | stats(simulate(data, plan, target, 0.0005, stops=stops[rule], entry_minute_stop=False)) for rule in SHORT_STOPS for target in ("5R", "6R")]
    lines += ["## Against the baseline (positive = better than C with the same target)", "", table(rows), "",
              "## Optimistic bound (not a result): stops in the entry minute ignored", "", table(bound), "", "Stops:", ""] + [f"- {r}" for r in SHORT_STOPS] + [""]
    OUT.with_name("2026-11-30-five-ema-short-midpoint.md").write_text("\n".join(lines))
    print("COMPARE", rows)
    print("BOUND", bound)
    print("signals", len(plan), "large", int(stops["large"][[o[3] for o in plan]].sum()), "splits", day(start), day(cut1), day(cut2), day(end))


if __name__ == "__main__":
    import sys
    if "shorts-check" in sys.argv:
        shorts(until=0.8)
    elif "shorts" in sys.argv:
        shorts()
    else:
        corrected() if "corrected" in sys.argv else main()
