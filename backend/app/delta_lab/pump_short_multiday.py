"""Multi-day pump short on Delta perps. Research only: nothing here can place an order.
Design: reports/2026-11-30-pump-short-multiday-preregistration.md (written before the first run).

    PYTHONPATH=. python -m app.delta_lab.pump_short_multiday --store /tmp/market_store/delta --products products.json --out ../reports/pump_short_multiday.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from . import confirmation_lab as cl
from . import liquidity_sweep as ls

END = pd.Timestamp("2026-11-26", tz="UTC")
EQUITY, RISK, MAX_OPEN, MAX_TOTAL_RISK = 10_000.0, 0.005, 3, 0.015
TAKER, MAKER = 0.0005 * 1.18, 0.0002 * 1.18
FIX = {"volume": False, "c4": False}     # corrections of 30 Nov; with both off the first run is reproduced
SETS = (("C1",), ("C2",), ("C1", "C3"), ("C2", "C3"), ("C1", "C2", "C3"), ("C1", "C3", "C4"), ("C2", "C3", "C4"), ("C1", "C2", "C3", "C4"))
BUFFERS, EXITS = (1.05, 1.10), ("a", "b", "c")


def load(store: Path, symbol: str, end: pd.Timestamp) -> pd.DataFrame | None:
    f = store / symbol / "15m.csv.gz"
    if not f.exists():
        return None
    d = pd.read_csv(f)
    d["t"] = pd.to_datetime(d.t, utc=True, format="ISO8601")
    d = d.drop_duplicates("t").set_index("t").sort_index()[["o", "h", "l", "c", "v"]].astype(float)
    d = d[d.index < min(end, END)]
    if (d.v > 0).any():
        d = d[: d.index[d.v > 0][-1]]                    # a delisted contract keeps printing flat, empty bars
    r = d.resample("1h", label="left", closed="left")
    h = pd.DataFrame({"o": r.o.first(), "h": r.h.max(), "l": r.l.min(), "c": r.c.last(), "v": r.v.sum(), "n": r.o.count()})
    return h[h.n == 4].drop(columns="n")


def funding(store: Path, symbol: str) -> pd.Series:
    f = store / symbol / "funding_1h.csv.gz"
    if not f.exists():
        return pd.Series(dtype=float)
    d = pd.read_csv(f)
    return pd.Series(d.c.to_numpy(float), index=pd.to_datetime(d.t, utc=True, format="ISO8601")).sort_index().dropna()


def events(h: pd.DataFrame) -> list[dict]:
    c = h.c
    back = lambda hours: c / c.reindex(c.index - pd.Timedelta(hours=hours)).to_numpy() - 1
    g24, g72 = back(24), back(72)
    out, last = [], None
    for t in h.index[((g24 >= 1) | (g72 >= 1)).to_numpy()]:
        if last is not None and t - last < pd.Timedelta("7D"):
            continue
        last = t
        peak24 = float(np.nanmax(g24[t:t + pd.Timedelta("72h")].to_numpy())) if len(g24[t:t + pd.Timedelta("72h")]) else np.nan
        base = c.asof(t - pd.Timedelta("24h"))
        out.append({"t": t, "i": h.index.get_loc(t), "gain24": float(g24[t]), "peak_gain24": peak24, "kind": "24h" if g24[t] >= 1 else "3-day", "base": float(base)})
    return out


def pivot(x: np.ndarray, j: int, side: int, k: int) -> bool:
    if j - k < 0 or j + k >= len(x):
        return False
    w = x[j - k:j + k + 1]
    return x[j] == (w.max() if side > 0 else w.min())


def states(h: pd.DataFrame, ev: dict, fund: pd.Series, interval_h: float) -> list[dict]:
    """Per bar from the trigger: which confirmations hold at its close, using bars up to it only."""
    o, hi, lo, c, v = (h[k].to_numpy() for k in "ohlcv")
    s = h.index.searchsorted(ev["t"] - pd.Timedelta("24h"))
    out = []
    for i in range(ev["i"], min(ev["i"] + 169, len(h))):
        w = slice(s, i + 1)
        pk = s + int(np.argmax(hi[w]))
        mv = s + int(np.argmax(v[w]))
        mid = (hi[mv] + lo[mv]) / 2
        six = pd.Series(v[w]).rolling(6, min_periods=1).sum().to_numpy()
        low = None
        bounce_low = None
        for j in range(pk + 1, i - 1):                     # pivots confirmed by bar i
            if j + 2 > i:
                break
            if pivot(lo, j, -1, 2):
                low = lo[j]
            elif low is not None and pivot(hi, j, 1, 2) and hi[j] < hi[pk]:
                bounce_low = low
        c2 = bounce_low is not None and c[i] < bounce_low
        # the series is keyed by hour START: at the close of bar i (index + 1h) the latest finished funding hour is the one starting at index
        rate = fund.asof(h.index[i] if FIX["c4"] else h.index[i] + pd.Timedelta("1h")) if len(fund) else np.nan
        out.append({"i": i, "new_high": pk == i, "peak": hi[pk], "mid": mid, "bounce_low": bounce_low,
                    "C1": bool(c[i] < mid), "C2": bool(c2), "C3": bool(six[-1] < 0.5 * six.max()),
                    "C4": bool(pd.isna(rate) or rate * (8 / interval_h) >= -0.1)})
    return out


def slip(order_usd: float, bar_usd: float, floor: float) -> float:
    return max(floor, 100 * math.sqrt(order_usd / bar_usd) if bar_usd > 0 else floor * 3) / 1e4


def trade(h: pd.DataFrame, ev: dict, entry_i: int, st: dict, conf: tuple, buffer: float, ex: str, fund: pd.Series, interval_h: float, mm: float, bars4: dict) -> dict | None:
    """One short from the open after bar `entry_i`. Returns None when the stop is too far (or no next bar)."""
    o, hi, lo, c, v = bars4["o"], bars4["h"], bars4["l"], bars4["c"], bars4["v"]
    t = h.index
    j0 = entry_i + 1
    if j0 >= len(h):
        return None
    floor = lambda j: 30.0 if t[j] - ev["t"] <= pd.Timedelta("6h") else 10.0
    peak = st["peak"]
    stop = peak * buffer
    leg1 = o[j0]
    if stop <= leg1 or stop > leg1 * 1.6:
        return None
    third = EQUITY * RISK / (stop - leg1) / 3                  # units per leg
    fills, fees, cash = [], 0.0, 0.0
    slipped = 0.0                                                # recording only                            # cash: proceeds of sells minus cost of buys

    def sell(price: float, maker: bool, j: int) -> None:
        nonlocal fees, cash, slipped
        px = price if maker else price * (1 - slip(third * price, v[j] * price, floor(j)))
        slipped += third * (price - px)
        fills.append(px)
        cash += third * px
        fees += third * px * (MAKER if maker else TAKER)

    sell(leg1, False, j0)
    qty = third
    level2 = st["bounce_low"] if "C2" in conf and st["bounce_low"] else st["mid"]
    leg2 = leg3 = False
    funding_pnl, paid_hours, held_hours = 0.0, 0, 0
    half = False
    reason, exit_j, exit_px, max_high = None, None, None, leg1
    base = ev["base"]
    last_j = min(len(h), j0 + (168 if ex == "c" else 720))
    lows4 = bars4["pivot4"]                                     # (known_at_index, price) of lower 4h pivot highs
    pivots = iter([p for p in lows4 if p[0] > j0])
    nxt = next(pivots, None)
    for j in range(j0, last_j):
        while nxt is not None and nxt[0] <= j:
            if ex != "c" and nxt[1] > c[j - 1]:
                stop = min(stop, nxt[1])
            nxt = next(pivots, None)
        max_high = max(max_high, hi[j])
        if hi[j] >= stop:
            reason, exit_j, exit_px = "stop", j, max(stop, o[j]) * (1 + slip(qty * stop, v[j] * stop, floor(j)))
            slipped += qty * (exit_px - max(stop, o[j]))
            fees += qty * exit_px * TAKER
            break
        if not leg2 and j - j0 < 24 and level2 > leg1 and hi[j] >= level2 and level2 < stop:
            sell(level2, True, j)
            leg2, qty = True, qty + third
        if not leg3 and 2 < j - j0 <= 48 and pivot(hi[:j], j - 3, 1, 2) and hi[j - 3] < peak:
            sell(o[j], False, j)
            leg3, qty = True, qty + third
        avg = float(np.mean(fills))
        if ex == "a" and not half and lo[j] <= avg * 0.7:
            px = min(avg * 0.7, o[j])
            cash -= qty / 2 * px
            fees += qty / 2 * px * MAKER
            qty, half = qty / 2, True
        if ex == "b" and lo[j] <= base:
            reason, exit_j, exit_px = "target", j, min(base, o[j])
            fees += qty * exit_px * MAKER
            break
        end = t[j] + pd.Timedelta("1h")
        held_hours += 1
        if end.hour % int(interval_h) == 0:                    # a settlement: a short receives a positive rate
            rate = fund.get(t[j], np.nan) if len(fund) else np.nan
            if pd.isna(rate):
                rate = -0.1 * interval_h / 8
            funding_pnl += qty * c[j] * rate / 100
            paid_hours += rate < 0
    if reason is None:
        exit_j = last_j - 1
        delisted = bars4["delisted"] and exit_j == len(h) - 1
        reason = "delisted" if delisted else ("time" if last_j == j0 + (168 if ex == "c" else 720) else "data end")
        exit_px = c[exit_j] * (1 + slip(qty * c[exit_j], v[exit_j] * c[exit_j], floor(exit_j)))
        slipped += qty * (exit_px - c[exit_j])
        fees += qty * exit_px * TAKER
    cash -= qty * exit_px
    notional = sum(third * p for p in fills)
    pnl = cash - fees + funding_pnl
    avg = float(np.mean(fills))
    peak_after = float(hi[j0:exit_j + 1].max())
    liq = avg * (1 + 1 / (1 / (1 + mm)) - mm)                  # isolated margin of notional x (1 + mm)
    if peak_after >= liq:
        pnl, reason = -notional * (1 + mm), "liquidated"
    return {"entry_t": str(t[j0]), "exit_t": str(t[exit_j]), "j0": j0, "entry": avg, "exit": float(exit_px), "stop": float(peak * buffer), "legs": len(fills), "reason": reason,
            "net_pct": pnl / notional * 100, "net_usd": pnl, "r": pnl / (EQUITY * RISK), "notional": notional, "leverage": notional / EQUITY, "funding_pct": funding_pnl / notional * 100,
            "funding_paid_share": paid_hours, "peak_after": peak_after, "mm": mm, "slip_pct": slipped / notional * 100, "fees_pct": fees / notional * 100}


def prepare(h: pd.DataFrame, delisted: bool, cv: float = 1.0) -> dict:
    r = h.resample("4h", label="left", closed="left")
    f4 = pd.DataFrame({"h": r.h.max()}).dropna()
    x = f4.h.to_numpy()
    lower, prev = [], None
    for j in range(1, len(x) - 1):
        if x[j] >= x[j - 1] and x[j] >= x[j + 1]:
            if prev is not None and x[j] < prev:
                known = h.index.searchsorted(f4.index[j + 1] + pd.Timedelta("4h"))      # after the bar on the right has closed
                lower.append((int(known), float(x[j])))
            prev = x[j]
    return {**{k: h[k].to_numpy() for k in "ohlc"}, "v": h.v.to_numpy() * (cv if FIX["volume"] else 1.0), "pivot4": lower, "delisted": delisted}   # candle volume is in contracts


def stats(trades: list[dict]) -> dict:
    if not trades:
        return {"n": 0, "mean": None}
    x = np.array([t["net_pct"] for t in trades])
    return {"n": len(x), "mean": round(float(x.mean()), 2), "median": round(float(np.median(x)), 2), "win": round(float((x > 0).mean()) * 100, 1),
            "worst": round(float(x.min()), 1), "sr": float(x.mean() / x.std()) if len(x) > 1 and x.std() > 0 else 0.0,
            "no_top3": round(float(np.sort(x)[:-3].mean()), 2) if len(x) > 3 else None}


def limit_book(trades: list[dict]) -> list[dict]:
    """At most MAX_OPEN positions and MAX_TOTAL_RISK of risk at once, taken in entry order."""
    kept, open_ = [], []
    for t in sorted(trades, key=lambda q: q["entry_t"]):
        open_ = [q for q in open_ if q["exit_t"] > t["entry_t"]]
        if len(open_) < MAX_OPEN and (len(open_) + 1) * RISK <= MAX_TOTAL_RISK + 1e-12:
            kept.append(t)
            open_.append(t)
    return kept


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", required=True)
    ap.add_argument("--products", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fix-volume", action="store_true")
    ap.add_argument("--fix-c4", action="store_true")
    a = ap.parse_args()
    FIX.update(volume=a.fix_volume, c4=a.fix_c4)
    store = Path(a.store)
    products = json.loads(Path(a.products).read_text())
    coins, all_events = {}, []
    for sym, p in sorted(products.items()):
        end = pd.Timestamp(p["settlement"]) if p.get("settlement") else END
        h = load(store, sym, end)
        if h is None or len(h) < 100:
            continue
        evs = events(h)
        if not evs:
            continue
        fund = funding(store, sym)
        interval, mm = p["interval_h"], p["mm"]
        prep = prepare(h, p["expired"], p["cv"])
        for ev in evs:
            ev.update(symbol=sym, delisted=p["expired"], states=states(h, ev, fund, interval))
        coins[sym] = (h, fund, interval, mm, prep)
        all_events += evs
    all_events.sort(key=lambda e: e["t"])
    n = len(all_events)
    cut1, cut2 = int(n * 0.6), int(n * 0.8)
    for k, ev in enumerate(all_events):
        ev["split"] = "train" if k < cut1 else ("val" if k < cut2 else "hold")
    print("coins with events", len(coins), "events", n, flush=True)
    rng = np.random.default_rng(7)
    versions, trades_by = [], {}
    for conf, buffer, ex in itertools.product(SETS, BUFFERS, EXITS):
        name = f"{'+'.join(conf)}|x{buffer}|{ex}"
        found, null = [], []
        for ev in all_events:
            h, fund, interval, mm, prep = coins[ev["symbol"]]
            for st in ev["states"]:
                if not st["new_high"] and all(st[k] for k in conf):
                    t = trade(h, ev, st["i"], st, conf, buffer, ex, fund, interval, mm, prep)
                    if t:
                        found.append({**t, "symbol": ev["symbol"], "split": ev["split"], "event": str(ev["t"])})
                    break
            window = [s for s in ev["states"] if s["i"] - ev["i"] <= 72]
            if ev["split"] != "hold" and window:
                for s in rng.choice(len(window), size=min(20, len(window)), replace=False):
                    t = trade(h, ev, window[s]["i"], window[s], conf, buffer, ex, fund, interval, mm, prep)
                    if t:
                        null.append(t)
        kept = limit_book(found)
        row = {"version": name, **{p: stats([t for t in kept if t["split"] == p]) for p in ("train", "val", "hold")}, "all": stats(kept),
               "signals_before_limits": len(found), "null_tv": stats(null)}
        tv = [t for t in kept if t["split"] != "hold"]
        row["tv"] = stats(tv)
        total = sum(t["net_usd"] for t in kept)
        by_coin: dict = {}
        for t in kept:
            by_coin[t["symbol"]] = by_coin.get(t["symbol"], 0) + t["net_usd"]
        row["top_coin_share"] = round(max(by_coin.values()) / total, 2) if total > 0 and by_coin else None
        row["total_usd"] = round(total, 1)
        row["funding_pct_mean"] = round(float(np.mean([t["funding_pct"] for t in kept])), 3) if kept else None
        row["forced_delisting"] = sum(t["reason"] == "delisted" for t in kept)
        row["data_end"] = sum(t["reason"] == "data end" for t in kept)
        row["liquidated"] = sum(t["reason"] == "liquidated" for t in kept)
        row["mean_leverage"] = round(float(np.mean([t["leverage"] for t in kept])), 3) if kept else None
        row["shorts_paid_funding_share"] = round(float(np.mean([t["funding_pct"] < 0 for t in kept])), 2) if kept else None
        curve = np.cumsum([t["net_usd"] for t in sorted(kept, key=lambda q: q["exit_t"])]) if kept else np.zeros(1)
        row["max_drawdown_usd"] = round(float((np.maximum.accumulate(np.r_[0, curve])[1:] - curve).max()), 2)
        row["slip_pct_mean"] = round(float(np.mean([t["slip_pct"] for t in kept])), 4) if kept else None
        row["fees_pct_mean"] = round(float(np.mean([t["fees_pct"] for t in kept])), 4) if kept else None
        row["slip_usd"] = round(float(sum(t["slip_pct"] / 100 * t["notional"] for t in kept)), 2)
        versions.append(row)
        trades_by[name] = kept
        print(name, row["train"].get("n"), row["train"]["mean"], row["val"].get("n"), row["val"]["mean"], flush=True)
    trials = np.array([r["train"].get("sr", 0.0) for r in versions])
    for r in versions:
        r["dsr"] = round(ls.dsr(r["train"].get("sr", 0.0), r["train"]["n"], trials), 3) if r["train"]["n"] > 2 else None
        enough = r["train"]["n"] >= 40 and r["val"]["n"] >= 15 and r["hold"]["n"] >= 15
        positive = all((r[p]["mean"] or -1) > 0 for p in ("train", "val", "hold"))
        r["enough_events"] = enough
        r["beats_null"] = bool(r["tv"]["n"] and r["null_tv"]["n"] and r["tv"]["mean"] > r["null_tv"]["mean"])
        r["passes"] = bool(enough and positive and r["beats_null"] and (r["all"].get("no_top3") or -1) > 0 and r["top_coin_share"] is not None and r["top_coin_share"] <= 0.30 and (r["dsr"] or 0) > 0.95)
    worst: dict = {}
    for name, ts_ in trades_by.items():
        for t in ts_:
            key = (t["symbol"], t["event"])
            if key not in worst or t["net_pct"] < worst[key]["net_pct"]:
                worst[key] = {**t, "version": name}
    squeeze = sorted(worst.values(), key=lambda t: t["net_pct"])[:15]
    for t in squeeze:
        move = t["peak_after"] / t["entry"] - 1
        t["adverse_pct"] = round(move * 100, 1)
        t["at_leverage"] = {str(L): ("liquidated, margin lost" if move >= 1 / L - t["mm"] else f"{-move * L * 100:.0f}% of margin at the worst point") for L in (5, 10, 25)}
    buckets: dict = {}
    for ev in all_events:
        g = ev["peak_gain24"]
        b = "3-day only (never +100% in 24h)" if not g >= 1 else ("+100-200%" if g < 2 else ("+200-400%" if g < 4 else "+400% or more"))
        buckets[b] = buckets.get(b, 0) + 1
    out = {"events": n, "coins": len(coins), "delisted_coins_with_events": len({e["symbol"] for e in all_events if e["delisted"]}), "buckets": buckets,
           "split_events": {"train": cut1, "val": cut2 - cut1, "hold": n - cut2}, "split_dates": [str(all_events[cut1]["t"]), str(all_events[cut2]["t"])] if n > 4 else [],
           "event_list": [{"symbol": e["symbol"], "t": str(e["t"]), "kind": e["kind"], "peak_gain24": round(e["peak_gain24"], 2), "split": e["split"], "delisted": e["delisted"]} for e in all_events],
           "passes": [r["version"] for r in versions if r["passes"]], "versions": versions, "squeeze": squeeze}
    Path(a.out).write_text(json.dumps(out, default=str, indent=1))
    print(json.dumps({k: out[k] for k in ("events", "coins", "delisted_coins_with_events", "buckets", "split_events", "passes")}), flush=True)


if __name__ == "__main__":
    main()
