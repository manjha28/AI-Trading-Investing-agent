"""Confirmation lab, extended grid (research only). Design: reports/2026-11-30-confirmation-lab-preregistration.md, written before the first run.

The baseline (confirmation_lab.py) is imported unchanged: its events, filters, exits, costs, splits and pass rule. This adds timeframes,
filters C10-C18 and A-E, exits E7-E9 and the extra robustness figures. One run covers both.

    python -m app.delta_lab.confirmation_lab_ext --store /tmp/market_store/delta --work <dir> --out ../reports/confirmation_lab_delta.json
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

TFS = {"15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
HTF = {"4h": "1D", "1d": "7D"}                       # the baseline loader's trend filter would look ahead on these
NEW_FILTERS = ("C10", "C11", "C12", "C13", "C14", "C15", "C16", "C17", "C18", "A", "B", "C", "D", "E")
FILTERS = cl.FILTERS + NEW_FILTERS
NEW_EXITS = ("E7", "E8", "E9")
START = pd.Timestamp("2024-12-01", tz="UTC")
EXITS = cl.EXITS + NEW_EXITS


# ───────────── data ─────────────
def resample(m15: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Higher bars from 15m; a bar is kept only when all of its 15m bars exist."""
    if minutes == 15:
        return m15
    r = m15.resample(f"{minutes}min", label="left", closed="left")
    d = pd.DataFrame({"o": r["o"].first(), "h": r["h"].max(), "l": r["l"].min(), "c": r["c"].last(), "v": r["v"].sum(), "n": r["o"].count()})
    return d[d.n == minutes // 15].drop(columns="n")


def prepare_data(store: Path, work: Path) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    kept, short, gappy = {}, [], []
    for f in sorted(store.glob("*USD/15m.csv.gz")):
        coin = f.parent.name[:-3]
        d = pd.read_csv(f)
        d["t"] = pd.to_datetime(d["t"], utc=True, format="ISO8601")
        d = d.drop_duplicates("t").set_index("t").sort_index()[["o", "h", "l", "c", "v"]].astype(float)
        d = d[d.index >= START]                      # the design's train period starts here; older, patchier history is not part of it
        if d.empty:
            continue
        step = pd.Timedelta("15min")
        span = d.index[-1] - d.index[0]
        if span < pd.Timedelta("365D"):
            short.append(coin)
            continue
        missing = 1 - len(d) / (span / step + 1)
        longest = d.index.to_series().diff().max()
        if missing > 0.01 or longest > pd.Timedelta("1D") + step:
            gappy.append({"coin": coin, "missing_pct": round(float(missing) * 100, 2), "longest_gap_hours": round(longest / pd.Timedelta("1h"), 1)})
            continue
        info = {"first": str(d.index[0]), "last": str(d.index[-1]), "daily_usd_volume": float((d.v * d.c).resample("1D").sum().median()), "tf": {}}
        for tf, minutes in TFS.items():
            x = resample(d, minutes)
            gaps = x.index.to_series().diff() / pd.Timedelta(minutes=minutes)
            x.rename_axis("t").reset_index().to_pickle(work / f"{coin}_{tf}.pkl")
            info["tf"][tf] = {"bars": len(x), "first": str(x.index[0])[:16], "last": str(x.index[-1])[:16], "gaps_over_3": int((gaps > 4).sum())}
        kept[coin] = info
    return {"kept": kept, "excluded_short_history": short, "excluded_gaps": gappy}


def load(work: Path, coin: str, tf: str) -> pd.DataFrame:
    d = ls.load(str(work), coin, tf)
    if tf in HTF:
        hc = d.c.resample(HTF[tf], label="left", closed="left").last().dropna()
        bias = np.sign(hc - hc.ewm(span=50, adjust=False).mean())
        bias.index = bias.index + pd.Timedelta(HTF[tf])
        d["bias"] = bias.reindex(d.index, method="ffill").fillna(0)
    d = add_features(cl.features(d))
    d.attrs["bar_h"] = TFS[tf] / 60
    return d


# ───────────── indicators (causal: bar i uses bars <= i) ─────────────
def _rma(x: pd.Series, n: int) -> pd.Series:
    return x.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def _pct(x: pd.Series, n: int = 100) -> pd.Series:
    return x.rolling(n).rank(pct=True)


def supertrend_dir(d: pd.DataFrame, atr: np.ndarray, mult: float = 3.0) -> np.ndarray:
    h, l, c = d.h.to_numpy(), d.l.to_numpy(), d.c.to_numpy()
    mid = (h + l) / 2
    up, dn = mid + mult * atr, mid - mult * atr
    out = np.zeros(len(d))
    fu = fl = np.nan
    side = 1
    for i in range(len(d)):
        if math.isnan(atr[i]):
            continue
        fu = up[i] if math.isnan(fu) or up[i] < fu or c[i - 1] > fu else fu
        fl = dn[i] if math.isnan(fl) or dn[i] > fl or c[i - 1] < fl else fl
        if side == 1 and c[i] < fl:
            side = -1
        elif side == -1 and c[i] > fu:
            side = 1
        out[i] = side
    return out


def add_features(d: pd.DataFrame) -> pd.DataFrame:
    h, l, c, v = d.h, d.l, d.c, d.v
    prev = c.shift()
    tr = np.maximum(h - l, np.maximum((h - prev).abs(), (l - prev).abs()))
    up, down = h.diff(), -l.diff()
    plus = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=d.index)
    minus = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=d.index)
    atr_w = _rma(tr, 14)
    pdi, mdi = 100 * _rma(plus, 14) / atr_w, 100 * _rma(minus, 14) / atr_w
    d["di_diff"] = pdi - mdi
    d["adx"] = _rma(100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan), 14)
    gain, loss = _rma(c.diff().clip(lower=0), 14), _rma((-c.diff()).clip(lower=0), 14)
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    stoch = 100 * (rsi - rsi.rolling(14).min()) / (rsi.rolling(14).max() - rsi.rolling(14).min()).replace(0, np.nan)
    d["k"] = stoch.rolling(3).mean()
    d["kd"] = d.k.rolling(3).mean()
    mid, sd = c.rolling(20).mean(), c.rolling(20).std(ddof=0)
    d["bbu"], d["bbl"] = mid + 2 * sd, mid - 2 * sd
    width = (d.bbu - d.bbl) / mid
    squeeze = (width < width.rolling(100).quantile(0.20)).astype(float)
    d["squeezed"] = squeeze.shift(1).rolling(5).max()
    ema20 = c.ewm(span=20, adjust=False).mean()
    atr20 = _rma(tr, 20)
    d["kcu"], d["kcl"] = ema20 + 1.5 * atr20, ema20 - 1.5 * atr20
    mfm = (((c - l) - (h - c)) / (h - l).replace(0, np.nan)).fillna(0)
    d["cmf"] = (mfm * v).rolling(20).sum() / v.rolling(20).sum().replace(0, np.nan)
    obv = (np.sign(c.diff()).fillna(0) * v).cumsum()
    d["bull_div"] = (l.rolling(5).min() < l.shift(5).rolling(20).min()) & (obv.rolling(5).min() > obv.shift(5).rolling(20).min())
    d["bear_div"] = (h.rolling(5).max() > h.shift(5).rolling(20).max()) & (obv.rolling(5).max() < obv.shift(5).rolling(20).max())
    d["st"] = supertrend_dir(d, _rma(tr, 10).to_numpy())
    d["relvol"] = v / d.vma.replace(0, np.nan)
    d["atr_pct"] = _pct(d.atr / c)
    ratio = (h - l).rolling(5).mean() / (h - l).rolling(50).mean().replace(0, np.nan)
    d["compression"] = 100 * ((1 - _pct(width)) + (1 - d.atr_pct) + (1 - _pct(ratio))) / 3
    push = (c - c.shift(3)) / d.atr * np.minimum(d.relvol, 5)
    d["push_up"], d["push_dn"] = push.rolling(12).max(), (-push).rolling(12).max()
    d["atr22"] = _rma(tr, 22)
    d["r20"], d["r50"] = c / c.shift(20) - 1, c / c.shift(50) - 1
    return d


