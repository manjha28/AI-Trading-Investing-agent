"""EPES evaluation: the frozen pass rules applied to the collected trades. Written before any EPES result was looked at.

    PYTHONPATH=. python -m app.delta_lab.epes_report --work <dir> --out ../reports/epes            # train and validation only
    ... --include-holdout      # ONLY after prachi has explicitly approved holdout access

The primary random benchmark is "strict" (confirmed lower high, identical stop), for "beats random" and for the squeeze test.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

from . import epes as e

PRIMARY = "strict"
MINIMUM = {"train": 40, "val": 15, "hold": 15}
DRAWS = 10_000


def dsr(sr: float, n: int, trials: np.ndarray, skew: float, kurt: float) -> float:
    """Deflated Sharpe (Bailey and Lopez de Prado), the same formula as the earlier labs."""
    nd = NormalDist()
    k = max(len(trials), 2)
    var = float(np.var(trials)) or 1e-9
    g = 0.5772156649
    sr0 = math.sqrt(var) * ((1 - g) * nd.inv_cdf(1 - 1 / k) + g * nd.inv_cdf(1 - 1 / (k * math.e)))
    den = math.sqrt(max(1 - skew * sr + (kurt - 1) / 4 * sr * sr, 1e-9))
    return nd.cdf((sr - sr0) * math.sqrt(max(n - 1, 1)) / den)


def cluster_bootstrap(values: np.ndarray, groups: np.ndarray, rng: np.random.Generator) -> dict:
    """Resample whole clusters. `values` holds one number per event."""
    if len(values) < 2:
        return {"mean": None, "ci90": None, "p_not_above_zero": None}
    keys, index = np.unique(groups, return_inverse=True)
    total, count = np.bincount(index, weights=values), np.bincount(index)
    pick = rng.integers(0, len(keys), size=(DRAWS, len(keys)))
    means = total[pick].sum(axis=1) / count[pick].sum(axis=1)
    return {"mean": round(float(values.mean()), 3), "ci90": [round(float(np.percentile(means, 5)), 3), round(float(np.percentile(means, 95)), 3)],
            "p_not_above_zero": round(float((means <= 0).mean()), 4)}


def stats(d: pd.DataFrame) -> dict:
    if d.empty:
        return {"n": 0, "mean": None}
    x = d.net_pct.to_numpy(float)
    pos, neg = x[x > 0].sum(), -x[x < 0].sum()
    down = x[x < 0]
    curve = (d.sort_values("exit_t").r.to_numpy(float) * e.RISK_SIZE).cumsum()
    drawdown = float((np.maximum.accumulate(np.r_[0, curve])[1:] - curve).max()) if len(curve) else 0.0
    return {"n": len(x), "mean": round(float(x.mean()), 2), "median": round(float(np.median(x)), 2), "win_pct": round(float((x > 0).mean() * 100), 1),
            "profit_factor": round(float(pos / neg), 2) if neg > 0 else None, "worst": round(float(x.min()), 1),
            "sharpe_per_trade": round(float(x.mean() / x.std()), 4) if len(x) > 1 and x.std() > 0 else 0.0,
            "sortino_per_trade": round(float(x.mean() / down.std()), 3) if len(down) > 1 and down.std() > 0 else None,
            "max_drawdown_pct_equity_050": round(drawdown * 100, 2), "max_drawdown_pct_equity_025": round(drawdown * 50, 2),
            "mean_without_top3": round(float(np.sort(x)[:-3].mean()), 2) if len(x) > 3 else None,
            "funding_pct": round(float(d.funding_pct.mean()), 3), "fees_pct": round(float(d.fees_pct.mean()), 3), "slippage_pct": round(float(d.slip_pct.mean()), 3),
            "hold_hours": round(float(d.hold_h.mean()), 1), "stop_out_pct": round(float((d.reason == "stop").mean() * 100), 1)}


def paired(trades: pd.DataFrame, bench: pd.DataFrame, rng: np.random.Generator) -> dict:
    """Each event's random draws become one number; the strategy is compared with its own event's number."""
    if trades.empty or bench.empty:
        return {"events_paired": 0, "events_without_benchmark": len(trades), "mean_difference": None}
    rnd = bench.groupby("id").net_pct.mean()
    m = trades[trades.id.isin(rnd.index)]
    diff = m.net_pct.to_numpy(float) - rnd.reindex(m.id).to_numpy(float)
    return {"events_paired": len(m), "events_without_benchmark": int(len(trades) - len(m)), "mean_difference": round(float(diff.mean()), 3) if len(diff) else None,
            "random_mean": round(float(rnd.reindex(m.id).mean()), 2) if len(m) else None, "by_event": cluster_bootstrap(diff, m.id.to_numpy(), rng),
            "same_day_clusters": cluster_bootstrap(diff, m["T"].dt.strftime("%Y-%m-%d").to_numpy(), rng)}


def squeeze(trades: pd.DataFrame, bench: pd.DataFrame, rng: np.random.Generator) -> dict:
    """trades and bench: one exit's rows (the price path after entry does not depend on the exit)."""
    n = len(trades)
    if not n:
        return {"entries": 0, "verdict": "insufficient evidence (no entries)"}
    out: dict = {"entries": n, "full_7d_window": int(trades.full_window.sum()), "mae_mean_pct": round(float(trades.mae_pct.mean()), 2),
                 "mae_max_pct": round(float(trades.mae_pct.max()), 1), "hours_to_mae": round(float(trades.hours_to_mae.mean()), 1),
                 "mfe_mean_pct": round(float(trades.mfe_pct.mean()), 2), "fall_already_gone_pct": round(float(trades.fall_gone_pct.dropna().mean()), 1),
                 "stopped_then_reached_1r_pct": round(float(trades.stop_then_1r.mean() * 100), 1)}
    rnd = bench[bench.id.isin(trades.id)] if not bench.empty else bench
    out["events_with_random"] = int(rnd.id.nunique()) if not rnd.empty else 0
    for p in (10, 20, 30, 50):
        for kind in ("any", "before_1r"):
            col = f"up{p}_{kind}"
            out[col] = round(float(trades[col].mean() * 100), 1)
            if not rnd.empty:
                per_event = rnd.groupby("id")[col].mean()
                out[f"random_{col}"] = round(float(per_event.mean() * 100), 1)
                if col == "up20_before_1r":
                    out["random_up20_ci90"] = cluster_bootstrap(per_event.to_numpy(float) * 100, per_event.index.to_numpy(), rng)["ci90"]
    mine, theirs = out["up20_before_1r"], out.get("random_up20_before_1r")
    if n < 30 or out["events_with_random"] < 30 or theirs is None:
        out["verdict"] = "insufficient evidence (fewer than 30 entries with a benchmark)"
    else:
        out["verdict"] = "avoids squeeze exposure" if mine < 10 and mine <= 0.5 * theirs else "does not avoid squeeze exposure"
    return out


