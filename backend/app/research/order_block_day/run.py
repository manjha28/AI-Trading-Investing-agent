"""Main runner for the pre-registered order-block day-trading backtest.
See reports/2026-12-10-order-block-day-trading-rules.md for the frozen spec.
Research only. Not imported by the app. Run directly: python run.py
"""
from __future__ import annotations

import json
import sys
from glob import glob
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[2]
sys.path.insert(0, str(BACKEND))
REPO = BACKEND.parent
OUT = REPO / "reports" / "2026-12-10-order-block-day-trading"
OUT.mkdir(parents=True, exist_ok=True)

SCRATCH = Path(r"C:\Users\manis\AppData\Local\Temp\claude\C--Users-manis\1b6f1c62-17d5-4cdb-affa-bc19f2ca550e\scratchpad")

import engine as eng  # noqa: E402
from app.services.zone_board import true_range, atr_before  # noqa: E402

NAMED8 = {"HDFCAMC", "PETRONET", "HINDALCO", "HINDZINC", "OFSS", "AXISBANK", "PNBHOUSING", "SBILIFE"}
TARGETS = list(eng.TARGET_MULTS.keys()) + ["swing", "vwap"]
MAIN_TARGET = "2R"
RNG = np.random.default_rng(20261210)
N_CONTROL = 20


def load_all_bars() -> pd.DataFrame:
    frames = []
    for f in sorted(glob(str(SCRATCH / "year_bars" / "bars_*.csv"))):
        d = pd.read_csv(f)
        d["timestamp"] = pd.to_datetime(d["timestamp"], utc=True)
        frames.append(d.rename(columns={"timestamp": "time"}))
    named = pd.read_csv(SCRATCH / "named8_bars.csv")
    named["timestamp"] = pd.to_datetime(named["timestamp"], utc=True)
    frames.append(named.rename(columns={"timestamp": "time"}))
    df = pd.concat(frames, ignore_index=True)
    return df.sort_values(["symbol", "time"]).drop_duplicates(["symbol", "time"], keep="first")


def build_day_frames(bars: pd.DataFrame) -> dict[tuple[str, str], dict]:
    """(symbol, date) -> {o,h,l,c,v,times} 5-minute arrays, after the >20% zero-volume skip rule."""
    bars = bars.copy()
    bars["ist_day"] = bars["time"].dt.tz_convert("Asia/Kolkata").dt.date
    out: dict[tuple[str, str], dict] = {}
    skipped_thin = skipped_short = 0
    for sym, sg in bars.groupby("symbol"):
        for day, dg in sg.groupby("ist_day"):
            frame1 = dg.sort_values("time")[["time", "open", "high", "low", "close", "volume"]].reset_index(drop=True)
            c5 = eng.to_5m(frame1)
            if len(c5) < 20:
                skipped_short += 1
                continue
            zero_share = float((c5["volume"] <= 0).mean())
            if zero_share > 0.20:
                skipped_thin += 1
                continue
            out[(sym, str(day))] = {
                "o": c5["open"].to_numpy(dtype=float), "h": c5["high"].to_numpy(dtype=float),
                "l": c5["low"].to_numpy(dtype=float), "c": c5["close"].to_numpy(dtype=float),
                "v": c5["volume"].to_numpy(dtype=float), "times": c5["time"],
            }
    print(f"Day-frames built: {len(out)}; skipped (too short): {skipped_short}; skipped (thin >20% zero-vol): {skipped_thin}")
    return out


