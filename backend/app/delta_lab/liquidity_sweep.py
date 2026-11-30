"""Liquidity-sweep (stop-run) reversal backtest, 29-30 Nov 2026. Research only: nothing here places orders.

Idea: stops cluster just beyond obvious levels. When price spikes through such a level and closes back inside
within N bars, the stops were taken and the move failed; fade it with a tight stop beyond the spike.

Levels (each known only from past bars; a level is consumed after its first sweep or a real break):
  swing  pivot high/low, 5 bars each side (usable 5 bars after the pivot), life 200 bars
  equal  two swing pivots within 0.15% of each other inside 200 bars ("equal highs/lows"), level = the outer one
  round  nearest round number (step = 10^(floor(log10 p) - 1), e.g. BTC 1000, ETH 100) untouched for 20 bars
  pdhl   previous UTC day high / low
  all    any of the above
Sweep:  bar high > level (short setup) and a close back below the level on that bar (N=1) or within N bars (N=3);
        a window with no close back inside = real breakout, no trade. Signal on the closing bar, fill next open.
Confirm: V0 none, V1 volume on the sweep bars >= 1.5 x SMA20 volume. Book imbalance / OI are NOT testable:
        Nexus keeps no order-book history (app/delta_depth is live only) and Delta publishes no OI history.
Stop:   sweep extreme +/- 0.1 ATR(14). Skip if risk < 0.25% (costs would eat a 1R move). Target 1.5R / 2R / 3R, cap 48 bars.
HTF:    H1 project rule: longs only when the higher timeframe is bullish (close > EMA50 of 4h for 1h bars, of 1h for 15m bars);
        shorts always allowed.  H2 trade only with the HTF bias (both sides).
Costs:  taker 0.05% + 18% GST per side (5.9 bps), slippage 1 bp entry / 2 bps stop or time exit (x2 for non-majors),
        funding 1 bp per 8h crossed, always charged. Same-bar stop+target = stop.
Splits: 1h  train < 2026-04-01, validation 2026-04-01..2026-11-21, final week 2026-11-22..29
        15m train first 60%, validation rest up to the final week, final week = last 7 days.
Data:   --source db reads Delta candles Nexus already stored in crypto_candles (run where DATABASE_URL points at prod).
        --source DIR with DIR/<COIN>_<tf>.pkl (t, o, h, l, c, v). The cloud run used Yahoo spot candles as a proxy because the
        cloud cannot reach the Delta API; rerun on Delta candles with --source delta (resamples diagnostics/delta_lab_data/<SYM>_last_1m.pkl).
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

FEE = 5.0 * 1.18
MAJORS = {"BTC", "ETH", "SOL", "XRP", "BNB"}
LEVELS = ("swing", "equal", "round", "pdhl", "all")
PIV, LIFE, EQ_TOL, ROUND_FRESH = 5, 200, 0.0015, 20
MIN_RISK, MAX_BARS = 0.0025, 48


def load(source: str, coin: str, tf: str) -> pd.DataFrame:
    if source == "db":                       # Delta candles already stored by Nexus in crypto_candles (needs DATABASE_URL)
        from sqlalchemy import text
        from app.db import engine
        mins = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240}
        d = None
        for res in [tf] + [r for r in ("15m", "5m", "1m") if mins[r] < mins[tf]]:   # prefer native tf, else resample finer
            q = text("select open_time t, open o, high h, low l, close c, volume v from crypto_candles "
                     "where symbol = :s and resolution = :r order by open_time")
            d = pd.read_sql(q, engine, params={"s": f"{coin}USD", "r": res})
            if len(d) > 500:
                break
        if d is None or len(d) <= 500:
            raise FileNotFoundError(f"{coin}USD {tf} not in crypto_candles")
        d["t"] = pd.to_datetime(d["t"], utc=True)
        d = d.set_index("t").sort_index().astype(float)
        if res != tf:
            r = d.resample(tf.replace("m", "min"), label="left", closed="left")
            d = pd.DataFrame({"o": r["o"].first(), "h": r["h"].max(), "l": r["l"].min(), "c": r["c"].last(), "v": r["v"].sum()}).dropna()
        d = d.reset_index()
        d = d.drop_duplicates("t").set_index("t").sort_index()
    elif source == "delta":
        from .data import load as dl
        d = dl(f"{coin}USD_last_1m").rename(columns={"open": "o", "high": "h", "low": "l", "close": "c", "volume": "v"})
        d["t"] = pd.to_datetime(d["time"], unit="s", utc=True)
        d = d.set_index("t").sort_index()
        r = d.resample(tf.replace("m", "min"), label="left", closed="left")
        d = pd.DataFrame({"o": r["o"].first(), "h": r["h"].max(), "l": r["l"].min(), "c": r["c"].last(), "v": r["v"].sum()}).dropna()
    else:
        d = pd.read_pickle(Path(source) / f"{coin}_{tf}.pkl").drop_duplicates("t").set_index("t").sort_index()
    return prepare(d, tf)


def prepare(d: pd.DataFrame, tf: str) -> pd.DataFrame:
    """ATR, prior volume average, HTF bias and previous-day high/low on a UTC-indexed o/h/l/c/v frame (also used by the paper scanner)."""
    d = d[["o", "h", "l", "c", "v"]].astype(float)
    d = d[(d.h >= d.l) & (d.c > 0)]
    tr = np.maximum(d.h - d.l, np.maximum((d.h - d.c.shift()).abs(), (d.l - d.c.shift()).abs()))
    d["atr"] = tr.rolling(14).mean()
    d["vma"] = d.v.rolling(20).mean().shift(1)
    htf = "4h" if tf in ("1h", "30m") else "1h"
    hc = d.c.resample(htf, label="left", closed="left").last().dropna()
    bias = np.sign(hc - hc.ewm(span=50, adjust=False).mean())
    bias.index = bias.index + pd.Timedelta(htf)                 # usable once the HTF bar has closed
    d["bias"] = bias.reindex(d.index, method="ffill").fillna(0)
    day = d.index.floor("1D")
    dh, dlo = d.h.groupby(day).max(), d.l.groupby(day).min()
    d["pdh"] = pd.Series(dh.shift(1).reindex(day).to_numpy(), index=d.index)
    d["pdl"] = pd.Series(dlo.shift(1).reindex(day).to_numpy(), index=d.index)
    return d


def level_feed(d: pd.DataFrame, kind: str):
    """Yield, for each bar i, new (side, price, tag) levels that become known at bar i (before it trades)."""
    h, l, c = d.h.to_numpy(), d.l.to_numpy(), d.c.to_numpy()
    n = len(d)
    new: list[list[tuple[int, float, str]]] = [[] for _ in range(n)]
    if kind in ("swing", "equal", "all"):
        piv_h, piv_l = [], []
        for j in range(PIV, n - PIV):
            known = j + PIV + 1
            if known >= n:
                break
            if h[j] == h[j - PIV:j + PIV + 1].max():
                if kind in ("swing", "all"):
                    new[known].append((1, h[j], "swing"))
                if kind in ("equal", "all"):
                    for pj, ph in piv_h[::-1]:
                        if j - pj > LIFE:
                            break
                        if abs(ph - h[j]) / h[j] <= EQ_TOL:
                            new[known].append((1, max(ph, h[j]), "equal"))
                            break
                piv_h.append((j, h[j]))
            if l[j] == l[j - PIV:j + PIV + 1].min():
                if kind in ("swing", "all"):
                    new[known].append((-1, l[j], "swing"))
                if kind in ("equal", "all"):
                    for pj, pl in piv_l[::-1]:
                        if j - pj > LIFE:
                            break
                        if abs(pl - l[j]) / l[j] <= EQ_TOL:
                            new[known].append((-1, min(pl, l[j]), "equal"))
                            break
                piv_l.append((j, l[j]))
    if kind in ("pdhl", "all"):
        day = d.index.floor("1D")
        first = np.r_[True, day[1:] != day[:-1]]
        for i in np.flatnonzero(first):
            if not math.isnan(d.pdh.iat[i]):
                new[i].append((1, d.pdh.iat[i], "pdhl"))
                new[i].append((-1, d.pdl.iat[i], "pdhl"))
    if kind in ("round", "all"):
        for i in range(ROUND_FRESH + 1, n):
            p = c[i - 1]
            step = 10 ** (math.floor(math.log10(p)) - 1)
            up, dn = math.ceil(p / step) * step, math.floor(p / step) * step
            if h[i - ROUND_FRESH:i].max() < up:
                new[i].append((1, up, "round"))
            if l[i - ROUND_FRESH:i].min() > dn:
                new[i].append((-1, dn, "round"))
    return new


def sweeps(d: pd.DataFrame, kind: str, nwin: int) -> list[dict]:
    """Sweep events: side = trade direction (-1 short after a high is swept, +1 long after a low is swept)."""
    h, l, c, v, vma, atr = (d[k].to_numpy() for k in ("h", "l", "c", "v", "vma", "atr"))
    feed = level_feed(d, kind)
    active: dict[int, list] = {1: [], -1: []}                    # [price, born, pending_since or -1, extreme]
    out, last_bar = [], {1: -1, -1: -1}
    for i in range(len(d)):
        for side, price, _ in feed[i]:
            if not any(abs(a[0] - price) / price < 1e-6 for a in active[side]):
                active[side].append([price, i, -1, 0.0])
        for side in (1, -1):
            keep, hit = [], None
            for a in active[side]:
                price, born, pend, ext = a
                if i - born > LIFE:
                    continue
                pierced = h[i] > price if side == 1 else l[i] < price
                inside = c[i] < price if side == 1 else c[i] > price
                if pend < 0 and not pierced:
                    keep.append(a)
                    continue
                if pend < 0:
                    pend, ext = i, h[i] if side == 1 else l[i]
                else:
                    ext = max(ext, h[i]) if side == 1 else min(ext, l[i])
                if inside:
                    if hit is None or (side == 1 and price > hit[0]) or (side == -1 and price < hit[0]):
                        hit = (price, pend, ext)
                    continue                                          # consumed by the sweep
                if i - pend + 1 < nwin:
                    keep.append([price, born, pend, ext])             # still inside its window
                # else: real breakout, consumed without a trade
            active[side] = keep
            if hit and i > last_bar[side] and not math.isnan(atr[i]) and not math.isnan(vma[i]):
                price, pend, ext = hit
                vol = v[pend:i + 1].max() / vma[i] if vma[i] > 0 else 0.0
                out.append({"i": i, "dir": -side, "level": price, "ext": ext, "vol": vol, "atr": atr[i]})
                last_bar[side] = i
    return out


def simulate(d: pd.DataFrame, events: list[dict], coin: str, rr: float, vol_min: float, htf: str) -> list[dict]:
    o, h, l, c, bias = (d[k].to_numpy() for k in ("o", "h", "l", "c", "bias"))
    t = d.index
    slip_e, slip_x = (1.0, 2.0) if coin in MAJORS else (2.0, 4.0)
    trades, busy_until = [], -1
    for e in events:
        i, s = e["i"], e["dir"]
        if i + 1 >= len(d) or i + 1 <= busy_until or e["vol"] < vol_min:
            continue
        b = bias[i]
        if s == 1 and b <= 0:                                    # project rule: no longs unless HTF bullish
            continue
        if htf == "H2" and s == -1 and b >= 0:
            continue
        entry = o[i + 1]
        stop = e["ext"] + 0.1 * e["atr"] if s == -1 else e["ext"] - 0.1 * e["atr"]
        risk = (stop - entry) * -s
        if risk <= 0 or risk / entry < MIN_RISK:
            continue
        target = entry + s * rr * risk
        exit_px, j, why = None, i + 1, "time"
        for j in range(i + 1, min(i + 1 + MAX_BARS, len(d))):
            if (s == 1 and l[j] <= stop) or (s == -1 and h[j] >= stop):
                exit_px, why = (min(stop, o[j]) if s == 1 else max(stop, o[j])), "stop"
                break
            if (s == 1 and h[j] >= target) or (s == -1 and l[j] <= target):
                exit_px, why = (max(target, o[j]) if s == 1 else min(target, o[j])), "target"
                break
        if exit_px is None:
            exit_px = c[j]
        gross = s * (exit_px - entry) / entry * 1e4
        hours = (t[j] - t[i + 1]).total_seconds() / 3600
        cost = 2 * FEE + slip_e + (0 if why == "target" else slip_x) + math.ceil(hours / 8) * 1.0
        trades.append({"coin": coin, "t": t[i + 1], "dir": s, "gross": gross, "net": gross - cost, "why": why})
        busy_until = j
    return trades


def stats(x: np.ndarray) -> dict:
    if len(x) == 0:
        return {"n": 0, "mean": None, "win": None, "pf": None, "sr": None}
    pos, neg = x[x > 0].sum(), -x[x < 0].sum()
    return {"n": int(len(x)), "mean": round(float(x.mean()), 1), "win": round(float((x > 0).mean()) * 100, 1),
            "pf": round(float(pos / neg), 2) if neg > 0 else None, "sr": float(x.mean() / x.std()) if len(x) > 1 and x.std() > 0 else 0.0}


def boot_ci(x: np.ndarray, n: int = 2000) -> tuple[float, float] | None:
    if len(x) < 10:
        return None
    m = np.random.default_rng(7).choice(x, size=(n, len(x))).mean(axis=1)
    return round(float(np.percentile(m, 2.5)), 1), round(float(np.percentile(m, 97.5)), 1)


def dsr(sr: float, n: int, trials_sr: np.ndarray, skew: float = 0.0, kurt: float = 3.0) -> float:
    """Deflated Sharpe (Bailey & Lopez de Prado), per-trade Sharpe, expected max over the tried variants."""
    from statistics import NormalDist
    nd = NormalDist()
    k = max(len(trials_sr), 2)
    var = float(np.var(trials_sr)) or 1e-9
    g = 0.5772156649
    sr0 = math.sqrt(var) * ((1 - g) * nd.inv_cdf(1 - 1 / k) + g * nd.inv_cdf(1 - 1 / (k * math.e)))
    den = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr * sr, 1e-9))
    return nd.cdf((sr - sr0) * math.sqrt(max(n - 1, 1)) / den)


def split(tf: str, t: pd.Series) -> pd.Series:
    end = t.max()
    fw = end - pd.Timedelta("7D")
    cut = pd.Timestamp("2026-04-01", tz="UTC")
    if not (tf == "1h" and t.min() < cut - pd.Timedelta("180D")):   # short history: proportional split
        cut = t.min() + (fw - t.min()) * 0.6
    return pd.Series(np.where(t >= fw, "final", np.where(t >= cut, "val", "train")), index=t.index)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--coins", default="BTC,ETH,SOL,XRP,DOGE,ADA,AVAX,LINK,DOT,LTC,BCH,BNB,TRX,SUI,NEAR,APT,ARB,INJ,TON,UNI,AAVE,PEPE,SHIB,FIL,ATOM,ETC,XLM,HBAR,WIF,ONDO")
    ap.add_argument("--tfs", default="1h,15m")
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-risk", type=float, default=MIN_RISK, help="skip trades whose stop is closer than this fraction (default 0.0025)")
    a = ap.parse_args()
    globals()["MIN_RISK"] = a.min_risk
    coins = a.coins.split(",")
    rows, all_trades = [], {}
    for tf in a.tfs.split(","):
        data = {}
        for coin in coins:
            try:
                data[coin] = load(a.source, coin, tf)
            except FileNotFoundError:
                print("missing", coin, tf)
        ev = {(coin, k, nw): sweeps(df, k, nw) for coin, df in data.items() for k in LEVELS for nw in (1, 3)}
        print(tf, "events", sum(len(x) for x in ev.values()), flush=True)
        for k, nw, vm, rr, hf in itertools.product(LEVELS, (1, 3), (0.0, 1.5), (1.5, 2.0, 3.0), ("H1", "H2")):
            tr = [x for coin, df in data.items() for x in simulate(df, ev[(coin, k, nw)], coin, rr, vm, hf)]
            name = f"{tf}|{k}|N{nw}|V{vm}|{rr}R|{hf}"
            if not tr:
                continue
            df = pd.DataFrame(tr)
            df["part"] = split(tf, df["t"])
            row = {"variant": name}
            for part in ("train", "val", "final"):
                x = df.loc[df.part == part, "net"].to_numpy()
                row[part] = stats(x)
            row["gross_all"] = round(float(df.gross.mean()), 1)
            row["long"] = stats(df.loc[df.dir == 1, "net"].to_numpy())
            row["short"] = stats(df.loc[df.dir == -1, "net"].to_numpy())
            row["val_ci"] = boot_ci(df.loc[df.part == "val", "net"].to_numpy())
            rows.append(row)
            all_trades[name] = df
    trials = np.array([r["train"]["sr"] or 0.0 for r in rows])
    for r in rows:
        tr = all_trades[r["variant"]]
        x = tr.loc[tr.part == "train", "net"].to_numpy()
        r["train_dsr"] = round(dsr(r["train"]["sr"] or 0.0, len(x), trials, float(pd.Series(x).skew() or 0), float(pd.Series(x).kurt() or 0) + 3), 3) if len(x) > 2 else None
    rows.sort(key=lambda r: -(r["train"]["mean"] or -999))
    passing = [r["variant"] for r in rows if all((r[p]["mean"] or -1) > 0 for p in ("train", "val", "final"))]
    Path(a.out).write_text(json.dumps({"variants": len(rows), "passing_all_three": passing, "rows": rows}, default=str, indent=1))
    print("variants", len(rows), "positive in all three:", passing)
    for r in rows[:15]:
        print(r["variant"], "train", r["train"]["n"], r["train"]["mean"], "val", r["val"]["n"], r["val"]["mean"], r["val_ci"],
              "final", r["final"]["n"], r["final"]["mean"], "gross", r["gross_all"], "dsr", r["train_dsr"])


if __name__ == "__main__":
    main()
