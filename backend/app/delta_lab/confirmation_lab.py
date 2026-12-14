"""Confirmation lab, 30 Nov 2026. Research only: nothing here places orders.

Question: the setups that showed a small edge BEFORE costs (liquidity-sweep reversal, R3 compression-breakout shorts,
pump-failure shorts) -- does adding confirmation indicators and smarter exits push them past costs, in a way that
survives a pre-registered train / validation / holdout split AND both bull and bear regimes?

Setups (signal on bar i close, fill bar i+1 open unless stated):
  SW_all / SW_round   liquidity sweep, N=3 (liquidity_sweep.sweeps), stop = sweep extreme + 0.1 ATR
  R3                  24-bar range in the bottom 10% of its 1440-bar width rank; next bar breaks it -> stop entry at the
                      range edge (or the open if gapped); stop = other side; both sides touched in one bar = skip
  PS10 / PS15         pump-failure short: 3-bar rise >= 10% / 15% with volume >= 5x SMA20, then the first close below
                      the pump bar midpoint within 6 bars -> short; stop = pump high + 0.1 ATR
Sides: shorts for all; longs also for SW and R3 (longs need a bullish 4h bias = the project's "confirmed reversal" rule).
Minimum stop distance 0.25% (as in the sweep report).

Confirmations (direction-aware, all known at bar i close), Cn = "this side agrees":
  C1 RSI14 stretched (>= 60 for shorts, <= 40 longs)   C2 MACD(12,26,9) histogram turning in trade direction
  C3 volume >= 1.5x SMA20                               C4 >= 1 ATR beyond 24-bar rolling VWAP (fade stretch)
  C5 4h EMA50 bias with the trade                       C6 daily EMA20 bias with the trade
  C7 rejection wick >= 50% of the bar range             C8 ATR(14)/price in the top half of its 500-bar rank
  S3/S4/S5 composite: at least 3 / 4 / 5 of C1..C8 agree.   F0 = no filter.  -> 12 filters
Exits: X2R fixed 2R, X3R fixed 3R, XTR 2.5 ATR trailing stop, XT24 initial stop + 24-bar time stop,
       XOPP initial stop + exit next open after a close back through EMA20, XPS 50% at 1R then stop to entry, rest
       2.5 ATR trail. All capped at 72 bars. Same-bar stop and target = stop.
Costs: taker 0.05% + 18% GST per side, slippage 1/2 bps majors and 2/4 bps alts (entry / non-target exit),
       funding 1 bp per 8h held, always charged.  One position per coin, side and variant at a time.
Splits: train 2024-12-01..2025-11-30, validation 2025-12-01..2026-05-31, holdout 2026-06-01..end (proportional
        50/25/25 if the data starts later). Regime: BTC daily close above/below its 50-day SMA at entry.
Pass rule (pre-registered): train mean > 0 with n >= 100; validation mean > 0 with n >= 50; train+val positive in BOTH
        regimes with n >= 30 each; holdout mean > 0 with n >= 30.  Then: deflated Sharpe over every variant tried, and a
        random-filter null (same base events, same number kept at random, 500 draws).
Usage: python -m app.delta_lab.confirmation_lab --source <dir|db|delta> --tfs 1h --out reports/confirmation_lab.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from . import liquidity_sweep as ls

FEE = ls.FEE
MAX_BARS = 72
MIN_RISK = 0.0025
EXITS = ("X2R", "X3R", "XTR", "XT24", "XOPP", "XPS")
FILTERS = ("F0", "C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "S3", "S4", "S5")


def features(d: pd.DataFrame) -> pd.DataFrame:
    c = d.c
    delta = c.diff()
    up, dn = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean(), (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    hist = macd - macd.ewm(span=9, adjust=False).mean()
    d["mh_slope"] = hist.diff()
    tp = (d.h + d.l + d.c) / 3
    d["vwap"] = (tp * d.v).rolling(24).sum() / d.v.rolling(24).sum().replace(0, np.nan)
    d["ema20"] = c.ewm(span=20, adjust=False).mean()
    dc = c.resample("1D").last().dropna()
    db = np.sign(dc - dc.ewm(span=20, adjust=False).mean())
    db.index = db.index + pd.Timedelta("1D")
    d["dbias"] = db.reindex(d.index, method="ffill").fillna(0)
    rng = (d.h - d.l).replace(0, np.nan)
    d["uwick"] = (d.h - np.maximum(d.o, d.c)) / rng
    d["lwick"] = (np.minimum(d.o, d.c) - d.l) / rng
    d["atr_rank"] = (d.atr / c).rolling(500, min_periods=100).rank(pct=True)
    return d


def confirmations(d: pd.DataFrame, i: int, s: int) -> list[bool]:
    r = d.iloc[i]
    vr = r.v / r.vma if r.vma > 0 else 0.0
    vd = (r.c - r.vwap) / r.atr if r.atr > 0 and not math.isnan(r.vwap) else 0.0
    return [
        (r.rsi >= 60) if s == -1 else (r.rsi <= 40),
        (r.mh_slope < 0) if s == -1 else (r.mh_slope > 0),
        vr >= 1.5,
        (vd >= 1.0) if s == -1 else (vd <= -1.0),
        r.bias == s,
        r.dbias == s,
        ((r.uwick if s == -1 else r.lwick) or 0) >= 0.5,
        (r.atr_rank or 0) >= 0.5,
    ]


def events_sweep(d: pd.DataFrame, kind: str) -> list[dict]:
    out = []
    for e in ls.sweeps(d, kind, 3):
        i, s = e["i"], e["dir"]
        if i + 1 >= len(d):
            continue
        stop = e["ext"] + 0.1 * e["atr"] if s == -1 else e["ext"] - 0.1 * e["atr"]
        out.append({"i": i, "fill": i + 1, "dir": s, "entry": d.o.iat[i + 1], "stop": stop})
    return out


def events_r3(d: pd.DataFrame) -> list[dict]:
    hi, lo = d.h.rolling(24).max(), d.l.rolling(24).min()
    rank = (hi - lo).rolling(1440).rank(pct=True)
    o, h, l = d.o.to_numpy(), d.h.to_numpy(), d.l.to_numpy()
    out, last = [], -99
    for i in np.flatnonzero((rank <= 0.10).fillna(False).to_numpy()):
        j = i + 1
        if j >= len(d) or j <= last + 1:
            continue
        H, L = hi.iat[i], lo.iat[i]
        up, down = h[j] > H, l[j] < L
        if up == down:
            continue
        s = 1 if up else -1
        entry = max(o[j], H) if s == 1 else min(o[j], L)
        out.append({"i": i, "fill": j, "dir": s, "entry": entry, "stop": L if s == 1 else H, "intrabar": True})
        last = j
    return out


def events_pump(d: pd.DataFrame, rise: float) -> list[dict]:
    c, h, l, v, vma, atr = (d[k].to_numpy() for k in ("c", "h", "l", "v", "vma", "atr"))
    out, i, n = [], 4, len(d)
    while i < n - 8:
        if c[i] / c[i - 3] - 1 >= rise and vma[i] > 0 and v[i - 2:i + 1].max() >= 5 * vma[i]:
            mid, top = (h[i] + l[i]) / 2, h[i - 2:i + 1].max()
            for k in range(i + 1, min(i + 7, n - 1)):
                top = max(top, h[k])
                if c[k] < mid:
                    out.append({"i": k, "fill": k + 1, "dir": -1, "entry": d.o.iat[k + 1], "stop": top + 0.1 * atr[k]})
                    break
            i += 24
            continue
        i += 1
    return out


def run_exit(d: pd.DataFrame, e: dict, ex: str, coin: str) -> tuple[float, float, int]:
    """Return (gross bps, net bps, exit bar index) for one event and one exit rule."""
    o, h, l, c, ema = d.o.to_numpy(), d.h.to_numpy(), d.l.to_numpy(), d.c.to_numpy(), d.ema20.to_numpy()
    s, entry, stop0 = e["dir"], e["entry"], e["stop"]
    risk = (entry - stop0) * s
    atr = d.atr.iat[e["i"]]
    slip_e, slip_x = (1.0, 2.0) if coin in ls.MAJORS else (2.0, 4.0)
    tgt = {"X2R": 2.0, "X3R": 3.0}.get(ex)
    target = entry + s * tgt * risk if tgt else None
    stop, best, half_done, booked = stop0, entry, False, 0.0
    j0 = e["fill"]
    j, px, why = j0, None, "time"
    end = min(j0 + MAX_BARS, len(d))
    for j in range(j0, end):
        first = j == j0 and e.get("intrabar")
        hit_stop = (l[j] <= stop) if s == 1 else (h[j] >= stop)
        if hit_stop:                                                     # stop first on any bar (fill bar of a stop entry: at the stop)
            px, why = (stop if first else (min(stop, o[j]) if s == 1 else max(stop, o[j]))), "stop"
            break
        if target is not None and ((h[j] >= target) if s == 1 else (l[j] <= target)):
            px, why = target, "target"
            break
        if ex == "XPS" and not half_done and ((h[j] >= entry + risk) if s == 1 else (l[j] <= entry - risk)):
            half_done, booked, stop = True, 0.5 * risk / entry * 1e4, entry
        best = max(best, h[j]) if s == 1 else min(best, l[j])
        if ex in ("XTR",) or (ex == "XPS" and half_done):
            trail = best - 2.5 * atr if s == 1 else best + 2.5 * atr
            stop = max(stop, trail) if s == 1 else min(stop, trail)
        if ex == "XT24" and j - j0 + 1 >= 24:
            px, why = c[j], "time"
            break
        if ex == "XOPP" and ((c[j] < ema[j]) if s == 1 else (c[j] > ema[j])) and j + 1 < len(d):
            px, why, j = o[j + 1], "opp", j + 1
            break
    if px is None:
        px = c[j]
    move = s * (px - entry) / entry * 1e4
    gross = booked + (0.5 * move if half_done else move)
    hours = max(j - j0, 0) * d.attrs.get("bar_h", 1.0)
    cost = 2 * FEE + slip_e + (0 if why == "target" else slip_x) + math.ceil(max(hours, 0.01) / 8) * 1.0
    return gross, gross - cost, j


def split(t: pd.Series) -> pd.Series:
    a, b = pd.Timestamp("2025-12-01", tz="UTC"), pd.Timestamp("2026-06-01", tz="UTC")
    if t.min() > pd.Timestamp("2025-06-01", tz="UTC"):
        span = t.max() - t.min()
        a, b = t.min() + span * 0.5, t.min() + span * 0.75
    return pd.Series(np.where(t >= b, "hold", np.where(t >= a, "val", "train")), index=t.index)


def no_overlap(df: pd.DataFrame) -> np.ndarray:
    keep = np.zeros(len(df), bool)
    last: dict = {}
    for k, (coin, s, f, x) in enumerate(zip(df.coin.to_numpy(), df.dir.to_numpy(), df.fill.to_numpy(), df.xbar.to_numpy())):
        if f > last.get((coin, s), -1):
            keep[k] = True
            last[(coin, s)] = x
    return keep


def st(x: np.ndarray) -> dict:
    if len(x) == 0:
        return {"n": 0, "mean": None}
    return {"n": int(len(x)), "mean": round(float(x.mean()), 1), "win": round(float((x > 0).mean()) * 100, 1),
            "sr": round(float(x.mean() / x.std()), 4) if len(x) > 1 and x.std() > 0 else 0.0}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--coins", default="BTC,ETH,SOL,XRP,DOGE,ADA,AVAX,LINK,DOT,LTC,BCH,BNB,TRX,SUI,NEAR,APT,ARB,INJ,TON,UNI,AAVE,PEPE,SHIB,FIL,ATOM,ETC,XLM,HBAR,WIF,ONDO")
    ap.add_argument("--tfs", default="1h")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    coins = a.coins.split(",")
    rows, ev_tables = [], {}
    btc_reg = None
    for tf in a.tfs.split(","):
        data = {}
        for coin in coins:
            try:
                d = features(ls.load(a.source, coin, tf))
                d.attrs["bar_h"] = {"1h": 1.0, "30m": 0.5, "15m": 0.25, "4h": 4.0}[tf]
                data[coin] = d
            except FileNotFoundError:
                print("missing", coin, tf)
        if "BTC" in data:
            bc = data["BTC"].c.resample("1D").last().dropna()
            reg = np.sign(bc - bc.rolling(50).mean())
            reg.index = reg.index + pd.Timedelta("1D")
            btc_reg = reg
        recs = []
        for coin, d in data.items():
            setups = {"SW_all": events_sweep(d, "all"), "SW_round": events_sweep(d, "round"), "R3": events_r3(d),
                      "PS10": events_pump(d, 0.10), "PS15": events_pump(d, 0.15)}
            for name, evs in setups.items():
                for e in evs:
                    s = e["dir"]
                    if s == 1 and d.bias.iat[e["i"]] <= 0:               # project rule: no longs unless HTF bullish
                        continue
                    if (e["entry"] - e["stop"]) * s / e["entry"] < MIN_RISK:
                        continue
                    conf = confirmations(d, e["i"], s)
                    rec = {"tf": tf, "setup": name, "coin": coin, "dir": s, "fill": e["fill"], "t": d.index[e["fill"]],
                           **{f"C{k + 1}": conf[k] for k in range(8)}, "score": sum(conf)}
                    for ex in EXITS:
                        g, n_, xb = run_exit(d, e, ex, coin)
                        rec[f"{ex}_g"], rec[f"{ex}_n"], rec[f"{ex}_x"] = g, n_, xb
                    recs.append(rec)
            print(tf, coin, "done", flush=True)
        ev = pd.DataFrame(recs)
        ev["part"] = split(ev["t"])
        ev["reg"] = btc_reg.reindex(ev["t"].dt.floor("1D")).to_numpy() if btc_reg is not None else 0
        ev_tables[tf] = ev
        for (setup, s), base in ev.groupby(["setup", "dir"]):
            for flt, ex in itertools.product(FILTERS, EXITS):
                m = np.ones(len(base), bool) if flt == "F0" else (base[flt].to_numpy() if flt.startswith("C") else (base.score >= int(flt[1])).to_numpy())
                sub = base.loc[m].assign(xbar=base.loc[m, f"{ex}_x"]).sort_values("t")
                sub = sub.loc[no_overlap(sub)]
                if len(sub) == 0:
                    continue
                net = sub[f"{ex}_n"]
                row = {"variant": f"{tf}|{setup}|{'S' if s == -1 else 'L'}|{flt}|{ex}", "tf": tf, "setup": setup, "dir": int(s),
                       "filter": flt, "exit": ex, "gross_all": round(float(sub[f'{ex}_g'].mean()), 1)}
                for p in ("train", "val", "hold"):
                    row[p] = st(net[sub.part == p].to_numpy())
                tv = sub.part != "hold"
                row["bull_tv"] = st(net[tv & (sub.reg > 0)].to_numpy())
                row["bear_tv"] = st(net[tv & (sub.reg < 0)].to_numpy())
                row["kept_frac"] = round(float(m.mean()), 3)
                rows.append(row)
    def ok(r, p, n):
        return r[p]["n"] >= n and (r[p]["mean"] or -1) > 0
    trials = np.array([r["train"].get("sr", 0.0) or 0.0 for r in rows if r["train"]["n"] >= 30])
    for r in rows:
        r["pass_train_val"] = ok(r, "train", 100) and ok(r, "val", 50)
        r["pass_regimes"] = ok(r, "bull_tv", 30) and ok(r, "bear_tv", 30)
        r["pass_all"] = r["pass_train_val"] and r["pass_regimes"] and ok(r, "hold", 30)
        r["train_dsr"] = round(ls.dsr(r["train"].get("sr", 0.0) or 0.0, r["train"]["n"], trials), 3) if r["train"]["n"] > 2 else None
    # random-filter null for the variants that pass train+val+regimes: is the filter better than keeping events at random?
    rng = np.random.default_rng(11)
    for r in rows:
        if not (r["pass_train_val"] and r["pass_regimes"]) or r["filter"] == "F0":
            continue
        base = ev_tables[r["tf"]]
        base = base[(base.setup == r["setup"]) & (base.dir == r["dir"]) & (base.part != "hold")]
        k = int(round(r["kept_frac"] * len(base)))
        col = base[f"{r['exit']}_n"].to_numpy()
        obs = np.mean([r["train"]["mean"] * r["train"]["n"] + r["val"]["mean"] * r["val"]["n"]]) / (r["train"]["n"] + r["val"]["n"])
        draws = np.array([col[rng.choice(len(col), size=k, replace=False)].mean() for _ in range(500)])
        r["random_filter_p"] = round(float((draws >= obs).mean()), 3)
    rows.sort(key=lambda r: (not r["pass_all"], not r["pass_train_val"], -(r["train"]["mean"] or -999)))
    summary = {
        "variants": len(rows),
        "pass_train_val": sum(r["pass_train_val"] for r in rows),
        "pass_train_val_regimes": sum(r["pass_train_val"] and r["pass_regimes"] for r in rows),
        "pass_all_incl_holdout": [r["variant"] for r in rows if r["pass_all"]],
        "max_train_dsr_n100": max([(r["train_dsr"] or 0) for r in rows if r["train"]["n"] >= 100] or [0]),
    }
    for tf, ev in ev_tables.items():
        summary[f"base_events_{tf}"] = {f"{k[0]}_{'S' if k[1] == -1 else 'L'}": int(v) for k, v in ev.groupby(["setup", "dir"]).size().items()}
    Path(a.out).write_text(json.dumps({"summary": summary, "rows": rows}, default=str, indent=1))
    print(json.dumps(summary, default=str, indent=1))


if __name__ == "__main__":
    main()