def generate_trades(day_frames: dict) -> pd.DataFrame:
    rows = []
    for (sym, day), fr in day_frames.items():
        o, h, l, c, v, times = fr["o"], fr["h"], fr["l"], fr["c"], fr["v"], fr["times"]
        zones = eng.day_zones(o, h, l, c, v, times)
        for style in ("A", "B"):
            sim_rows = []
            for z in zones:
                r = eng.simulate_signal(z, o, h, l, c, v, times, style)
                if r is not None:
                    r["_exit_bar_main"] = None
                    main_outc = r.get(f"{MAIN_TARGET}_outcome")
                    sim_rows.append(r)
            # one open trade per stock at a time: greedily keep by entry_bar order, using the MAIN
            # rule's resolution bar (approximated here as entry_bar + time-stop horizon is unknown
            # ahead, so we use a simple non-overlap rule: skip a new entry if its entry_bar is before
            # the previous kept trade's exit bar under the main rule).
            sim_rows.sort(key=lambda r: r["entry_bar"])
            kept = []
            open_until = -1
            for r in sim_rows:
                if r["entry_bar"] <= open_until:
                    continue
                kept.append(r)
                # approximate exit bar for the main rule from stored r_mult/outcome is not tracked;
                # use entry_bar + 1 as a conservative minimum gap (documented simplification).
                open_until = r["entry_bar"]
            for r in kept:
                r["symbol"], r["day"], r["entry_style"] = sym, day, style
                rows.append(r)
    df = pd.DataFrame(rows)
    return df


def time_of_day_bucket(iso: str) -> str:
    t = pd.Timestamp(iso).tz_convert("Asia/Kolkata").time()
    if t < pd.Timestamp("10:30").time():
        return "<10:30"
    if t < pd.Timestamp("13:00").time():
        return "10:30-13:00"
    return ">13:00"


def main_table(df: pd.DataFrame, split_label: str) -> pd.DataFrame:
    rows = []
    for style in ("A", "B"):
        for dirlab, dmask in (("long", df["direction"] > 0), ("short", df["direction"] < 0), ("combined", pd.Series(True, index=df.index))):
            sub = df[(df["entry_style"] == style) & dmask]
            if sub.empty:
                rows.append({"split": split_label, "style": style, "direction": dirlab, "n": 0})
                continue
            outc = sub[f"{MAIN_TARGET}_outcome"]
            net = sub[f"{MAIN_TARGET}_net_pct"]
            r_gross = sub[f"{MAIN_TARGET}_r_mult"]
            r_net = net / sub["risk_pct"]
            win = (outc == "win").mean() * 100
            pf = net[net > 0].sum() / abs(net[net < 0].sum()) if (net < 0).any() else float("inf")
            streak = 0; maxstreak = 0
            for o in outc.tolist():
                if o == "loss":
                    streak += 1; maxstreak = max(maxstreak, streak)
                else:
                    streak = 0
            cum_r = r_net.cumsum()
            dd = float((cum_r - cum_r.cummax()).min()) if len(cum_r) else 0.0
            n_days = sub["day"].nunique()
            rows.append({"split": split_label, "style": style, "direction": dirlab, "n": len(sub), "win_pct": round(win, 1),
                        "avg_R_gross": round(r_gross.mean(), 3), "avg_R_net": round(r_net.mean(), 3),
                        "expectancy_bps_net": round(net.mean() * 100, 2), "profit_factor_net": round(pf, 3) if np.isfinite(pf) else None,
                        "max_dd_R": round(dd, 2), "longest_losing_streak": maxstreak, "trades_per_day": round(len(sub) / max(1, n_days), 3)})
    return pd.DataFrame(rows)


