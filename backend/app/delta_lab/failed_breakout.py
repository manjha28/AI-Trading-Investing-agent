"""Failed breakout with open-interest and funding context. Research only: stored public data, no orders. Rules: reports/failed_breakout/preregistration.md.

Run from backend/:  PYTHONPATH=. python -m app.delta_lab.failed_breakout audit | check | train | validation
Floats: research statistics, not money.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
STORE = Path("/tmp/market_store/delta")
OUT, WORK = ROOT / "reports" / "failed_breakout", ROOT / "data" / "failed_breakout"
START, VAL, END = (pd.Timestamp(x, tz="UTC") for x in ("2024-12-01", "2025-10-01", "2026-03-19"))      # nothing from END on is ever read
SPLITS = {"train": (START, VAL), "validation": (VAL, END)}
TAKER, MAKER, ORDER_USD, DRAWS, HORIZON = 0.0005 * 1.18, 0.0002 * 1.18, 1000.0, 20, 2000
VARIANTS = ("P", "P+OI", "P+funding", "P+OI+funding")


def series(symbol: str, name: str, until: pd.Timestamp) -> pd.DataFrame | None:
    f = STORE / symbol / f"{name}.csv.gz"
    if not f.exists():
        return None
    d = pd.read_csv(f)
    d["t"] = pd.to_datetime(d.t, utc=True, format="ISO8601")
    d = d[(d.t >= START) & (d.t < until)].drop_duplicates("t").sort_values("t").set_index("t")
    return d if len(d) else None


def load(symbol: str, product: dict, until: pd.Timestamp) -> dict | None:
    if product.get("settlement"):
        until = min(until, pd.Timestamp(product["settlement"]))
    m, oi, fund = (series(symbol, n, until) for n in ("15m", "oi_1h", "funding_1h"))
    if m is None or oi is None or fund is None or len(m) < 200:
        return None
    return prepare(m, oi, fund, product)


def prepare(m: pd.DataFrame, oi: pd.DataFrame, fund: pd.DataFrame, product: dict) -> dict:
    """Frames indexed by UTC bar start (15m: o h l c v; hourly OI and funding: c) -> the arrays the rules use. Shared with the paper test."""
    bar = pd.Timedelta("15min")
    close_at = m.index + bar
    # hourly rows become usable one hour after their stamp
    q = oi.c.astype(float)
    ratio = q / q.shift(1).where(q.index.to_series().diff() == pd.Timedelta("1h"))
    bad = (q <= 0) | q.isna() | (ratio > 5) | (ratio < 0.2)
    q = q.where(~bad)
    usable = pd.DataFrame({"now": q, "before": q.shift(1).where(q.index.to_series().diff() == pd.Timedelta("1h"))})
    usable.index = usable.index + pd.Timedelta("1h")
    f = fund.c.astype(float)
    ft = pd.DataFrame({"f": f, "p80": f.shift(1).rolling(720, min_periods=500).quantile(0.80), "p20": f.shift(1).rolling(720, min_periods=500).quantile(0.20)})
    ft.index = ft.index + pd.Timedelta("1h")
    hour = close_at.floor("1h")                                           # the last completed hour at the decision time
    now_oi, now_f = usable.reindex(hour), ft.reindex(hour)
    usd = m.v * float(product["cv"]) * m.c
    turnover = usd.shift(1).rolling(96, min_periods=96).sum()
    empty = (m.v == 0).astype(float).shift(1).rolling(96, min_periods=96).mean()
    contiguous = (m.index.to_series().diff(96) == 96 * bar).to_numpy()
    settle = ft.f[(ft.index.hour % int(product.get("interval_h", 8) or 8) == 0)] / 100
    x = {"t": m.index.as_unit("s").asi8, "o": m.o.to_numpy(float), "h": m.h.to_numpy(float), "l": m.l.to_numpy(float), "c": m.c.to_numpy(float),
         "oi_ok": (now_oi.now.notna() & now_oi.before.notna()).to_numpy(), "oi_up": (now_oi.now > now_oi.before).to_numpy(),
         "f_ok": (now_f.f.notna() & now_f.p80.notna()).to_numpy(), "f_short": ((now_f.f > 0) | (now_f.f >= now_f.p80)).to_numpy(),
         "f_long": ((now_f.f < 0) | (now_f.f <= now_f.p20)).to_numpy(),
         "liquid": ((turnover >= 100_000) & (empty <= 0.20)).to_numpy() & contiguous,
         "slip": np.maximum(2.0, 100 * np.sqrt(ORDER_USD / (turnover / 24).clip(lower=1))).to_numpy() / 1e4,
         "hh": m.h.shift(1).rolling(20, min_periods=20).max().to_numpy(), "ll": m.l.shift(1).rolling(20, min_periods=20).min().to_numpy(),
         "ft": settle.index.as_unit("s").asi8, "fr": settle.to_numpy(float)}
    x["eligible"] = x["liquid"] & x["oi_ok"] & x["f_ok"]
    return x


def signals(x: dict, side: int) -> dict[str, np.ndarray]:
    with np.errstate(invalid="ignore"):
        price = (x["h"] > x["hh"]) & (x["c"] < x["hh"]) if side < 0 else (x["l"] < x["ll"]) & (x["c"] > x["ll"])
    price = price & x["eligible"]
    price[:30] = False
    fund = x["f_short"] if side < 0 else x["f_long"]
    return {"P": np.flatnonzero(price), "P+OI": np.flatnonzero(price & x["oi_up"]), "P+funding": np.flatnonzero(price & fund), "P+OI+funding": np.flatnonzero(price & x["oi_up"] & fund)}


def walk(x: dict, k: int, side: int, entry: float, stop: float, rr: float) -> tuple[int, float, bool]:
    """(exit bar, price, resting-target fill). Stop first in a shared candle; no target in the entry candle."""
    h, low, n = x["h"], x["l"], len(x["c"])
    target = entry + side * rr * abs(entry - stop)
    end = min(n, k + HORIZON)
    size = 64
    a = k
    while a < end:
        z = min(end, a + size)
        s = (h[a:z] >= stop) if side < 0 else (low[a:z] <= stop)
        t = (low[a:z] <= target) if side < 0 else (h[a:z] >= target)
        if a == k:
            t = t.copy()
            t[0] = False
        i = int(s.argmax()) if s.any() else None
        j = int(t.argmax()) if t.any() else None
        if i is not None and (j is None or i <= j):
            q = a + i
            return q, stop if q == k else (max(stop, x["o"][q]) if side < 0 else min(stop, x["o"][q])), False
        if j is not None:
            return a + j, target, True
        a, size = z, size * 4
    return end - 1, float(x["c"][end - 1]), False


def net_of(x: dict, k: int, q: int, side: int, entry: float, price: float, limit_exit: bool, slip: float) -> tuple[float, float, float]:
    gross = side * (price - entry) / entry
    cost = TAKER + slip + ((MAKER * price / entry) if limit_exit else (TAKER + slip) * price / entry)
    a, z = np.searchsorted(x["ft"], [x["t"][k], x["t"][q]], side="right")
    funding = side * float(x["fr"][a:z].sum())
    return gross, cost, gross - cost - funding


def trades_for(x: dict, idx: np.ndarray, side: int, rr: float, rng: np.random.Generator) -> list[tuple]:
    o, h, low, c = x["o"], x["h"], x["l"], x["c"]
    eligible = np.flatnonzero(x["eligible"])
    out, busy = [], -1
    for i in idx:
        k = i + 1
        if i < busy or k >= len(c) or x["t"][k] - x["t"][i] != 900:
            continue
        level = low[i] if side < 0 else h[i]
        if (low[k] > level) if side < 0 else (h[k] < level):
            continue                                                       # not triggered in the following candle: expired
        entry = min(o[k], level) if side < 0 else max(o[k], level)
        stop = h[i] * 1.0005 if side < 0 else low[i] * 0.9995
        risk = (stop - entry) * -side
        if risk <= 0:
            continue
        q, price, limit_exit = walk(x, k, side, entry, stop, rr)
        slip = x["slip"][i]
        gross, cost, net = net_of(x, k, q, side, entry, price, limit_exit, slip)
        mfe = max(0.0, side * ((low[k + 1:q + 1].min() if side < 0 else h[k + 1:q + 1].max()) - entry) / risk) if q > k else 0.0
        mae = max(0.0, -side * ((h[k:q + 1].max() if side < 0 else low[k:q + 1].min()) - entry) / risk)
        # random benchmarks: same instrument, direction, costs; a random eligible candle within 3 days
        lo_i, hi_i = np.searchsorted(eligible, [i - 288, i + 288])
        pool = eligible[lo_i:hi_i]
        pool = pool[(pool != i) & (pool < len(c) - 1)]
        rand_path, rand_hold = [], []
        frac = risk / entry
        for j in rng.choice(pool, min(DRAWS, len(pool)), replace=False) if len(pool) else []:
            e = o[j]
            q2, p2, lim2 = walk(x, int(j), side, e, e * (1 - side * frac), rr)
            rand_path.append(net_of(x, int(j), q2, side, e, p2, lim2, slip)[2])
            q3 = min(len(c) - 1, int(j) + (q - k))
            rand_hold.append(net_of(x, int(j), q3, side, e, c[q3], False, slip)[2])
        out.append((int(x["t"][k]), gross, cost, net, frac, cost / frac, mfe, min(mae, 50.0), (q - k + 1) * 0.25,
                    float(np.mean(rand_path)) if rand_path else np.nan, float(np.mean(rand_hold)) if rand_hold else np.nan, q == k))
        busy = q
    return out


COLUMNS = ["t", "gross", "cost", "net", "risk", "cost_r", "mfe_r", "mae_r", "hours", "rand_path", "rand_hold", "same_bar"]


def day_interval(t: np.ndarray, v: np.ndarray) -> tuple[float, float]:
    d = pd.DataFrame({"d": t // 86400, "v": v}).dropna()
    g = d.groupby("d").v.agg(["sum", "count"]).to_numpy()
    if len(g) < 10:
        return np.nan, np.nan
    pick = np.random.default_rng(7).integers(0, len(g), (2000, len(g)))
    m = g[pick, 0].sum(axis=1) / g[pick, 1].sum(axis=1)
    return float(np.percentile(m, 5)), float(np.percentile(m, 95))


def stats(d: pd.DataFrame) -> dict:
    if not len(d):
        return {"trades": 0}
    net = d.net.to_numpy()
    gain, loss = net[net > 0].sum(), -net[net < 0].sum()
    daily = d.groupby(d.t // 86400).net.sum()
    daily = daily.reindex(range(int(daily.index.min()), int(daily.index.max()) + 1), fill_value=0.0)
    down = np.sqrt((np.minimum(daily, 0) ** 2).mean())
    curve = np.cumsum(d.sort_values("t").net.to_numpy() * 100)
    lo, hi = day_interval(d.t.to_numpy(), net)
    out = {"trades": len(d), "win %": round(float((net > 0).mean() * 100), 1), "gross bps": round(float(d.gross.mean() * 1e4), 2), "net bps": round(float(net.mean() * 1e4), 2),
           "net 90% CI": f"{lo * 1e4:.1f} to {hi * 1e4:.1f}", "PF": round(float(gain / loss), 2) if loss else None,
           "Sharpe": round(float(daily.mean() / daily.std() * np.sqrt(365)), 2) if daily.std() else None,
           "Sortino": round(float(daily.mean() / down * np.sqrt(365)), 2) if down else None,
           "max DD (% of one position)": round(float((np.maximum.accumulate(np.maximum(curve, 0)) - curve).max()), 0),
           "MFE R (median)": round(float(d.mfe_r.median()), 2), "MAE R (median)": round(float(d.mae_r.median()), 2), "cost/R (median)": round(float(d.cost_r.median()), 2),
           "stop bps (median)": round(float(d.risk.median() * 1e4), 0), "hours (median)": round(float(d.hours.median()), 2), "exit in entry candle %": round(float(d.same_bar.mean() * 100), 1)}
    for name, col in (("vs random, same stop/target", "rand_path"), ("vs random, same holding", "rand_hold")):
        diff = (d.net - d[col]).to_numpy()
        a, b = day_interval(d.t.to_numpy(), diff)
        out[name] = f"{np.nanmean(diff) * 1e4:+.2f} ({a * 1e4:.1f} to {b * 1e4:.1f})"
        out[f"_{col}_low"] = a
    out["_low"] = lo
    return out


def robustness(d: pd.DataFrame) -> dict:
    total = d.net.sum()
    by = d.groupby("symbol").net.agg(["sum", "count"])
    big = by[by["count"] >= 10]
    top = by["sum"].max()
    return {"instruments traded": len(by), "with 10+ trades": len(big), "of them positive %": round(float((big["sum"] > 0).mean() * 100), 1) if len(big) else None,
            "net without 3 best trades, bps": round(float(np.sort(d.net.to_numpy())[:-3].mean() * 1e4), 2) if len(d) > 3 else None,
            "largest instrument share of profit %": round(float(top / total * 100), 1) if total > 0 else "— (total is negative)",
            "months positive": f"{int((d.groupby(d.t // (86400 * 30)).net.sum() > 0).sum())} of {d.t.floordiv(86400 * 30).nunique()}"}


def md(rows: list[dict]) -> str:
    cols = [k for k in dict.fromkeys(k for r in rows for k in r) if not k.startswith("_")]
    return "\n".join(["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)] + ["| " + " | ".join(str(r.get(c, "—")) for c in cols) + " |" for r in rows])


def products() -> dict:
    return json.loads((ROOT / "reports" / "epes" / "config_products.json").read_text())


def audit() -> None:
    rows = []
    for sym, p in sorted(products().items()):
        oi, m, f = (series(sym, n, END) for n in ("oi_1h", "15m", "funding_1h"))
        if oi is None or m is None or f is None:
            rows.append({"symbol": sym, "usable": False})
            continue
        q = oi.c.astype(float)
        step = q.index.to_series().diff()
        ratio = q / q.shift(1)
        x = load(sym, p, END)
        rows.append({"symbol": sym, "usable": x is not None, "delisted": bool(p.get("expired")), "oi_hours": len(q),
                     "oi_coverage_pct": round(100 * len(q) / ((q.index[-1] - q.index[0]) / pd.Timedelta("1h") + 1), 2), "oi_gaps": int((step > pd.Timedelta("1h")).sum()),
                     "oi_off_hour": int((q.index != q.index.floor("1h")).sum()), "oi_zero_or_missing": int(((q <= 0) | q.isna()).sum()),
                     "oi_jumps_over_5x": int(((ratio > 5) | (ratio < 0.2)).sum()), "oi_unchanged_pct": round(float((q.diff() == 0).mean() * 100), 1),
                     "oi_median_usd": round(float((q * m.c.resample("1h").last().reindex(q.index)).median())),
                     "funding_hours": len(f), "bars_eligible_pct": round(float(x["eligible"].mean() * 100), 1) if x is not None else 0.0})
    d = pd.DataFrame(rows)
    d.to_csv(OUT / "data_audit.csv", index=False)
    u = d[d.usable]
    text = ["# Data audit (data before 2026-03-19 only)", "", f"- Contracts listed: {len(d)}; with all three series and 200+ candles: {len(u)}; delisted among them: {int(u.delisted.sum())}.",
            f"- Contracts with at least one eligible candle: {int((u.bars_eligible_pct > 0).sum())}; median share of candles eligible: {u.bars_eligible_pct.median():.1f}%.",
            f"- OI rows: {int(u.oi_hours.sum()):,}. Median coverage {u.oi_coverage_pct.median():.2f}%; contracts below 99%: {int((u.oi_coverage_pct < 99).sum())}. Off-hour stamps: {int(u.oi_off_hour.sum())}.",
            f"- OI zero or missing: {int(u.oi_zero_or_missing.sum()):,}. Hourly moves over 5x: {int(u.oi_jumps_over_5x.sum()):,} across {int((u.oi_jumps_over_5x > 0).sum())} contracts (excluded).",
            f"- Median share of hours with unchanged OI: {u.oi_unchanged_pct.median():.1f}% (not excluded). Contracts with median OI under $100,000: {int((u.oi_median_usd < 100_000).sum())}.",
            "- Units: OI is in coins (checked earlier against Delta's ticker for BTC, SOL and EVAA); funding is percent per interval.",
            "- The latest completed hourly OI includes the rejection candle only when that candle closes on the hour; otherwise it predates part or all of the breakout. This limits what 'OI expanded during the breakout' can mean.",
            "- Per contract: `data_audit.csv`.", ""]
    (OUT / "data_audit.md").write_text("\n".join(text))
    print("\n".join(text))


def check() -> None:
    """Look-ahead check: signals up to a moment must not change when everything after it is removed."""
    p, bad, seen = products(), 0, 0
    for sym in ("BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "DOGEUSD", "EVAAUSD"):
        full = load(sym, p[sym], VAL) if sym in p else None
        if full is None:
            continue
        for side in (1, -1):
            all_p = signals(full, side)["P+OI+funding"]
            for i in all_p[:: max(1, len(all_p) // 8)][:8]:
                cut = load(sym, p[sym], pd.Timestamp(int(full["t"][i]) + 900, unit="s", tz="UTC"))
                seen += 1
                bad += cut is None or i not in signals(cut, side)["P+OI+funding"]
    print(f"look-ahead check: {seen} signals re-computed on truncated data, {bad} differ")


def run(split: str) -> None:
    lo, hi = SPLITS[split]
    prods = products()
    got: dict = {}
    for n, (sym, p) in enumerate(sorted(prods.items())):
        x = load(sym, p, hi)                                              # nothing after the split end is read
        if x is None:
            continue
        first = int(np.searchsorted(x["t"], int(lo.timestamp())))
        for side, name in ((-1, "short"), (1, "long")):
            for variant, idx in signals(x, side).items():
                idx = idx[idx >= first]
                for rr in (2, 3):
                    rng = np.random.default_rng([n, side + 2, rr])
                    got.setdefault((name, variant, rr), []).extend((sym, *row) for row in trades_for(x, idx, side, rr, rng))
        if n % 40 == 0:
            print(split, "contract", n, flush=True)
    lines = [f"# Failed breakout: {split} ({lo.date()} to {(hi - pd.Timedelta('1D')).date()})", "", "Research only. Decision support, not investment advice. **All results are hypothetical.** No order, nothing deployed.",
             "Rules: `preregistration.md`. Net is per trade at a fixed position size (1 bp = 0.01%). Drawdown is on summed per-trade returns of one position size; it is NOT an account return.", ""]
    summary = []
    for side in ("short", "long"):
        for rr in (2, 3):
            rows, extra = [], []
            for variant in VARIANTS:
                d = pd.DataFrame(got.get((side, variant, rr), []), columns=["symbol", *COLUMNS])
                d.to_csv(WORK / f"{split}_{side}_{variant.replace('+', '_')}_{rr}R.csv.gz", index=False)
                s = stats(d)
                rows.append({"variant": variant} | s)
                extra.append({"variant": variant} | (robustness(d) if len(d) else {}))
                summary.append({"side": side, "target": f"{rr}R", "variant": variant} | s | (robustness(d) if len(d) else {}))
                print(split, side, rr, variant, {k: v for k, v in s.items() if not k.startswith("_")}, flush=True)
            lines += [f"## {side.capitalize()}, {rr}R", "", md(rows), "", "Contribution and stability:", "", md(extra), ""]
            if side == "short" and rr == 2 or True:
                full = pd.DataFrame(got.get((side, "P+OI+funding", rr), []), columns=["symbol", *COLUMNS])
                if len(full):
                    by = full.groupby("symbol").net.agg(["sum", "count"]).sort_values("sum")
                    fmt = lambda t: "; ".join(f"{s} {v['sum'] * 100:+.1f}% ({int(v['count'])})" for s, v in t.iterrows())
                    lines += [f"Complete strategy by instrument (summed % of one position, trades). Best five: {fmt(by.tail(5)[::-1])}. Worst five: {fmt(by.head(5))}.", ""]
    (OUT / f"{split}.md").write_text("\n".join(lines))
    (WORK / f"{split}_summary.json").write_text(json.dumps(summary, default=float))


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    what = sys.argv[1]
    {"audit": audit, "check": check}.get(what, lambda: run(what))()
