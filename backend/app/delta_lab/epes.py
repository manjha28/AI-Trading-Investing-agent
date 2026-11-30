"""Extreme Pump Exhaustion Short. Research only: nothing here can place an order.
Design: reports/epes/preregistration.md (+ Amendment v2) and pre_run_clarification_2/3.md, all written before this code.

    PYTHONPATH=. python -m app.delta_lab.epes --stage check|train_val|holdout --work <dir>
"""
from __future__ import annotations

import argparse
import json
import math
import pickle
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd


STORE = Path("/tmp/market_store/delta")
END = pd.Timestamp("2026-11-26", tz="UTC")
START = pd.Timestamp("2024-12-01", tz="UTC")
DEFS, TFS, SCORES = ("P1", "P2", "P3", "P4", "P5"), {"15m": 15, "30m": 30, "1h": 60}, ("A", "B")
EXITS = ("X1", "X2", "X3", "X4", "X5", "X6", "X7")
EQUITY, RISK_SIZE, TAKER = 10_000.0, 0.005, 0.0005 * 1.18
H = pd.Timedelta("1h")


# ───────────── data ─────────────
def products(work: Path) -> dict:
    f = work / "products.json"
    if f.exists():
        return json.loads(f.read_text())
    out = {}
    for state in ("live", "expired"):
        url = f"https://api.india.delta.exchange/v2/products?contract_types=perpetual_futures&page_size=1000&states={state}"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research-reader/1.0"}), timeout=60) as r:
            for p in json.load(r)["result"]:
                if p["symbol"].endswith("USD") and (p.get("quoting_asset") or {}).get("symbol") == "USD":
                    out[p["symbol"]] = {"expired": state == "expired", "settlement": p.get("settlement_time"), "cv": float(p["contract_value"]),
                                        "interval_h": (p.get("product_specs") or {}).get("rate_exchange_interval", 28800) / 3600}
    f.write_text(json.dumps(out))
    return out


def read(symbol: str, name: str) -> pd.DataFrame | None:
    f = STORE / symbol / f"{name}.csv.gz"
    if not f.exists():
        return None
    d = pd.read_csv(f)
    d["t"] = pd.to_datetime(d["t"], utc=True, format="ISO8601")
    return d.drop_duplicates("t").set_index("t").sort_index()