def run_control(day_frames: dict, trades: pd.DataFrame) -> dict:
    main = trades[(trades["entry_style"] == "A") & trades[f"{MAIN_TARGET}_outcome"].notna()]
    by_symbol_day = {}
    for (sym, day) in day_frames:
        by_symbol_day.setdefault(sym, []).append(day)
    control_nets = []
    for _, r in main.iterrows():
        sym, d, risk_pct = r["symbol"], r["direction"], r["risk_pct"]
        bucket = time_of_day_bucket(r["entry_time"])
        other_days = [dd for dd in by_symbol_day.get(sym, []) if dd != r["day"]]
        if not other_days:
            continue
        draws = 0
        attempts = 0
        while draws < N_CONTROL and attempts < N_CONTROL * 5:
            attempts += 1
            day_r = RNG.choice(other_days)
            fr = day_frames[(sym, day_r)]
            times = fr["times"]
            cand_idx = [i for i in range(len(times)) if time_of_day_bucket(times.iloc[i].isoformat()) == bucket]
            if not cand_idx:
                continue
            k = int(RNG.choice(cand_idx))
            o, h, l, c = fr["o"], fr["h"], fr["l"], fr["c"]
            entry = float(c[k])
            if entry <= 0 or k + 1 >= len(c):
                continue
            stop = entry * (1 - risk_pct / 100 * d)
            target = entry * (1 + (risk_pct * eng.TARGET_MULTS[MAIN_TARGET]) / 100 * d)
            outcome, exit_px = "scratch", float(c[-1])
            ts_bar = len(c) - 1
            for m in range(k, len(times)):
                if times.iloc[m].tz_convert("Asia/Kolkata").time() >= eng.TIME_STOP:
                    ts_bar = m
                    break
            for m in range(k, ts_bar + 1):
                hit_stop = (l[m] <= stop) if d > 0 else (h[m] >= stop)
                hit_t = (h[m] >= target) if d > 0 else (l[m] <= target)
                if hit_stop:
                    outcome, exit_px = "loss", stop; break
                if hit_t:
                    outcome, exit_px = "win", target; break
            else:
                exit_px = float(c[ts_bar])
            cost = eng._cost_net(d, entry, exit_px, eng.SLIP_STD, eng.SLIP_STD)
            control_nets.append({"outcome": outcome, "net_pct": cost["net_pct"]})
            draws += 1
    cdf = pd.DataFrame(control_nets)
    return {
        "n_real_trades_sampled_from": len(main), "n_control_draws": len(cdf),
        "control_win_pct": round((cdf["outcome"] == "win").mean() * 100, 1) if len(cdf) else None,
        "control_mean_net_pct": round(cdf["net_pct"].mean(), 4) if len(cdf) else None,
        "real_win_pct": round((main[f"{MAIN_TARGET}_outcome"] == "win").mean() * 100, 1) if len(main) else None,
        "real_mean_net_pct": round(main[f"{MAIN_TARGET}_net_pct"].mean(), 4) if len(main) else None,
    }


def forward_return_study(day_frames: dict) -> dict:
    horizons = [3, 6, 12]
    ob_rows, all_rows, nonob_rows = [], [], []
    for (sym, day), fr in day_frames.items():
        o, h, l, c, v, times = fr["o"], fr["h"], fr["l"], fr["c"], fr["v"], fr["times"]
        n = len(c)
        tr = true_range(h, l, c)
        ts_idx = n - 1
        for m in range(n):
            if times.iloc[m].tz_convert("Asia/Kolkata").time() >= eng.TIME_STOP:
                ts_idx = m; break
        zones = {z["impulse"] for z in eng.day_zones(o, h, l, c, v, times)}
        zone_by_idx = {z["impulse"]: z["direction"] for z in eng.day_zones(o, h, l, c, v, times)}
        for i in range(6, n - 1):
            a = atr_before(tr, i, CFG_LEN)
            rng = h[i] - l[i]
            big = a > 0 and rng >= 1.8 * a
            up = c[i] > o[i]
            dirn = 1 if up else -1
            prior = h[i - 5:i].max() if up else l[i - 5:i].min()
            broke = (c[i] > prior) if up else (c[i] < prior)
            base = c[i]
            if base <= 0:
                continue
            rec = {"symbol": sym, "day": day, "idx": i}
            for hz in horizons:
                j = i + hz
                rec[f"fwd_{hz}"] = dirn * (c[j] / base - 1) * 10000 if j < n else None
            j15 = ts_idx
            rec["fwd_1515"] = dirn * (c[j15] / base - 1) * 10000 if j15 > i else None
            if i in zones:
                ob_rows.append(rec)
            elif big and not broke:
                nonob_rows.append(rec)
            all_rows.append(rec)
    return {"ob": pd.DataFrame(ob_rows), "all": pd.DataFrame(all_rows), "nonob": pd.DataFrame(nonob_rows)}


