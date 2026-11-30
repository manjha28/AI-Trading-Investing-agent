"""Is the 5 EMA short's small positive gross result more than chance? Research only: stored candles, no orders.
Rules: reports/five_ema_final/preregistration.md. Run from backend/:  PYTHONPATH=. python -m app.delta_lab.five_ema_final
"""
from __future__ import annotations

import bisect
from pathlib import Path

import numpy as np
import pandas as pd

from app.delta_lab import five_ema_close as base

ROOT = Path(__file__).resolve().parents[3]
OUT, WORK = ROOT / "reports" / "five_ema_final", ROOT / "data" / "five_ema_final"
SIMS, HOLD = 1000, 10_000          # 2,000 five-minute candles in minutes


class Path1m:
    """First-passage on 1-minute bars for many entries at once, using block maxima and minima."""

    def __init__(self, o, h, low, c):
        self.o, self.c, self.n = o, c, len(c)
        self.hi, self.lo = [h], [-low]
        for level in range(1, 15):
            step = 1 << (level - 1)
            for table in (self.hi, self.lo):
                prev = table[-1]
                cur = prev.copy()
                cur[:-step] = np.maximum(prev[:-step], prev[step:])
                table.append(cur)

    def first_reach(self, table, start, end, level):
        """First index in [start, end) with value >= level, else end."""
        pos = start.copy()
        for k in range(14, -1, -1):
            size = 1 << k
            ok = (pos + size <= end)
            idx = np.where(ok, pos, 0)
            ok &= table[k][idx] < level
            pos = np.where(ok, pos + size, pos)
        return pos

    def short(self, k, entry, stop, rr):
        """(gross return, exit index) for shorts entered in minute k. Stop first on a shared minute and in the entry minute; target only later."""
        end = np.minimum(k + HOLD, self.n)
        target = entry - rr * (stop - entry)
        s = self.first_reach(self.hi, k, end, stop)
        t = self.first_reach(self.lo, np.minimum(k + 1, end), end, -target)
        stopped, hit = (s < end) & (s <= t), (t < end) & (t < s)
        q = np.where(stopped, s, np.where(hit, t, end - 1))
        price = np.where(hit, target, self.c[q])
        price = np.where(stopped, np.where(s == k, stop, np.maximum(stop, self.o[np.minimum(q, self.n - 1)])), price)
        return (entry - price) / entry, q


def actual(data, rr: int) -> pd.DataFrame:
    """The frozen strategy's trades with entry minute, entry and stop (same rules as five_ema_close.simulate)."""
    m, mt, b, bt, ft, fr = data
    mo, ml = m.o.to_numpy(), m.l.to_numpy()
    p = Path1m(mo, m.h.to_numpy(), ml, m.c.to_numpy())
    bh, bl, ba, bz = (b[x].to_numpy() for x in ("h", "l", "a", "z"))
    rows, busy = [], -1
    for first, last_bar, _side, s in (o for o in base.orders(b, "whole candle", "ema") if o[2] < 0):
        if bz[s] <= busy:
            continue
        a, z = max(ba[first], busy + 1), bz[last_bar - 1]
        if a >= z:
            continue
        hit = ml[a:z] <= bl[s]
        if not hit.any():
            continue
        k = a + int(hit.argmax())
        entry, stop = min(mo[k], bl[s]), bh[s] * 1.0005
        if stop <= entry:
            continue
        g, q = p.short(np.array([k]), np.array([entry]), np.array([stop]), rr)
        rows.append((k, int(mt[k]), entry, stop, (stop - entry) / entry, float(g[0]), int(q[0])))
        busy = int(q[0])
    return pd.DataFrame(rows, columns=["k", "t", "entry", "stop", "risk", "gross", "exit"])


def random_run(rng, p: Path1m, mt, a: pd.DataFrame, rr: int, month_lo, month_hi, same_day: bool):
    """One simulation: every actual trade redrawn at another time, keeping its stop distance and month, one position at a time."""
    n = len(a)
    taken_start: list[int] = []
    taken_end: list[int] = []
    gross, who = np.full(n, np.nan), np.arange(n)
    t0, risk = a.t.to_numpy(), a.risk.to_numpy()
    day = t0 // 86400 * 86400
    for _ in range(12):
        if not len(who):
            break
        if same_day:
            when = day[who] + rng.integers(0, 1440, len(who)) * 60
        else:
            days = rng.integers(month_lo[who], month_hi[who])
            when = days * 86400 + (t0[who] % 86400) + rng.integers(-30, 31, len(who)) * 60
        k = np.searchsorted(mt, when)
        k = np.minimum(k, len(mt) - 2)
        entry = p.o[k]
        g, q = p.short(k, entry, entry * (1 + risk[who]), rr)
        left = []
        order = np.argsort(k, kind="stable")
        real = np.abs(mt[k] - when) <= 120                       # a time inside a data gap is redrawn
        for j in order:
            start, stop = int(k[j]), int(q[j])
            i = bisect.bisect_left(taken_start, start)
            if not real[j] or (i and taken_end[i - 1] >= start) or (i < len(taken_start) and taken_start[i] <= stop):
                left.append(who[j])
                continue
            taken_start.insert(i, start)
            taken_end.insert(i, stop)
            gross[who[j]] = g[j]
        who = np.array(sorted(left), dtype=int)
    return gross