def new_flags(d: pd.DataFrame, e: dict, s: int, setup: str, btc: pd.DataFrame | None, is_btc: bool) -> dict:
    i = e["i"]
    r = d.iloc[i]
    p = d.iloc[i - 1] if i else r
    sweep = setup.startswith("SW")
    st_now = d.st.to_numpy()
    f = {
        "C10": r.adx > 20 and r.di_diff * s > 0,
        "C11": (r.k > r.kd and p.k <= p.kd and p.k < 20) if s == 1 else (r.k < r.kd and p.k >= p.kd and p.k > 80),
        "C12": r.squeezed == 1 and (r.c > r.bbu if s == 1 else r.c < r.bbl),
        "C13": r.c > r.kcu if s == 1 else r.c < r.kcl,
        "C14": r.cmf * s > 0 and (r.cmf - p.cmf) * s > 0,
        "C15": bool(r.bull_div if s == 1 else r.bear_div),
        "C16": st_now[i] == s and bool((st_now[max(i - 3, 0):i] == -s).any()),
        "C17": r.relvol >= 1.5,
        "C18": (r.atr_pct <= 0.5) if setup == "R3" else (r.atr_pct >= 0.5),
        "C": r.compression >= 60,
        "D": (r.push_up if s == -1 else r.push_dn) >= 6 and (r.c - p.c) * s > 0,
        "E": False,
        "A": False, "B": False,
    }
    if btc is not None and not is_btc:
        t = d.index[i]
        if t in btc.index:
            f["E"] = (r.r20 - btc.at[t, "r20"]) * s > 0 and (r.r50 - btc.at[t, "r50"]) * s > 0
    if sweep and r.atr > 0:
        level, ext = e["level"], e["ext"]
        rng = r.h - r.l
        wick = ((r.h - max(r.o, r.c)) if s == -1 else (min(r.o, r.c) - r.l)) / rng if rng > 0 else 0.0
        depth = min(abs(ext - level) / r.atr, 1)
        vol = min(e["vol"] / 3, 1)
        inside = min(max((level - r.c) if s == -1 else (r.c - level), 0) / r.atr, 1)
        f["A"] = 100 * (depth + vol + wick + inside) / 4 >= 50
        beyond, j = 0, i
        high, low = d.h.to_numpy(), d.l.to_numpy()
        while j >= 0 and (high[j] > level if s == -1 else low[j] < level):
            beyond, j = beyond + 1, j - 1
        f["B"] = 100 * (depth + 1 / max(beyond, 1) + vol + wick + min(abs(r.c - ext) / r.atr, 1)) / 5 >= 50
    return {k: bool(v) for k, v in f.items()}