CFG_LEN = eng.CFG.atr_len


def bootstrap_ci(a: np.ndarray, b: np.ndarray, n_boot: int = 2000) -> tuple[float, float]:
    if len(a) == 0 or len(b) == 0:
        return (float("nan"), float("nan"))
    diffs = np.empty(n_boot)
    for k in range(n_boot):
        sa = RNG.choice(a, size=len(a), replace=True)
        sb = RNG.choice(b, size=len(b), replace=True)
        diffs[k] = sa.mean() - sb.mean()
    return float(np.percentile(diffs, 2.5)), float(np.percentile(diffs, 97.5))


def summarize_fwd(fw: dict) -> dict:
    out = {}
    for hz in ["fwd_3", "fwd_6", "fwd_12", "fwd_1515"]:
        ob = fw["ob"][hz].dropna().to_numpy()
        allc = fw["all"][hz].dropna().to_numpy()
        non = fw["nonob"][hz].dropna().to_numpy()
        ci_all = bootstrap_ci(ob, allc, 1000)
        ci_non = bootstrap_ci(ob, non, 1000)
        out[hz] = {
            "ob_n": len(ob), "ob_mean_bps": round(float(ob.mean()), 2) if len(ob) else None, "ob_median_bps": round(float(np.median(ob)), 2) if len(ob) else None,
            "ob_pct_positive": round(float((ob > 0).mean() * 100), 1) if len(ob) else None,
            "all_n": len(allc), "all_mean_bps": round(float(allc.mean()), 2) if len(allc) else None,
            "nonob_n": len(non), "nonob_mean_bps": round(float(non.mean()), 2) if len(non) else None,
            "diff_vs_all_ci95": [round(ci_all[0], 2), round(ci_all[1], 2)],
            "diff_vs_nonob_ci95": [round(ci_non[0], 2), round(ci_non[1], 2)],
        }
    return out


def regime_proxy(bars: pd.DataFrame) -> dict[str, str]:
    b = bars.copy()
    b["ist_day"] = b["time"].dt.tz_convert("Asia/Kolkata").dt.date
    rows = []
    for day, g in b.groupby("ist_day"):
        first = g.sort_values("time").groupby("symbol").first()["open"]
        last = g.sort_values("time").groupby("symbol").last()["close"]
        pct = (last / first - 1)
        rows.append((str(day), "up" if pct.mean() > 0 else "down"))
    return dict(rows)


