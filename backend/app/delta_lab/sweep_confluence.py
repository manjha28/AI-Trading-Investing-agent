"""Liquidity sweep + confluence filters, 30 Nov 2026. Research only: nothing here places orders.

Reuses liquidity_sweep (levels, sweep detection, exits, costs, splits) and keeps a sweep only when a second tool agrees.
Filters (s = trade direction, +1 long after a swept low, -1 short after a swept high), all from closed bars:
  none        plain sweep (baseline)
  vwap_fade   price is stretched away from session VWAP (00:00 UTC reset) in the sweep direction: short above VWAP, long below
  vwap_trend  trade with VWAP: short below VWAP, long above
  vp_level    swept level within 0.3% of the previous UTC day's volume-profile POC, VAH or VAL (70% value area, 50 bins)
  vp_outside  sweep extreme outside the previous day's value area (short above VAH, long below VAL)
  ema_trend   EMA50 on the trade timeframe slopes the trade's way (5-bar slope) and close is on that side of it
  ema_fade    close stretched > 1.5 ATR from EMA20 against the trade (short far above EMA20, long far below)
  ichi_trend  close on the trade's side of the Ichimoku cloud (9/26/52, cloud shifted 26), Tenkan vs Kijun agrees
  ichi_cloud  sweep extreme pierced into or through the cloud from the trade's opposite side (rejection at the cloud)
Fixed from the base grid: N in {1,3}, volume 1.5x, target {2R, 3R}, project HTF rule H1 (no longs unless HTF bullish), stop >= 0.25%.
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import liquidity_sweep as ls

FILTERS = ("none", "vwap_fade", "vwap_trend", "vp_level", "vp_outside", "ema_trend", "ema_fade", "ichi_trend", "ichi_cloud")


def add_features(d: pd.DataFrame) -> pd.DataFrame:
    tp = (d.h + d.l + d.c) / 3
    day = d.index.floor("1D")
    d["vwap"] = (tp * d.v).groupby(day).cumsum() / d.v.groupby(day).cumsum().replace(0, np.nan)
    d["vwap"] = d["vwap"].fillna(tp)
    d["ema20"], d["ema50"] = d.c.ewm(span=20, adjust=False).mean(), d.c.ewm(span=50, adjust=False).mean()
    hi, lo = d.h.rolling, d.l.rolling
    ten = (hi(9).max() + lo(9).min()) / 2
    kij = (hi(26).max() + lo(26).min()) / 2
    sa = ((ten + kij) / 2).shift(26)
    sb = ((hi(52).max() + lo(52).min()) / 2).shift(26)
    d["ten"], d["kij"], d["ctop"], d["cbot"] = ten, kij, np.maximum(sa, sb), np.minimum(sa, sb)
    poc, vah, val = {}, {}, {}
    for k, g in d.groupby(day):
        if len(g) < 4 or g.v.sum() <= 0:
            continue
        p = ((g.h + g.l + g.c) / 3).to_numpy()
        edges = np.linspace(g.l.min(), g.h.max() + 1e-12, 51)
        hist = np.bincount(np.clip(np.digitize(p, edges) - 1, 0, 49), weights=g.v.to_numpy(), minlength=50)
        i = int(hist.argmax())
        lo_i, hi_i, tot = i, i, hist[i]
        while tot < 0.7 * hist.sum():
            left = hist[lo_i - 1] if lo_i > 0 else -1
            right = hist[hi_i + 1] if hi_i < 49 else -1
            if right >= left:
                hi_i += 1
                tot += hist[hi_i]
            else:
                lo_i -= 1
                tot += hist[lo_i]
        mid = (edges[:-1] + edges[1:]) / 2
        poc[k], vah[k], val[k] = mid[i], edges[hi_i + 1], edges[lo_i]
    prev = lambda m: pd.Series(m).shift(1).reindex(day).to_numpy()   # previous day's profile only
    d["poc"], d["vah"], d["val"] = prev(poc), prev(vah), prev(val)
    return d


def keep(d: pd.DataFrame, e: dict, f: str) -> bool:
    i, s = e["i"], e["dir"]
    r = d.iloc[i]
    c, ext, lvl = r.c, e["ext"], e["level"]
    if f == "none":
        return True
    if f == "vwap_fade":
        return c > r.vwap if s == -1 else c < r.vwap
    if f == "vwap_trend":
        return c < r.vwap if s == -1 else c > r.vwap
    if f in ("vp_level", "vp_outside"):
        if np.isnan(r.poc):
            return False
        if f == "vp_level":
            return min(abs(lvl - x) for x in (r.poc, r.vah, r.val)) / lvl <= 0.003
        return ext > r.vah if s == -1 else ext < r.val
    if f == "ema_trend":
        slope = r.ema50 - d.ema50.iat[max(i - 5, 0)]
        return (slope < 0 and c < r.ema50) if s == -1 else (slope > 0 and c > r.ema50)
    if f == "ema_fade":
        return (c - r.ema20) > 1.5 * r.atr if s == -1 else (r.ema20 - c) > 1.5 * r.atr
    if np.isnan(r.ctop):
        return False
    if f == "ichi_trend":
        return (c < r.cbot and r.ten < r.kij) if s == -1 else (c > r.ctop and r.ten > r.kij)
    return (ext >= r.cbot and c < r.cbot) if s == -1 else (ext <= r.ctop and c > r.ctop)   # ichi_cloud


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--coins", default="BTC,ETH,SOL,XRP,DOGE,ADA,AVAX,LINK,DOT,LTC,BCH,BNB,TRX,SUI,NEAR,APT,ARB,INJ,TON,UNI,AAVE,PEPE,SHIB,FIL,ATOM,ETC,XLM,HBAR,WIF,ONDO")
    ap.add_argument("--tfs", default="1h,30m,15m")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    rows, trades = [], {}
    for tf in a.tfs.split(","):
        data = {}
        for coin in a.coins.split(","):
            try:
                data[coin] = add_features(ls.load(a.source, coin, tf))
            except FileNotFoundError:
                print("missing", coin, tf)
        for lv, nw in itertools.product(("round", "pdhl", "all"), (1, 3)):
            ev = {coin: ls.sweeps(df, lv, nw) for coin, df in data.items()}
            for f in FILTERS:
                evf = {coin: [e for e in ev[coin] if keep(data[coin], e, f)] for coin in data}
                for rr in (2.0, 3.0):
                    tr = [x for coin, df in data.items() for x in ls.simulate(df, evf[coin], coin, rr, 1.5, "H1")]
                    if not tr:
                        continue
                    df = pd.DataFrame(tr)
                    df["part"] = ls.split(tf, df["t"])
                    name = f"{tf}|{lv}|N{nw}|{f}|{rr}R"
                    row = {"variant": name, "filter": f, "tf": tf}
                    for p in ("train", "val", "final"):
                        row[p] = ls.stats(df.loc[df.part == p, "net"].to_numpy())
                    row["gross_all"] = round(float(df.gross.mean()), 1)
                    row["long"] = ls.stats(df.loc[df.dir == 1, "net"].to_numpy())
                    row["short"] = ls.stats(df.loc[df.dir == -1, "net"].to_numpy())
                    row["val_ci"] = ls.boot_ci(df.loc[df.part == "val", "net"].to_numpy())
                    rows.append(row)
                    trades[name] = df
            print(tf, lv, nw, "done", flush=True)
    sr = np.array([r["train"]["sr"] or 0.0 for r in rows])
    for r in rows:
        x = trades[r["variant"]].query("part == 'train'")["net"].to_numpy()
        r["train_dsr"] = round(ls.dsr(r["train"]["sr"] or 0.0, len(x), sr, float(pd.Series(x).skew() or 0), float(pd.Series(x).kurt() or 0) + 3), 3) if len(x) > 2 else None
    passing = [r["variant"] for r in rows if all(r[p]["n"] >= 30 and r[p]["mean"] > 0 for p in ("train", "val", "final"))]
    Path(a.out).write_text(json.dumps({"variants": len(rows), "passing_all_three_n30": passing, "rows": rows}, default=str, indent=1))
    print("variants", len(rows), "pass (30+ trades each):", passing)


if __name__ == "__main__":
    main()