def resample(m15: pd.DataFrame, minutes: int) -> pd.DataFrame:
    if minutes == 15:
        return m15
    r = m15.resample(f"{minutes}min", label="left", closed="left")
    d = pd.DataFrame({"o": r.o.first(), "h": r.h.max(), "l": r.l.min(), "c": r.c.last(), "v": r.v.sum(), "n": r.o.count()})
    return d[d.n == minutes // 15].drop(columns="n")


def load(symbol: str, p: dict) -> dict | None:
    m15 = read(symbol, "15m")
    if m15 is None:
        return None
    end = min(pd.Timestamp(p["settlement"]), END) if p["settlement"] else END
    m15 = m15[["o", "h", "l", "c", "v"]].astype(float)
    m15 = m15[(m15.index >= START) & (m15.index < end)]
    if not (m15.v > 0).any():
        return None
    m15 = m15[: m15.index[m15.v > 0][-1]]
    if len(m15) < 400:
        return None
    fund, oi = read(symbol, "funding_1h"), read(symbol, "oi_1h")
    interval = p["interval_h"]
    # values are keyed by the time they are KNOWN (end of their hour)
    f8 = pd.Series(dtype=float) if fund is None else pd.Series(fund.c.to_numpy(float) * 8 / interval, index=fund.index + H).dropna()
    q = pd.Series(dtype=float) if oi is None else pd.Series(oi.c.to_numpy(float), index=oi.index + H)
    q = q[q > 0]
    h1 = resample(m15, 60)
    pct90 = f8.rolling(720, min_periods=720).quantile(0.90).shift(1)
    return {"symbol": symbol, "cv": p["cv"], "interval": interval, "expired": p["expired"], "m15": m15, "h1": h1, "f8": f8, "f90": pct90, "q": q,
            "usd1h": h1.v * p["cv"] * h1.c, "usd15": m15.v * p["cv"] * m15.c, "tf": {k: indicators(resample(m15, m)) for k, m in TFS.items()}}


def true_range(d: pd.DataFrame) -> pd.Series:
    prev = d.c.shift()
    return np.maximum(d.h - d.l, np.maximum((d.h - prev).abs(), (d.l - prev).abs()))


def indicators(d: pd.DataFrame) -> dict:
    tr = true_range(d)
    delta = d.c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    return {"t": d.index, "o": d.o.to_numpy(), "h": d.h.to_numpy(), "l": d.l.to_numpy(), "c": d.c.to_numpy(), "v": d.v.to_numpy(),
            "atr14": tr.rolling(14).mean().to_numpy(), "atr22": tr.rolling(22).mean().to_numpy(), "rsi": (100 - 100 / (1 + gain / loss.replace(0, np.nan))).to_numpy(),
            "ema20": d.c.ewm(span=20, adjust=False).mean().to_numpy(), "v20": d.v.rolling(20).mean().shift(1).to_numpy()}


# ───────────── pumps ─────────────
def detect(x: dict) -> dict:
    h = x["h1"]
    c = h.c
    ago = lambda n: c.reindex(c.index - n * H).to_numpy()
    r = {n: pd.Series(c.to_numpy() / ago(n) - 1, index=c.index) for n in (1, 3, 4, 6, 24)}
    relvol = h.v / h.v.rolling(20).mean().shift(1)
    atr = true_range(h).rolling(14).mean()
    prior_atr = atr.reindex(c.index - 24 * H).to_numpy()
    p4 = (c.to_numpy() - ago(24)) / np.where(prior_atr > 0, prior_atr, np.nan)
    p995 = r[24].rolling(720, min_periods=720).quantile(0.995).shift(1)
    cond = {"P1": (r[24] >= 0.5) & (r[4] >= 0.2) & (r[1] >= 0.1), "P2": r[3] >= 0.3, "P3": r[6] >= 0.4,
            "P4": pd.Series(p4 >= 12, index=c.index), "P5": (r[24] > p995) & (r[24] >= 0.3)}
    out = {}
    for name, m in cond.items():
        events, last = [], None
        for t in c.index[(m & (relvol >= 3)).to_numpy()]:
            T = t + H
            if last is None or T - last >= pd.Timedelta("7D"):
                events.append({"T": T, "gain24": float(r[24][t]) if not math.isnan(r[24][t]) else None})
                last = T
        out[name] = events
    return out


# ───────────── signals ─────────────
def breakdown_level(low: np.ndarray, pivot_lows: list, peak: int, lower_high: int | None) -> float | None:
    """The support whose break and retest EPES trades: the latest pivot low between the event peak and the lower high."""
    if lower_high is None:
        return None
    between = [m for m in pivot_lows if peak < m < lower_high]
    return float(low[between[-1]]) if between else None
def bar_end(t: pd.DatetimeIndex, i: int, minutes: int) -> pd.Timestamp:
    return t[i] + pd.Timedelta(minutes=minutes)


def data_ok(x: dict, now: pd.Timestamp) -> bool:
    """500k USD in 24h, no missing price bar, funding and open interest no older than 12h."""
    m = x["m15"].index
    a, b = m.searchsorted(now - 24 * H), m.searchsorted(now)
    if b - a < 96:
        return False
    if float(x["usd15"][now - 24 * H: now - pd.Timedelta("1ns")].sum()) < 500_000:            # 15m bars closed by now only
        return False
    for s in (x["f8"], x["q"]):
        k = s.index.searchsorted(now, side="right")
        if k == 0 or now - s.index[k - 1] > 12 * H:
            return False
    return True


class Event:
    """Walks one pump on one timeframe, bar by bar, using only completed bars."""

    def __init__(self, x: dict, T: pd.Timestamp, tf: str):
        self.x, self.T, self.tf, self.minutes = x, T, tf, TFS[tf]
        self.d = x["tf"][tf]
        t = self.d["t"]
        self.s = int(t.searchsorted(T - 24 * H))                                   # window start
        self.first = int(t.searchsorted(T - pd.Timedelta(minutes=self.minutes)))    # first bar closing at/after T
        self.last = int(t.searchsorted(T + 72 * H - pd.Timedelta(minutes=self.minutes), side="left"))  # entry open <= T+72h

    def walk(self):
        d, x = self.d, self.x
        h, l, c, o, v, rsi, atr, v20 = d["h"], d["l"], d["c"], d["o"], d["v"], d["rsi"], d["atr14"], d["v20"]
        t = d["t"]
        n = len(c)
        piv_h, piv_l = [], []
        fired: set = set()
        last_funding_extreme = None
        e5_watch = None
        peak = None
        for i in range(self.s, min(self.last + 1, n)):
            now = bar_end(t, i, self.minutes)
            if peak is None or h[i] > h[peak]:
                peak = i
            j = i - 2
            if j - 2 >= self.s:
                if h[j] == h[j - 2:i + 1].max():
                    if piv_h:
                        k = piv_h[-1]
                        if h[j] > h[k] and rsi[j] < rsi[k]:
                            fired.add("E1")
                        if h[j] > h[k] and v[j - 1:j + 2].sum() < v[max(k - 1, 0):k + 2].sum():
                            fired.add("E2")
                        if 0.98 * h[k] <= h[j] < h[k]:
                            e5_watch = l[j]
                    piv_h.append(j)
                if l[j] == l[j - 2:i + 1].min():
                    piv_l.append(j)
            if h[i] >= 0.98 * h[peak] and h[i] > l[i] and (h[i] - max(o[i], c[i])) / (h[i] - l[i]) >= 0.5 and v20[i] > 0 and v[i] >= 2 * v20[i]:
                fired.add("E3")
            if piv_h and piv_h[-1] < i and h[i] > h[piv_h[-1]] and c[i] < h[piv_h[-1]]:
                fired.add("E4")
            if e5_watch is not None and c[i] < e5_watch:
                fired.add("E5")
                e5_watch = None
            k = x["f8"].index.searchsorted(now, side="right")
            if k:
                rate, p90 = x["f8"].iat[k - 1], x["f90"].iat[k - 1]
                if not math.isnan(p90) and rate >= p90 and rate >= 0.05:
                    fired.add("E6")
                    last_funding_extreme = now
            lower = [p for p in piv_h if p > peak and h[p] < h[peak]]
            yield {"i": i, "now": now, "peak": peak, "lower_high": lower[-1] if lower else None, "pivots_low": piv_l, "fired": fired,
                   "funding_recent": last_funding_extreme is not None and now - last_funding_extreme <= 24 * H, "atr": atr[i]}

    def entry_state(self, st: dict, btc: pd.Series) -> dict | None:
        """The structure conditions at this signal bar, or None."""
        d = self.d
        j, peak, i = st["lower_high"], st["peak"], st["i"]
        if j is None:
            return None
        level = breakdown_level(d["l"], st["pivots_low"], peak, j)
        if level is None:
            return None
        broke = next((b for b in range(j + 1, i) if d["c"][b] < level), None)
        if broke is None or not broke < i <= broke + 12:
            return None
        if not (d["h"][i] >= 0.99 * level and d["c"][i] < level):
            return None
        return {"level": float(level), "stop": float(d["h"][j] + 0.5 * st["atr"])}

    def score(self, st: dict, btc: pd.Series) -> dict:
        x, now, fired = self.x, st["now"], st["fired"]
        groups = sum([("E1" in fired), ("E2" in fired), bool(fired & {"E3", "E4", "E5"}), ("E6" in fired)])
        mom = sum(k in fired for k in ("E1", "E2", "E3"))
        points = 20 if mom >= 2 else (10 if mom == 1 else 0)
        start = self.T - 24 * H
        q = x["q"][start:now]
        coin = usd = price_part = None
        coin_ok = False
        if len(q):
            price = x["h1"].c.copy()
            price.index = price.index + H
            u = (q * price.reindex(q.index)).dropna()
            coin = float(q.iloc[-1] / q.max() - 1)
            coin_ok = coin <= -0.10
            points += 10 if coin_ok else 0
            if len(u):
                top = u.idxmax()
                usd = float(u.iloc[-1] / u.max() - 1)
                price_part = float(math.log(price.reindex(q.index).iloc[-1] / price[top])) if top in price.index else None
                points += 10 if (coin_ok and usd <= -0.10) else 0
        points += 10                                                   # lower high is confirmed at any entry
        points += 10 if fired & {"E4", "E5"} else 0
        points += 10 if ("E6" in fired and st["funding_recent"]) else 0
        k = btc.index.searchsorted(now, side="right")
        points += 5 if k and btc.iat[k - 1] <= 0 else 0
        return {"groups": groups, "points": points, "A": float(points), "B": points * 100 / 75, "oi_coin": coin, "oi_usd": usd, "price_part_log": price_part,
                "fired": "+".join(sorted(fired))}

    def blocked(self, st: dict) -> str | None:
        d, x, i, now = self.d, self.x, st["i"], st["now"]
        if st["peak"] >= i - 5 and d["v"][i - 5:i + 1].sum() > d["v"][max(i - 11, 0):i - 5].sum():
            return "higher_high_with_volume"
        q = x["q"][now - 7 * H:now]
        price = x["h1"].c[:now - H]
        if len(q) >= 7 and len(price) >= 7 and q.iat[-1] / q.iat[-7] - 1 >= 0.05 and price.iat[-1] > price.iat[-7]:
            return "oi_expanding_with_price"
        return None


# ───────────── trade and exits ─────────────
def slippage(x: dict, T: pd.Timestamp, when: pd.Timestamp, order_usd: float) -> float:
    floor = 30.0 if when - T <= 6 * H else 10.0
    k = x["usd1h"].index.searchsorted(when, side="right")
    vol = x["usd1h"].iat[k - 1] if k else 0.0
    return max(floor, 100 * math.sqrt(order_usd / vol) if vol > 0 else floor * 3) / 1e4


def trade(ev: Event, signal_i: int, stop: float, level: float | None, exit_name: str) -> dict | None:
    d, x = ev.d, ev.x
    t, o, h, l, c = d["t"], d["o"], d["h"], d["l"], d["c"]
    j0 = signal_i + 1
    if j0 >= len(c) or t[j0] != bar_end(t, signal_i, ev.minutes):
        return None
    raw = o[j0]
    if not (raw < stop <= raw * 1.25):
        return None
    dist = stop - raw
    qty = EQUITY * RISK_SIZE / dist
    notional = qty * raw
    slip_in = slippage(x, ev.T, t[j0], notional)
    entry = raw * (1 - slip_in)
    fees, slip_cost, funding = notional * TAKER, notional * slip_in, 0.0
    cash = qty * entry
    left = qty
    best, cur_stop, pending = raw, stop, False
    half = False
    reason, exit_px, k = None, None, j0
    atr14, atr22 = d["atr14"][signal_i], d["atr22"][signal_i]
    max_bars = int(168 * 60 / ev.minutes)

    def buy(price: float, units: float, when: pd.Timestamp) -> float:
        nonlocal cash, fees, slip_cost
        s = slippage(x, ev.T, when, units * price)
        paid = price * (1 + s)
        cash -= units * paid
        fees += units * paid * TAKER
        slip_cost += units * price * s
        return paid

    end = min(j0 + max_bars, len(c))
    for k in range(j0, end):
        if pending:
            reason, exit_px = "signal", buy(o[k], left, t[k])
            break
        if o[k] >= cur_stop or h[k] >= cur_stop:
            reason, exit_px = "stop", buy(max(o[k], cur_stop), left, t[k])
            break
        target = {"X1": 2.0, "X2": 3.0, "X3": 3.0}.get(exit_name)
        if exit_name == "X3" and not half and l[k] <= raw - 1.5 * dist:
            buy(min(o[k], raw - 1.5 * dist), left / 2, t[k])
            left, half = left / 2, True
        if target and l[k] <= raw - target * dist:
            reason, exit_px = "target", buy(min(o[k], raw - target * dist), left, t[k])
            break
        best = min(best, l[k])
        if exit_name == "X4" and atr22 > 0:
            cur_stop = min(cur_stop, best + 3 * atr22)
        if exit_name == "X5" and atr14 > 0:
            cur_stop = min(cur_stop, best + 2 * atr14)
        if (exit_name == "X6" and c[k] > d["ema20"][k]) or (exit_name == "X7" and level is not None and c[k] > level):
            pending = True
        end_t = bar_end(t, k, ev.minutes)
        if end_t.minute == 0 and end_t.hour % int(x["interval"]) == 0:
            m = x["f8"].index.searchsorted(end_t, side="right")
            rate = x["f8"].iat[m - 1] * x["interval"] / 8 if m and end_t - x["f8"].index[m - 1] <= 12 * H else -0.1 * x["interval"] / 8
            funding += left * c[k] * rate / 100
    if reason is None:
        reason = "time" if end == j0 + max_bars else ("delisted" if x["expired"] else "data_end")
        k = end - 1
        exit_px = buy(c[k], left, bar_end(t, k, ev.minutes))
    pnl = cash - fees + funding
    return {"entry_t": t[j0], "exit_t": bar_end(t, k, ev.minutes), "j0": j0, "entry": float(raw), "stop": float(stop), "exit": float(exit_px), "reason": reason,
            "net_pct": pnl / notional * 100, "r": pnl / (EQUITY * RISK_SIZE), "funding_pct": funding / notional * 100, "fees_pct": fees / notional * 100,
            "slip_pct": slip_cost / notional * 100, "hold_h": (bar_end(t, k, ev.minutes) - t[j0]) / H}


def path(ev: Event, tr: dict, peak_i: int) -> dict:
    """What price did in the 7 days after entry, whatever the exit did."""
    d = ev.d
    j0 = tr["j0"]
    end = min(j0 + int(168 * 60 / ev.minutes), len(d["c"]))
    entry, stop = tr["entry"], tr["stop"]
    dist = stop - entry
    hi, lo = d["h"][j0:end], d["l"][j0:end]
    worst = int(np.argmax(hi))
    one_r = np.flatnonzero(lo <= entry - dist)
    first_r = one_r[0] if len(one_r) else len(lo)
    out = {"mae_pct": float(hi.max() / entry - 1) * 100, "mfe_pct": float(1 - lo.min() / entry) * 100, "hours_to_mae": float((d["t"][j0 + worst] - d["t"][j0]) / H),
           "full_window": bool(end - j0 == int(168 * 60 / ev.minutes))}
    for p in (10, 20, 30, 50):
        up = np.flatnonzero(hi >= entry * (1 + p / 100))
        out[f"up{p}_any"] = bool(len(up))
        out[f"up{p}_before_1r"] = bool(len(up) and up[0] <= first_r)           # same bar counts as the adverse move first
    peak = d["h"][peak_i]
    bottom = min(d["l"][peak_i:end].min(), entry)
    out["fall_gone_pct"] = float((peak - entry) / (peak - bottom) * 100) if peak > bottom else None
    stopped = np.flatnonzero(hi >= stop)
    out["stop_then_1r"] = bool(len(stopped) and (lo[stopped[0]:] <= entry - dist).any())
    return out


# ───────────── per event ─────────────
def run_event(x: dict, T: pd.Timestamp, tf: str, btc: pd.Series, rng: np.random.Generator) -> dict:
    """The EPES entry for scores A and B (first qualifying bar), and the eligible bars for each random benchmark."""
    ev = Event(x, T, tf)
    entries: dict = {}
    strict, causal, usable, strict_x7 = [], [], [], []
    window_hi = ev.d["h"][ev.s:ev.last + 1]
    if len(window_hi) == 0:
        return {"entries": {}, "bench": {}, "eligible": {}}
    final_peak = ev.s + int(np.argmax(window_hi))
    for st in ev.walk():
        i = st["i"]
        if i < ev.first or i + 1 >= len(ev.d["c"]) or math.isnan(st["atr"]) or not data_ok(x, st["now"]):
            continue
        usable.append((i,))
        nxt = ev.d["o"][i + 1]
        lows = st["pivots_low"]
        level = float(ev.d["l"][lows[-1]]) if lows else None
        lh = st["lower_high"]
        ref = ev.d["h"][lh] if lh is not None else ev.d["h"][st["peak"]]
        stop = float(ref + 0.5 * st["atr"])
        if nxt < stop <= nxt * 1.25:
            causal.append((i, stop, level, lh is not None))
            if lh is not None:
                strict.append((i, stop, level))
                support = breakdown_level(ev.d["l"], lows, st["peak"], lh)
                if support is not None and ev.d["c"][i] < support:            # EPES enters only with price below the level; so must its X7 benchmark
                    strict_x7.append((i, stop, support))
        structure = ev.entry_state(st, btc)
        if structure is None or len(entries) == 2:
            continue
        sc = ev.score(st, btc)
        if sc["groups"] < 2 or ev.blocked(st) or not (nxt < structure["stop"] <= nxt * 1.25):
            continue
        for key in SCORES:
            if key not in entries and sc[key] >= 70:
                entries[key] = {"i": i, **structure, **sc, "peak": st["peak"]}
    pick = lambda pool: [pool[k] for k in rng.choice(len(pool), size=min(20, len(pool)), replace=False)] if pool else []
    bench = {"strict": pick(strict), "causal": pick([b[:3] for b in causal]), "after_peak": pick([b[:3] for b in causal if b[0] > final_peak]), "all_bars": usable}          # any bar with good data: the borrowed-distance draws need no stop of their own
    bench["strict_x7"] = pick(strict_x7)
    return {"ev": ev, "entries": entries, "bench": bench,
            "eligible": {"strict": len(strict), "strict_x7": len(strict_x7), "causal": len(causal), "causal_without_lower_high": sum(not b[3] for b in causal), "after_peak": sum(b[0] > final_peak for b in causal)}}


# ───────────── the run ─────────────
# The longest stretch of data one event can use: entry up to 72h after it, held or measured for 7 days, plus the hour whose volume prices a fill.
WINDOW = (72 + 168 + 1) * H


def boundaries(events: dict) -> dict:
    """For each definition, the time each split may not look past: the first event of the next split."""
    out: dict = {}
    for name, evs in events.items():
        first = {s: next((e["T"] for e in evs if e["split"] == s), None) for s in ("val", "hold")}
        out[name] = {"train": first["val"], "val": first["hold"]}
    return out
def collect(stage: str, work: Path) -> None:
    prods = products(work)
    cache = work / "events.pkl"
    btc_x = load("BTCUSD", prods["BTCUSD"])
    btc = btc_x["h1"].c / btc_x["h1"].c.reindex(btc_x["h1"].index - 24 * H).to_numpy() - 1
    btc.index = btc.index + H
    if cache.exists():
        events = pickle.loads(cache.read_bytes())
    else:
        events = {d: [] for d in DEFS}
        for n, (sym, p) in enumerate(sorted(prods.items())):
            x = load(sym, p)
            if x is None:
                continue
            for name, evs in detect(x).items():
                events[name] += [{**e, "symbol": sym} for e in evs]
            if n % 50 == 0:
                print("detect", n, flush=True)
        for name, evs in events.items():
            evs.sort(key=lambda e: (e["T"], e["symbol"]))
            a, b = int(len(evs) * 0.6), int(len(evs) * 0.8)
            for k, e in enumerate(evs):
                e["split"], e["id"] = ("train" if k < a else ("val" if k < b else "hold")), f"{name}:{e['symbol']}:{e['T'].isoformat()}"
        cache.write_bytes(pickle.dumps(events))
    wanted = ("train", "val") if stage == "train_val" else ("hold",)
    todo: dict = {}
    limits, purged = boundaries(events), []
    for name, evs in events.items():
        for e in evs:
            if e["split"] not in wanted:
                continue
            limit = limits[name].get(e["split"])
            if limit is not None and e["T"] + WINDOW > limit:
                purged.append({"def": name, "split": e["split"], "id": e["id"]})
                continue
            todo.setdefault(e["symbol"], []).append((name, e))
    (work / "boundaries.json").write_text(json.dumps({d: {k: str(v) for k, v in b.items()} for d, b in limits.items()}))
    (work / f"purged_{stage}.json").write_text(json.dumps(purged))
    print(stage, "purged at split boundaries", len(purged), flush=True)
    print(stage, "events", sum(len(v) for v in todo.values()), "symbols", len(todo), flush=True)
    trades, bench_rows, info = [], [], []
    for n, (sym, items) in enumerate(sorted(todo.items())):
        x = load(sym, prods[sym])
        for name, e in items:
            for tf in TFS:
                rng = np.random.default_rng([11, int(e["T"].timestamp()), TFS[tf], DEFS.index(name), sum(map(ord, sym))])
                r = run_event(x, e["T"], tf, btc, rng)
                base = {"def": name, "tf": tf, "id": e["id"], "symbol": sym, "T": e["T"], "split": e["split"], "gain24": e["gain24"]}
                info.append({**base, **{f"eligible_{k}": v for k, v in r["eligible"].items()}, "entry_A": "A" in r["entries"], "entry_B": "B" in r["entries"]})
                if "ev" not in r:
                    continue
                ev = r["ev"]
                # random draws shared by every score version of this event
                for kind in ("strict", "causal", "after_peak"):
                    pools = [(r["bench"][kind], EXITS)]
                    if kind == "strict":                                  # X7 has its own draws: its level must be EPES's breakdown level
                        pools = [(r["bench"]["strict"], tuple(x_ for x_ in EXITS if x_ != "X7")), (r["bench"]["strict_x7"], ("X7",))]
                    for i, stop, level, ex in ((i, stop, level, ex) for pool, exits in pools for i, stop, level in pool for ex in exits):
                        tr = trade(ev, i, stop, level, ex)
                        if tr:
                            row = {**base, "kind": kind, "score": "-", "exit": ex, "net_pct": tr["net_pct"], "reason": tr["reason"], "exit_t": tr["exit_t"]}
                            if ex == "X1":
                                row.update(path(ev, tr, int(ev.s + np.argmax(ev.d["h"][ev.s:i + 1]))))
                            bench_rows.append(row)
                for key, en in r["entries"].items():
                    for ex in EXITS:
                        tr = trade(ev, en["i"], en["stop"], en["level"], ex)
                        if not tr:
                            continue
                        trades.append({**base, "score": key, "exit": ex, **tr, **path(ev, tr, en["peak"]), "points_raw": en["points"], "score_value": en[key], "groups": en["groups"],
                                       "fired": en["fired"], "oi_coin": en["oi_coin"], "oi_usd": en["oi_usd"], "price_part_log": en["price_part_log"],
                                       "usd24h": float(x["usd15"][tr["entry_t"] - 24 * H: tr["entry_t"] - pd.Timedelta("1ns")].sum()),
                                       "history_before_days": float((e["T"] - x["m15"].index[0]) / pd.Timedelta("1D"))})
                    # borrowed-distance diagnostic: same percentage stop and level as this version's own trade
                    tr0 = trade(ev, en["i"], en["stop"], en["level"], "X1")
                    if tr0:
                        d_stop, d_level = tr0["stop"] / tr0["entry"], en["level"] / tr0["entry"]
                        pool = r["bench"]["all_bars"]
                        for pos in rng.choice(len(pool), size=min(20, len(pool)), replace=False):
                            i = pool[pos][0]
                            if i + 1 >= len(ev.d["c"]):
                                continue
                            o_next = ev.d["o"][i + 1]
                            for ex in EXITS:
                                tr = trade(ev, i, o_next * d_stop, o_next * d_level, ex)
                                if tr:
                                    bench_rows.append({**base, "kind": "borrowed", "score": key, "exit": ex, "net_pct": tr["net_pct"], "reason": tr["reason"], "exit_t": tr["exit_t"]})
        if n % 25 == 0:
            print(stage, "symbol", n, "/", len(todo), "trades", len(trades), flush=True)
    for row in trades + bench_rows:                                       # hard check: nothing used data past its split's boundary
        limit = limits[row["def"]].get(row["split"])
        if limit is not None and row["exit_t"] > limit:
            raise RuntimeError(f"boundary breach: {row['def']} {row['split']} {row['id']} exit {row['exit_t']} > {limit}")
    pd.DataFrame(trades).to_pickle(work / f"trades_{stage}.pkl")
    pd.DataFrame(bench_rows).to_pickle(work / f"bench_{stage}.pkl")
    pd.DataFrame(info).to_pickle(work / f"info_{stage}.pkl")
    print(stage, "done: trades", len(trades), "random rows", len(bench_rows), flush=True)


def causal_check(work: Path) -> None:
    """No result is printed: signals found with the full history must be identical when everything after the signal is removed."""
    prods = products(work)
    btc_x = load("BTCUSD", prods["BTCUSD"])
    btc = btc_x["h1"].c / btc_x["h1"].c.reindex(btc_x["h1"].index - 24 * H).to_numpy() - 1
    btc.index = btc.index + H
    checked = diff = coins = 0
    for sym, p in sorted(prods.items()):
        x = load(sym, p)
        if x is None:
            continue
        evs = detect(x)["P2"][:2]
        if not evs:
            continue
        coins += 1
        for e in evs:
            for tf in ("1h", "15m"):
                ev = Event(x, e["T"], tf)
                states = [(s["i"], s["now"], s["peak"], s["lower_high"], frozenset(s["fired"]), s["funding_recent"], len(s["pivots_low"])) for s in ev.walk()]
                if len(states) < 30:
                    continue
                for i, now, peak, lh, fired, recent, nl in states[10::max(len(states) // 4, 1)]:
                    cut = dict(x)
                    cut_m = x["m15"][x["m15"].index < now]
                    cut.update(m15=cut_m, h1=resample(cut_m, 60), usd15=cut_m.v * x["cv"] * cut_m.c, usd1h=resample(cut_m, 60).v * x["cv"] * resample(cut_m, 60).c,
                               f8=x["f8"][:now], f90=x["f90"][:now], q=x["q"][:now], tf={k: indicators(resample(cut_m, m)) for k, m in TFS.items()})
                    ev2 = Event(cut, e["T"], tf)
                    last = None
                    for last in ev2.walk():
                        if last["i"] == i:
                            break
                    st_full = next(s for s in Event(x, e["T"], tf).walk() if s["i"] == i)
                    a = (peak, lh, fired, recent, ev.entry_state(st_full, btc), ev.score(st_full, btc)["points"], ev.blocked(st_full), data_ok(x, now))
                    b = (last["peak"], last["lower_high"], frozenset(last["fired"]), last["funding_recent"], ev2.entry_state(last, btc), ev2.score(last, btc)["points"], ev2.blocked(last), data_ok(cut, now))
                    checked += 1
                    if a != b:
                        diff += 1
                        names = ("peak", "lower_high", "fired", "funding_recent", "structure", "points", "blocked", "data_ok")
                        print("DIFF", sym, tf, i, now, [(n, u, w) for n, u, w in zip(names, a, b) if u != w][:4], flush=True)
            d_full = [v["T"] for v in detect(x)["P2"] if v["T"] <= e["T"]]
            m = x["m15"][x["m15"].index < e["T"]]
            h1 = resample(m, 60)
            d_cut = [v["T"] for v in detect({**x, "m15": m, "h1": h1})["P2"]]
            checked += 1
            if d_full != d_cut:
                diff += 1
                print("DIFF detect", sym, d_full[-3:], d_cut[-3:], flush=True)
        if coins >= 12:
            break
    print("causality checks", checked, "differences", diff, "coins", coins)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=("check", "train_val", "holdout"))
    ap.add_argument("--work", required=True)
    a = ap.parse_args()
    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    if a.stage == "check":
        causal_check(work)
        return
    collect(a.stage, work)


if __name__ == "__main__":
    main()