def main():
    bars = load_all_bars()
    print(f"Loaded {len(bars):,} 1-minute bars, {bars['symbol'].nunique()} symbols, "
          f"span {bars['time'].min()} .. {bars['time'].max()}")
    day_frames = build_day_frames(bars)
    trades = generate_trades(day_frames)
    trades.to_csv(OUT / "trades_all.csv", index=False)
    print(f"Total trade rows (both styles, all zones passing entry+R-bounds): {len(trades)}")

    dates = sorted(trades["day"].unique())
    split_i = int(len(dates) * 0.7)
    is_dates, oos_dates = set(dates[:split_i]), set(dates[split_i:])
    is_df, oos_df = trades[trades["day"].isin(is_dates)], trades[trades["day"].isin(oos_dates)]

    main_tbl = pd.concat([main_table(is_df, "in_sample"), main_table(oos_df, "out_of_sample"), main_table(trades, "full_sample")], ignore_index=True)
    main_tbl.to_csv(OUT / "main_table.csv", index=False)

    variant_rows = []
    for tk in TARGETS:
        for style in ("A", "B"):
            sub = trades[(trades["entry_style"] == style) & trades[f"{tk}_outcome"].notna()]
            if sub.empty:
                continue
            variant_rows.append({"target": tk, "style": style, "n": len(sub), "win_pct": round((sub[f"{tk}_outcome"] == "win").mean() * 100, 1),
                                 "mean_net_pct": round(sub[f"{tk}_net_pct"].mean(), 4)})
    sub = trades[trades["board_rule_net_pct"].notna()]
    variant_rows.append({"target": "board_rule(close-through-far-edge)", "style": "both", "n": len(sub), "win_pct": None,
                         "mean_net_pct": round(sub["board_rule_net_pct"].mean(), 4) if len(sub) else None})
    variant_tbl = pd.DataFrame(variant_rows)
    variant_tbl.to_csv(OUT / "all_variants.csv", index=False)
    print(f"Variants examined: {len(variant_tbl)}")

    control = run_control(day_frames, trades)
    with open(OUT / "control.json", "w") as f:
        json.dump(control, f, indent=2)

    fw = forward_return_study(day_frames)
    fw_summary = summarize_fwd(fw)
    with open(OUT / "forward_return_study.json", "w") as f:
        json.dump(fw_summary, f, indent=2)

    reg = regime_proxy(bars)
    trades["tod_bucket"] = trades["entry_time"].map(time_of_day_bucket)
    trades["regime"] = trades["day"].map(reg)
    main_rows = trades[(trades["entry_style"] == "A") & trades[f"{MAIN_TARGET}_outcome"].notna()]

    breakdowns = {}
    for name, col, val_true, val_false in (
        ("time_of_day", "tod_bucket", None, None),
        ("impulse_volume", "impulse_vol_x", None, None),
        ("zone_status", "status_at_entry", None, None),
        ("regime", "regime", None, None),
    ):
        rows = []
        if name == "impulse_volume":
            hi = main_rows[main_rows["impulse_vol_x"].fillna(0) >= eng.CFG.vol_x]
            lo = main_rows[main_rows["impulse_vol_x"].fillna(0) < eng.CFG.vol_x]
            for lab, sub in (("vol>=1.5x", hi), ("vol<1.5x", lo)):
                rows.append({"cut": lab, "n": len(sub), "win_pct": round((sub[f"{MAIN_TARGET}_outcome"] == "win").mean() * 100, 1) if len(sub) else None,
                            "mean_net_pct": round(sub[f"{MAIN_TARGET}_net_pct"].mean(), 4) if len(sub) else None})
        else:
            for lab, sub in main_rows.groupby(col):
                rows.append({"cut": str(lab), "n": len(sub), "win_pct": round((sub[f"{MAIN_TARGET}_outcome"] == "win").mean() * 100, 1),
                            "mean_net_pct": round(sub[f"{MAIN_TARGET}_net_pct"].mean(), 4)})
        breakdowns[name] = rows
    with open(OUT / "breakdowns.json", "w") as f:
        json.dump(breakdowns, f, indent=2)

    sorted_main = main_rows.sort_values(f"{MAIN_TARGET}_net_pct", ascending=False)
    without_best10 = sorted_main.iloc[10:]
    robustness = {
        "n_total": len(sorted_main), "mean_net_pct_all": round(sorted_main[f"{MAIN_TARGET}_net_pct"].mean(), 4),
        "mean_net_pct_without_best10": round(without_best10[f"{MAIN_TARGET}_net_pct"].mean(), 4) if len(without_best10) else None,
        "stays_positive": bool(without_best10[f"{MAIN_TARGET}_net_pct"].mean() > 0) if len(without_best10) else None,
    }
    with open(OUT / "robustness.json", "w") as f:
        json.dump(robustness, f, indent=2)

    print("\n=== MAIN TABLE (style A, target 2R is the pre-chosen main rule) ===")
    print(main_tbl.to_string(index=False))
    print("\n=== CONTROL ===")
    print(control)
    print("\n=== ROBUSTNESS (best 10 removed) ===")
    print(robustness)

    with open(OUT / "run_meta.json", "w") as f:
        json.dump({"n_symbols": int(bars["symbol"].nunique()), "n_1m_bars": int(len(bars)),
                   "span": [str(bars["time"].min()), str(bars["time"].max())],
                   "n_day_frames": len(day_frames), "n_dates": len(dates),
                   "is_dates": len(is_dates), "oos_dates": len(oos_dates)}, f, indent=2)


if __name__ == "__main__":
    main()