def events_sweep(d: pd.DataFrame, kind: str) -> list[dict]:
    """The baseline's sweep events, keeping the level, extreme and volume ratio for the A and B scores."""
    out = []
    for e in ls.sweeps(d, kind, 3):
        i, s = e["i"], e["dir"]
        if i + 1 >= len(d):
            continue
        stop = e["ext"] + 0.1 * e["atr"] if s == -1 else e["ext"] - 0.1 * e["atr"]
        out.append({"i": i, "fill": i + 1, "dir": s, "entry": d.o.iat[i + 1], "stop": stop, "level": e["level"], "ext": e["ext"], "vol": e["vol"]})
    return out


# ───────────── exits E7-E9 ─────────────
def run_exit_new(d: pd.DataFrame, e: dict, ex: str, coin: str) -> tuple[float, float, int]:
    o, h, l, c = d.o.to_numpy(), d.h.to_numpy(), d.l.to_numpy(), d.c.to_numpy()
    s, entry, stop = e["dir"], e["entry"], e["stop"]
    risk = (entry - stop) * s
    atr = d.atr.iat[e["i"]]
    atr22 = d.atr22.iat[e["i"]]
    slip_e, slip_x = (1.0, 2.0) if coin in ls.MAJORS else (2.0, 4.0)
    j0 = e["fill"]
    best, left, booked, stage = entry, 1.0, 0.0, 0          # booked = realised bps x fraction
    j, px, why = j0, None, "time"
    for j in range(j0, min(j0 + cl.MAX_BARS, len(d))):
        first = j == j0 and e.get("intrabar")
        if (l[j] <= stop) if s == 1 else (h[j] >= stop):
            px, why = (stop if first else (min(stop, o[j]) if s == 1 else max(stop, o[j]))), "stop"
            break
        reached = lambda mult: (h[j] >= entry + mult * risk) if s == 1 else (l[j] <= entry - mult * risk)
        if ex == "E8" and stage == 0 and reached(1):
            stage, stop = 1, max(stop, entry) if s == 1 else min(stop, entry)
        if ex == "E9":
            if stage == 0 and reached(1):
                stage, left, booked = 1, left - 0.33, booked + 0.33 * risk / entry * 1e4
                stop = max(stop, entry) if s == 1 else min(stop, entry)
            if stage == 1 and reached(2):
                stage, left, booked = 2, left - 0.33, booked + 0.33 * 2 * risk / entry * 1e4
        best = max(best, h[j]) if s == 1 else min(best, l[j])
        if ex == "E7" and atr22 > 0:
            trail = best - 3 * atr22 if s == 1 else best + 3 * atr22
        elif (ex == "E8" and stage == 1) or (ex == "E9" and stage == 2):
            trail = best - 2 * atr if s == 1 else best + 2 * atr
        else:
            continue
        stop = max(stop, trail) if s == 1 else min(stop, trail)
    if px is None:
        px = c[j]
    gross = booked + left * s * (px - entry) / entry * 1e4
    hours = max(j - j0, 0) * d.attrs.get("bar_h", 1.0)
    cost = 2 * cl.FEE + slip_e + slip_x + math.ceil(max(hours, 0.01) / 8) * 1.0
    return gross, gross - cost, j