def pf(g: np.ndarray) -> float:
    loss = -g[g < 0].sum()
    return float(g[g > 0].sum() / loss) if loss else np.nan


def quality(x: pd.DataFrame, start: int, end: int) -> dict:
    g = x.gross.to_numpy()
    day = x.groupby(x.t // 86400).gross.sum().reindex(range(start // 86400, end // 86400 + 1), fill_value=0.0)
    down = np.sqrt((np.minimum(day, 0) ** 2).mean())
    curve = np.cumsum(g * 100)
    return {"trades": len(g), "gross bps": round(float(g.mean() * 1e4), 2), "gross R": round(float((g / x.risk.to_numpy()).mean()), 4), "PF": round(pf(g), 3),
            "win %": round(float((g > 0).mean() * 100), 1), "max DD (% of one position)": round(float((np.maximum.accumulate(np.maximum(curve, 0)) - curve).max()), 1),
            "Sharpe": round(float(day.mean() / day.std() * np.sqrt(365)), 2), "Sortino": round(float(day.mean() / down * np.sqrt(365)), 2)}


def removals(g: np.ndarray) -> list[dict]:
    order = np.sort(g)
    winners = int((g > 0).sum())
    out = []
    for label, k in (("none", 0), ("best 5", 5), ("best 10", 10), (f"best 1% of winners ({max(1, round(winners * 0.01))})", max(1, round(winners * 0.01)))):
        rest = order[: len(order) - k]
        out.append({"removed": label, "gross bps": round(float(rest.mean() * 1e4), 2), "PF": round(pf(rest), 3)})
    return out


def md(rows: list[dict]) -> str:
    cols = list(dict.fromkeys(k for r in rows for k in r))
    return "\n".join(["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(str(r.get(c, "—")) for c in cols) + " |" for r in rows])


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    data = base.load()
    m, mt, b, bt = data[0], data[1], data[2], data[3]
    p = Path1m(m.o.to_numpy(), m.h.to_numpy(), m.l.to_numpy(), m.c.to_numpy())
    start, end = bt[30], bt[-1]
    cut1, cut2 = start + (end - start) * 0.6, start + (end - start) * 0.8
    periods = (("train", start, cut1), ("validation", cut1, cut2), ("final (seen before)", cut2, end + 1), ("all", start, end + 1))
    day = lambda s: str(pd.to_datetime(int(s), unit="s").date())
    lines = ["# 5 EMA short: is there a gross edge? (30 Nov 2026)", "", "Research only. Decision support, not investment advice. **All results are hypothetical.** Gross: no fees, slippage or funding.",
             f"Delta India BTCUSD, {day(start)} to {day(end)}; train to {day(cut1)}, validation to {day(cut2)}. Rules: `preregistration.md`.", ""]
    verdicts = {}
    for rr in (5, 6):
        a = actual(data, rr)
        old = base.simulate(data, [o for o in base.orders(b, "whole candle", "ema") if o[2] < 0], f"{rr}R", 0.0005)
        check = f"Check against the earlier engine: {len(a)} / {len(old)} trades, mean gross {a.gross.mean() * 1e4:.3f} / {old.gross.mean() * 1e4:.3f} bps."
        print(rr, check, flush=True)
        a.to_csv(WORK / f"trades_{rr}R.csv.gz", index=False)
        stamp = pd.to_datetime(a.t, unit="s")
        first = stamp.dt.to_period("M").dt.start_time
        lo = np.maximum(first.dt.as_unit("s").astype("int64").to_numpy(), start) // 86400
        hi = np.minimum((first + pd.offsets.MonthBegin(1)).dt.as_unit("s").astype("int64").to_numpy(), end) // 86400
        hi = np.maximum(hi, lo + 1)
        masks = {name: ((a.t >= s) & (a.t < e)).to_numpy() for name, s, e in periods}
        lines += [f"## {rr}R", "", check, "", "### Test 1: gross quality", "", md([{"period": n} | quality(a[masks[n]], int(s), int(e - 1)) for n, s, e in periods]), ""]
        for same_day, label in ((False, "primary: same month and time of day"), (True, "secondary: same day, random time")):
            rng = np.random.default_rng([rr, int(same_day), 2026])
            means = {n: np.empty(SIMS) for n in masks}
            factors = {n: np.empty(SIMS) for n in masks}
            filled = np.empty(SIMS)
            for s_i in range(SIMS):
                g = random_run(rng, p, mt, a, rr, lo, hi, same_day)
                filled[s_i] = np.isfinite(g).mean()
                for n, mask in masks.items():
                    v = g[mask]
                    v = v[np.isfinite(v)]
                    means[n][s_i], factors[n][s_i] = v.mean() * 1e4, pf(v)
                if s_i % 250 == 0:
                    print(rr, label, "simulation", s_i, flush=True)
            np.savez_compressed(WORK / f"random_{rr}R_{'sameday' if same_day else 'month'}.npz", **{f"mean_{n.split()[0]}": v for n, v in means.items()}, **{f"pf_{n.split()[0]}": v for n, v in factors.items()})
            rows = []
            for n, mask in masks.items():
                obs, obs_pf = float(a.gross[mask].mean() * 1e4), pf(a.gross[mask].to_numpy())
                v, f = means[n], factors[n]
                rows.append({"period": n, "actual bps": round(obs, 2), "random median": round(float(np.median(v)), 2), "random 95th": round(float(np.percentile(v, 95)), 2),
                             "actual percentile": round(float((v < obs).mean() * 100), 1), "actual minus median": round(obs - float(np.median(v)), 2),
                             "p (random >= actual)": round(float(((v >= obs).sum() + 1) / (SIMS + 1)), 3), "actual PF": round(obs_pf, 3), "random median PF": round(float(np.median(f)), 3),
                             "PF percentile": round(float((f < obs_pf).mean() * 100), 1)})
            lines += [f"### Test 2: random entries ({label}; {SIMS} simulations, {filled.mean() * 100:.1f}% of trades placed)", "", md(rows), ""]
            print(rr, label)
            for r in rows:
                print("  ", r)
            if not same_day:
                primary = {r["period"]: r for r in rows}
        lines += ["### Test 3: without the best trades", ""]
        kept = []
        for n, mask in masks.items():
            r = removals(a.gross[mask].to_numpy())
            lines += [f"**{n}**", "", md(r), ""]
            print(rr, n, r)
            if n != "all":
                kept.append(r[-1]["gross bps"] > 0)
        monthly = [{"month": str(k), "trades": len(v), "gross bps": round(float(v.gross.mean() * 1e4), 2), "summed %": round(float(v.gross.sum() * 100), 1)} for k, v in a.groupby(stamp.dt.to_period("M"))]
        quarterly = [{"quarter": str(k), "trades": len(v), "gross bps": round(float(v.gross.mean() * 1e4), 2), "summed %": round(float(v.gross.sum() * 100), 1)} for k, v in a.groupby(stamp.dt.to_period("Q"))]
        lines += [f"Months profitable: {sum(r['summed %'] > 0 for r in monthly)} of {len(monthly)}. Quarters profitable: {sum(r['summed %'] > 0 for r in quarterly)} of {len(quarterly)}.", "",
                  md(quarterly), "", md(monthly), ""]
        print(rr, "months+", sum(r["summed %"] > 0 for r in monthly), "/", len(monthly), "quarters+", sum(r["summed %"] > 0 for r in quarterly), "/", len(quarterly))
        for r in quarterly:
            print("   ", r)
        for n, s, e in periods:
            print(rr, "quality", n, quality(a[masks[n]], int(s), int(e - 1)))
        allp = primary["all"]
        if allp["p (random >= actual)"] < 0.01 and all(primary[n]["actual percentile"] >= 90 for n in masks if n != "all") and all(kept):
            verdicts[rr] = "A"
        elif allp["actual percentile"] < 80:
            verdicts[rr] = "C"
        else:
            verdicts[rr] = "B"
    final = "A" if set(verdicts.values()) == {"A"} else "C" if set(verdicts.values()) == {"C"} else "B"
    words = {"A": "evidence of a genuine gross edge: keep the rules frozen for a new prospective evaluation", "B": "weak or inconclusive: do not develop further until new data arrives", "C": "no evidence of an edge: retire the strategy"}
    lines[2:2] = [f"## Verdict: {final}, {words[final]}", "", f"By target: 5R {verdicts[5]}, 6R {verdicts[6]}.", ""]
    lines += ["## Test 4: multiple testing", "",
              "- The 5 EMA family has been run in roughly 750 earlier variants, and today in 48 close-signal, 32 corrected-rule, 6 midpoint-stop and 8 filtered versions.",
              "- 5R was the best fixed target of the corrected short over ALL data, including the final period; 6R was added after seeing that. Neither is an independent discovery.",
              "- With that many looks, a one-sided 5% result is expected by luck several times. The pre-set bar was therefore 1%, and even that does not fully correct for the search.", ""]
    (OUT / "report.md").write_text("\n".join(lines))
    print("VERDICT", final, verdicts)


if __name__ == "__main__":
    main()