def groups(trades: pd.DataFrame) -> dict:
    out: dict = {}
    for name in ("liquidity", "history_total", "history_before", "pump_size", "btc_regime", "btc_volatility", "quarter", "symbol_state"):
        out[name] = {str(k): {"n": len(g), "mean": round(float(g.net_pct.mean()), 2), "up20_before_1r_pct": round(float(g.up20_before_1r.mean() * 100), 1),
                              "mae_mean_pct": round(float(g.mae_pct.mean()), 1), "too_small": len(g) < 30} for k, g in trades.groupby(name)}
    return out


def label(t: pd.DataFrame, history: dict, regime: pd.DataFrame, prods: dict) -> pd.DataFrame:
    if t.empty:
        return t
    span = lambda d: "over 12 months" if d > 365 else ("3-12 months" if d >= 90 else "under 3 months")
    t = t.copy()
    t["liquidity"] = pd.cut(t.usd24h, [-1, 2e6, 2e7, np.inf], labels=["under $2m", "$2-20m", "over $20m"]).astype(str)
    t["history_total"] = t.symbol.map(lambda s: span(history.get(s, 0)))
    t["history_before"] = t.history_before_days.map(span)
    t["pump_size"] = pd.cut(t.gain24.astype(float).fillna(-9), [-10, 1, 2, 4, np.inf], labels=["under +100%", "+100-200%", "+200-400%", "over +400%"]).astype(str)
    at = regime.reindex(t["T"], method="ffill")
    t["btc_regime"], t["btc_volatility"] = at.regime.to_numpy(), at.vol.to_numpy()
    t["quarter"] = t["T"].dt.year.astype(str) + "-Q" + t["T"].dt.quarter.astype(str)
    t["symbol_state"] = t.symbol.map(lambda s: "delisted" if prods[s]["expired"] else "live")
    return t


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--include-holdout", action="store_true")
    a = ap.parse_args()
    work, out = Path(a.work), Path(a.out)
    stages = ["train_val"] + (["holdout"] if a.include_holdout else [])
    splits = ("train", "val") + (("hold",) if a.include_holdout else ())
    read = lambda kind: pd.concat([pd.read_pickle(work / f"{kind}_{s}.pkl") for s in stages], ignore_index=True)
    trades, bench, info = read("trades"), read("bench"), read("info")
    prods = e.products(work)
    coverage = pd.read_csv(out / "data_coverage.csv")
    history = dict(zip(coverage.symbol, coverage.days_of_candles))
    btc = e.load("BTCUSD", prods["BTCUSD"])["h1"].c.resample("1D").last().dropna()
    if not a.include_holdout:                                          # regime labels must not be set with holdout-period prices either
        limits = json.loads((work / "boundaries.json").read_text())
        btc = btc[btc.index + pd.Timedelta("1D") <= min(pd.Timestamp(v["val"]) for v in limits.values() if v["val"] != "None")]
    r30 = btc / btc.shift(30) - 1
    vol = btc.pct_change().rolling(30).std()
    regime = pd.DataFrame({"regime": np.where(r30 > 0.10, "bull", np.where(r30 < -0.10, "bear", "sideways")), "vol": np.where(vol > vol.median(), "high", "low")}, index=btc.index + pd.Timedelta("1D"))
    trades = label(trades, history, regime, prods)
    rng = np.random.default_rng(23)
    versions = []
    empty = pd.DataFrame(columns=["def", "tf", "exit", "score", "split", "net_pct", "id"])
    for d in e.DEFS:
        for tf in e.TFS:
            for exit_name in e.EXITS:
                at = lambda f, kind: f[(f["def"] == d) & (f.tf == tf) & (f.exit == exit_name) & (f.kind == kind)] if not f.empty else f
                rnd = {kind: at(bench, kind) for kind in ("strict", "causal", "after_peak", "borrowed")}
                for score in e.SCORES:
                    t = trades[(trades["def"] == d) & (trades.tf == tf) & (trades.exit == exit_name) & (trades.score == score)] if not trades.empty else empty
                    row: dict = {"version": f"{d}|{tf}|{exit_name}|{score}", "def": d, "tf": tf, "exit": exit_name, "score": score}
                    for s in splits:
                        part = t[t.split == s]
                        row[s] = stats(part)
                        row[f"{s}_vs_primary"] = paired(part, rnd[PRIMARY][rnd[PRIMARY].split == s], rng)
                    row["all"] = stats(t)
                    borrowed = rnd["borrowed"][rnd["borrowed"].score == score] if not rnd["borrowed"].empty else rnd["borrowed"]
                    row["diagnostics"] = {"causal": paired(t, rnd["causal"], rng), "after_peak": paired(t, rnd["after_peak"], rng), "borrowed_uses_later_information": paired(t, borrowed, rng),
                                          "broad_all_pumps_random_mean": round(float(rnd["causal"].net_pct.mean()), 2) if len(rnd["causal"]) else None}
                    if len(t):
                        total = float(t.r.sum())
                        row["top_coin_share"] = round(float(t.groupby("symbol").r.sum().max() / total), 2) if total > 0 else None
                    row["insufficient_evidence"] = any(row[s]["n"] < MINIMUM[s] or row[f"{s}_vs_primary"]["events_paired"] < MINIMUM[s] for s in splits)
                    versions.append(row)
    sharpe = np.array([v["train"].get("sharpe_per_trade", 0.0) for v in versions if v["train"]["n"] >= 3])
    for v in versions:
        x = trades[(trades["def"] == v["def"]) & (trades.tf == v["tf"]) & (trades.exit == v["exit"]) & (trades.score == v["score"]) & (trades.split == "train")].net_pct if not trades.empty else []
        v["dsr"] = round(dsr(v["train"]["sharpe_per_trade"], len(x), sharpe, float(pd.Series(x).skew() or 0), float(pd.Series(x).kurt() or 0) + 3), 3) if len(x) > 3 else None
        checks = {"enough": not v["insufficient_evidence"], "net_positive": all((v[s]["mean"] or -1) > 0 for s in splits),
                  "beats_random_train_val": all((v[f"{s}_vs_primary"]["mean_difference"] or -1) > 0 for s in ("train", "val")),
                  "without_top3": (v["all"].get("mean_without_top3") or -1) > 0, "coin_concentration": v.get("top_coin_share") is not None and v["top_coin_share"] <= 0.30,
                  "deflated_sharpe": (v["dsr"] or 0) > 0.95}
        v["checks"] = checks
        v["verdict"] = ("holdout not accessed" if not a.include_holdout else ("insufficient evidence" if not checks["enough"] else ("pass" if all(checks.values()) else "fail")))
    squeezes, grouped, counts = {}, {}, {}
    for d in e.DEFS:
        for tf in e.TFS:
            ev = info[(info["def"] == d) & (info.tf == tf)]
            counts[f"{d}|{tf}"] = {"pump_events": int(ev.id.nunique()), "instruments": int(ev.symbol.nunique()), "entries_A": int(ev.entry_A.sum()), "entries_B": int(ev.entry_B.sum()),
                                   "eligible_primary_draw_bars": int(ev.eligible_strict.sum()), "events_without_primary_bars": int((ev.eligible_strict == 0).sum()),
                                   "pump_events_by_history": {k: int(v) for k, v in ev.symbol.map(lambda s: "over 12 months" if history.get(s, 0) > 365 else ("3-12 months" if history.get(s, 0) >= 90 else "under 3 months")).value_counts().items()}}
            strict = bench[(bench["def"] == d) & (bench.tf == tf) & (bench.kind == PRIMARY) & (bench.exit == "X1")] if not bench.empty else bench
            for score in e.SCORES:
                t = trades[(trades["def"] == d) & (trades.tf == tf) & (trades.exit == "X1") & (trades.score == score)] if not trades.empty else empty
                squeezes[f"{d}|{tf}|{score}"] = squeeze(t, strict, rng)
                if len(t):
                    grouped[f"{d}|{tf}|{score}"] = groups(t)
    result = {"splits_included": list(splits), "primary_benchmark": PRIMARY, "versions": versions, "squeeze": squeezes, "groups": grouped, "counts": counts}
    name = "strategy_results.json" if a.include_holdout else "strategy_results_train_val.json"
    (out / name).write_text(json.dumps(result, default=str, indent=1))
    trades.to_csv(out / ("trade_level_results.csv" if a.include_holdout else "trade_level_results_train_val.csv"), index=False)
    print("versions", len(versions), "written", name)


if __name__ == "__main__":
    main()