def collect(d: pd.DataFrame, coin: str, tf: str, btc: pd.DataFrame | None) -> list[dict]:
    setups = {"SW_all": events_sweep(d, "all"), "SW_round": events_sweep(d, "round"), "R3": cl.events_r3(d),
              "PS10": cl.events_pump(d, 0.10), "PS15": cl.events_pump(d, 0.15)}
    recs = []
    for name, evs in setups.items():
        for e in evs:
            s = e["dir"]
            if s == 1 and d.bias.iat[e["i"]] <= 0:
                continue
            if (e["entry"] - e["stop"]) * s / e["entry"] < cl.MIN_RISK:
                continue
            conf = cl.confirmations(d, e["i"], s)
            rec = {"tf": tf, "setup": name, "coin": coin, "dir": s, "i": e["i"], "fill": e["fill"], "t": d.index[e["fill"]],
                   **{f"C{k + 1}": bool(conf[k]) for k in range(8)}, "score": int(sum(conf)), **new_flags(d, e, s, name, btc, coin == "BTC")}
            for ex in EXITS:
                g, n, x = (cl.run_exit if ex in cl.EXITS else run_exit_new)(d, e, ex, coin)
                rec[f"{ex}_g"], rec[f"{ex}_n"], rec[f"{ex}_x"] = np.float32(g), np.float32(n), x
            recs.append(rec)
    return recs


# ───────────── the grid ─────────────
def mask(base: pd.DataFrame, flt: str) -> np.ndarray:
    if flt == "F0":
        return np.ones(len(base), bool)
    if flt in ("S3", "S4", "S5"):
        return (base.score >= int(flt[1])).to_numpy()
    return base[flt].to_numpy(bool)


def grid(tf: str, ev: pd.DataFrame, rng: np.random.Generator) -> list[dict]:
    rows = []
    for (setup, s), base in ev.groupby(["setup", "dir"]):
        base = base.sort_values("t", kind="stable")
        for flt in FILTERS:
            if flt in ("A", "B") and not setup.startswith("SW"):
                continue
            m = mask(base, flt)
            if not m.any():
                continue
            sel = base.loc[m]
            for ex in EXITS:
                sub = sel[["coin", "dir", "fill", "part", "reg", "t", f"{ex}_n", f"{ex}_g", f"{ex}_x"]].rename(columns={f"{ex}_x": "xbar", f"{ex}_n": "net", f"{ex}_g": "gross"})
                sub = sub.loc[cl.no_overlap(sub)]
                net = sub.net.astype(float)
                row = {"variant": f"{tf}|{setup}|{'S' if s == -1 else 'L'}|{flt}|{ex}", "tf": tf, "setup": setup, "dir": int(s), "filter": flt, "exit": ex,
                       "gross_all": round(float(sub.gross.mean()), 1), "net_all": round(float(net.mean()), 1), "n_all": len(sub), "kept_frac": round(float(m.mean()), 3)}
                for p in ("train", "val", "hold"):
                    row[p] = cl.st(net[sub.part == p].to_numpy())
                tv = sub.part != "hold"
                row["bull_tv"] = cl.st(net[tv & (sub.reg > 0)].to_numpy())
                row["bear_tv"] = cl.st(net[tv & (sub.reg < 0)].to_numpy())
                ok = lambda k, n: row[k]["n"] >= n and (row[k]["mean"] or -1) > 0
                row["pass_train_val"] = ok("train", 100) and ok("val", 50)
                row["pass_regimes"] = ok("bull_tv", 30) and ok("bear_tv", 30)
                row["pass_all"] = row["pass_train_val"] and row["pass_regimes"] and ok("hold", 30)
                if row["pass_train_val"] or (row["train"]["n"] >= 100 and (row["train"]["mean"] or -1) > 0):
                    values = np.sort(net.to_numpy())
                    row["mean_without_top3"] = round(float(values[:-3].mean()), 1) if len(values) > 3 else None
                    by_coin = net.groupby(sub.coin.to_numpy()).sum()
                    total = float(net.sum())
                    row["top_coin"] = str(by_coin.idxmax())
                    row["top_coin_share"] = round(float(by_coin.max()) / total, 2) if total > 0 else None
                    row["coins_positive"] = f"{int((by_coin > 0).sum())}/{len(by_coin)}"
                    row["by_month"] = {str(k): round(float(v), 1) for k, v in net.groupby(sub.t.dt.strftime("%Y-%m").to_numpy()).mean().items()}
                if row["pass_train_val"] and row["pass_regimes"] and flt != "F0":
                    pool = base.loc[base.part != "hold", f"{ex}_n"].to_numpy(float)
                    k = int(round(row["kept_frac"] * len(pool)))
                    obs = (row["train"]["mean"] * row["train"]["n"] + row["val"]["mean"] * row["val"]["n"]) / (row["train"]["n"] + row["val"]["n"])
                    draws = np.array([pool[rng.choice(len(pool), size=k, replace=False)].mean() for _ in range(500)])
                    row["random_filter_p"] = round(float((draws >= obs).mean()), 3)
                rows.append(row)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--coins", default="", help="testing only: a comma list instead of every eligible coin")
    a = ap.parse_args()
    work = Path(a.work)
    meta = prepare_data(Path(a.store), work)
    (work / "coverage.json").write_text(json.dumps(meta, indent=1))
    coins = a.coins.split(",") if a.coins else list(meta["kept"])
    print("eligible", len(meta["kept"]), "short", len(meta["excluded_short_history"]), "gappy", len(meta["excluded_gaps"]), flush=True)
    rows, base_events = [], {}
    rng = np.random.default_rng(11)
    for tf in TFS:
        btc = load(work, "BTC", tf)
        daily = btc.c.resample("1D").last().dropna()
        reg = np.sign(daily - daily.rolling(50).mean())
        reg.index = reg.index + pd.Timedelta("1D")
        frames = []
        for n, coin in enumerate(coins):
            recs = collect(load(work, coin, tf), coin, tf, btc[["r20", "r50"]])
            if recs:
                frames.append(pd.DataFrame(recs))
            if n % 25 == 0:
                print(tf, n, "/", len(coins), flush=True)
        if not frames:
            continue
        ev = pd.concat(frames, ignore_index=True)
        del frames
        ev["part"] = cl.split(ev["t"])
        ev["reg"] = reg.reindex(ev["t"].dt.floor("1D")).to_numpy()
        ev[["setup", "coin", "dir", "t", "part", "reg"]].to_pickle(work / f"events_{tf}.pkl")
        base_events[tf] = {f"{k[0]}_{'S' if k[1] == -1 else 'L'}": int(v) for k, v in ev.groupby(["setup", "dir"]).size().items()}
        print(tf, "events", len(ev), flush=True)
        rows += grid(tf, ev, rng)
        del ev
        (work / f"rows_upto_{tf}.json").write_text(json.dumps(rows, default=str))
        print(tf, "grid done", len(rows), flush=True)
    trials = np.array([r["train"].get("sr", 0.0) or 0.0 for r in rows if r["train"]["n"] >= 30])
    for r in rows:
        r["train_dsr"] = round(ls.dsr(r["train"].get("sr", 0.0) or 0.0, r["train"]["n"], trials), 3) if r["train"]["n"] > 2 else None
        r["qualifies"] = bool(r["pass_all"] and (r["train_dsr"] or 0) > 0.95 and r.get("random_filter_p", 1) < 0.05
                              and (r.get("mean_without_top3") or -1) > 0 and r.get("top_coin_share") is not None and r["top_coin_share"] <= 0.25)
    rows.sort(key=lambda r: (not r["qualifies"], not r["pass_all"], not r["pass_train_val"], -(r["train"]["mean"] or -999)))
    summary = {"variants": len(rows), "pass_train_val": sum(r["pass_train_val"] for r in rows),
               "pass_train_val_regimes": sum(r["pass_train_val"] and r["pass_regimes"] for r in rows),
               "pass_all_incl_holdout": [r["variant"] for r in rows if r["pass_all"]], "qualify": [r["variant"] for r in rows if r["qualifies"]],
               "max_train_dsr_n100": max([(r["train_dsr"] or 0) for r in rows if r["train"]["n"] >= 100] or [0]),
               "base_events": base_events, "coins": len(coins)}
    Path(a.out).write_text(json.dumps({"summary": summary, "coverage": meta, "rows": rows}, default=str))
    print(json.dumps(summary, default=str, indent=1), flush=True)


if __name__ == "__main__":
    main()
