"""The wider engine model, 0.3: learns from the engine replay (every input of the recommendation engine on past dates, see replay.py).

Two questions per horizon, each its own logistic model on the same inputs:
  beat  will the stock beat that day's median stock after 0.3% costs over 15 / 60 / 250 sessions (the number the report shows, as before)
  card  when the card had a trade plan and it filled: will it reach the first target before the stop (the card's own plan, backtested exactly as the card is)
Inputs: each stock input is ranked among that day's stocks (0 to 1), so a model learnt in 2013 reads a 2026 stock the same way. An input that is unknown sits at the middle (0.5)
and its family's "missing" flag is set, so unknown never reads as low or high. The market's reading (regime, breadth, NIFTY's 3-month return) is the same for every stock on a day,
so it enters only through how it changes the weight of a few stock inputs (interactions).
Testing: walk-forward by year. Each test year is scored by a model trained only on rows whose outcome was known before that year began (the horizon is left as a gap), and on all
of that year's rows. Passing needs the AUC at or above the engine's bar (0.58) and a Brier score better than the base rate. Decision support, not investment advice."""
from __future__ import annotations

from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

from app.research.engine_replay import features as F
from app.research.engine_replay import replay as R

VERSION = "engine-v4-wide-0.3.0"
L2 = 5.0
MIN_ROWS = 2000
FIRST_TEST_YEARS = 3                                         # years of rows before the first test year
GAP_DAYS = {"swing": 30, "positional": 100, "long_term": 380}  # calendar days between the last training row and the test year: the horizon's outcome must be known
INTERACT_WITH = ["{P}_tech_score", "f_rank_{P}", "f_mom_12_1", "f_lowvol", "f_near_52w_high", "{P}_chart_score"]   # {P}: the horizon prefix (s, p, l)
MARKET = ["m_regime", "m_breadth_50", "m_nifty_ret_63d"]
MARKET_CENTRE = {"m_regime": 0.0, "m_breadth_50": 0.5, "m_nifty_ret_63d": 0.0}
STEPS = [("price basics and factor rank", ["factor"]), ("+ the engine's chart read", ["factor", "chart"]), ("+ its trade plan (entry, stop, targets, grade)", ["factor", "chart", "plan"]),
         ("+ delivery", ["factor", "chart", "plan", "delivery"]), ("+ yearly results", ["factor", "chart", "plan", "delivery", "fundamentals"]),
         ("+ market mood (all inputs)", ["factor", "chart", "plan", "delivery", "fundamentals", "market"])]


def target(kind: str, h: str) -> str:
    return f"{'beat' if kind == 'beat' else 'card_win'}_{F.PREFIX[h]}"


def load_rows(folder: str, years: Iterable[int] | None = None) -> pd.DataFrame:
    from pathlib import Path
    want = None if years is None else {int(y) for y in years}
    parts = [pd.read_csv(p, parse_dates=["d"]) for p in sorted(Path(folder).glob("rows-*.csv.gz")) if want is None or int(p.stem.split("-")[1].split(".")[0]) in want]
    parts = [p for p in parts if len(p)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def make_design(cols: Sequence[str], fams: Sequence[str], h: str) -> dict[str, Any]:
    fam = R.families(cols)
    stock = [c for f in fams if f != "market" for c in fam.get(f, [])]
    inter = [c for c in (t.format(P=F.PREFIX[h]) for t in INTERACT_WITH) if "market" in fams and c in stock]
    return {"ranked": stock, "missing": {f: fam.get(f, []) for f in fams if f != "market" and fam.get(f)},
            "market": [m for m in MARKET if "market" in fams and m in cols], "interact": inter}


def ranked(df: pd.DataFrame, cols: Sequence[str]) -> pd.DataFrame:
    """Each input as its rank among that day's stocks (0 to 1); unknown stays unknown here."""
    return df.groupby("d", sort=False)[list(cols)].rank(pct=True)


def matrix(df: pd.DataFrame, design: dict[str, Any], rk: pd.DataFrame | None = None) -> np.ndarray:
    cols = design["ranked"]
    rk = ranked(df, cols) if rk is None else rk[cols]
    parts = [rk.fillna(0.5).to_numpy(float)]
    for _, fcols in design["missing"].items():
        parts.append(df[fcols].isna().all(axis=1).to_numpy(float)[:, None])
    for m in design["market"]:
        mv = (df[m] - MARKET_CENTRE[m]).fillna(0.0).to_numpy(float)
        for c in design["interact"]:
            parts.append((mv * (rk[c].fillna(0.5).to_numpy(float) - 0.5))[:, None])
    return np.hstack(parts)


def _fit(X: np.ndarray, y: np.ndarray):
    from app.research.ml_scanner.logistic import fit_logistic
    return fit_logistic(X, y, l2=L2)


def walk_forward(df: pd.DataFrame, rk: pd.DataFrame, design: dict[str, Any], h: str, kind: str) -> dict[str, Any]:
    from app.research.ml_scanner.logistic import roc_auc
    from app.services.engine_v4 import ML_MIN_AUC

    y_col = target(kind, h)
    known = df[y_col].notna().to_numpy()
    v: dict[str, Any] = {"passed": False, "auc": None, "brier": None, "brier_base_rate": None, "n_test": 0, "window": None, "min_auc": ML_MIN_AUC, "per_period": []}
    years = sorted(df.loc[known, "d"].dt.year.unique())
    if len(years) <= FIRST_TEST_YEARS or known.sum() < MIN_ROWS:
        v["note"] = "Not enough replayed rows with a known outcome to test yet."
        return v
    X = matrix(df, design, rk)
    y_all = df[y_col].to_numpy(float)
    ys, ps, bs, rs = [], [], [], []
    for yr in years[FIRST_TEST_YEARS:]:
        start = pd.Timestamp(year=int(yr), month=1, day=1)
        tr = known & (df["d"] < start - pd.Timedelta(days=GAP_DAYS[h])).to_numpy()
        te = known & (df["d"].dt.year == yr).to_numpy()
        if tr.sum() < MIN_ROWS or te.sum() == 0 or len(np.unique(y_all[tr])) < 2:
            continue
        p = _fit(X[tr], y_all[tr]).predict_proba(X[te])
        y = y_all[te]
        ys.append(y); ps.append(p); bs.append(np.full(len(y), y_all[tr].mean()))
        if kind == "card":
            rs.append(df.loc[te, f"card_r_{F.PREFIX[h]}"].to_numpy(float))
        v["per_period"].append({"from": str(start.date()), "n": int(len(y)), "auc": round(float(roc_auc(y, p)), 3) if 0 < y.sum() < len(y) else None})
    if not ys:
        v["note"] = "No test year had enough earlier rows with a known outcome."
        return v
    y, p, base = np.concatenate(ys), np.concatenate(ps), np.concatenate(bs)
    auc = float(roc_auc(y, p))
    brier, bb = float(np.mean((p - y) ** 2)), float(np.mean((base - y) ** 2))
    v.update(auc=round(auc, 3), brier=round(brier, 5), brier_base_rate=round(bb, 5), n_test=int(len(y)), window=[v["per_period"][0]["from"], str(df["d"].max().date())],
             passed=bool(auc >= ML_MIN_AUC and brier < bb))
    top = p >= np.quantile(p, 0.9)
    v["top_decile_win_rate"] = round(float(y[top].mean()), 3) if top.any() else None
    v["base_rate_tested"] = round(float(y.mean()), 3)
    if rs:
        r = np.concatenate(rs)
        v["avg_r_all"] = round(float(np.nanmean(r)), 3)
        v["avg_r_top_decile"] = round(float(np.nanmean(r[top])), 3) if top.any() else None
    return v


def train_one(df: pd.DataFrame, rk: pd.DataFrame, design: dict[str, Any], h: str, kind: str) -> dict[str, Any]:
    y_col = target(kind, h)
    known = df[y_col].notna().to_numpy()
    validation = walk_forward(df, rk, design, h, kind)
    out: dict[str, Any] = {"n": int(known.sum()), "p0": None, "coef": [], "mean": [], "std": [], "validation": validation}
    y = df.loc[known, y_col].to_numpy(float)
    if known.sum() < MIN_ROWS or len(np.unique(y)) < 2:
        return out
    m = _fit(matrix(df, design, rk)[known], y)
    out.update(stocks=int(df.loc[known, "symbol"].nunique()), first=str(df.loc[known, "d"].min().date()), last=str(df.loc[known, "d"].max().date()),
               p0=round(float(y.mean()), 5), coef=[round(float(c), 6) for c in m.coef], mean=[round(float(c), 6) for c in m.feature_mean],
               std=[round(float(c), 6) for c in m.feature_std])
    return out


def train(df: pd.DataFrame, now_iso: str, sample: dict[str, Any] | None = None) -> dict[str, Any]:
    cols = R.feature_columns(df)
    all_fams = [f for _, f in STEPS][-1]
    stock_cols = [c for c in cols if not c.startswith("m_")]
    rk = ranked(df, stock_cols)
    out: dict[str, Any] = {"version": VERSION, "kind": "engine-replay", "built_at": now_iso, "cost": 0.003, "columns": cols, "sample": sample or {}, "horizons": {}}
    for h in F.HZ:
        design = make_design(cols, all_fams, h)
        beat = train_one(df, rk, design, h, "beat")
        card = train_one(df, rk, design, h, "card")
        out["horizons"][h] = {**beat, "design": design, "card": card}
    return out


def experiments(df: pd.DataFrame) -> dict[str, list[dict[str, Any]]]:
    """Each step adds one kind of input; the same rows and the same test years for every step, so the difference is the input alone."""
    cols = R.feature_columns(df)
    rk = ranked(df, [c for c in cols if not c.startswith("m_")])
    res: dict[str, list[dict[str, Any]]] = {}
    for h in F.HZ:
        for kind in ("beat", "card"):
            rows = []
            for name, fams in STEPS:
                d = make_design(cols, fams, h)
                if not d["ranked"]:
                    continue
                v = walk_forward(df, rk, d, h, kind)
                rows.append({"step": name, "inputs": len(d["ranked"]), **{k: v.get(k) for k in ("auc", "passed", "top_decile_win_rate", "base_rate_tested", "avg_r_all",
                                                                                                    "avg_r_top_decile", "n_test", "note")}})
            for fam in ("chart", "plan", "delivery", "fundamentals"):
                d = make_design(cols, [fam], h)
                if d["ranked"]:
                    v = walk_forward(df, rk, d, h, kind)
                    rows.append({"step": f"{fam} alone", "inputs": len(d["ranked"]), "auc": v.get("auc"), "passed": v.get("passed"), "n_test": v.get("n_test"), "note": v.get("note")})
            res[f"{h}/{kind}"] = rows
    return res


def predict(hz: dict[str, Any], X: np.ndarray) -> np.ndarray:
    coef, mean, std = np.array(hz["coef"]), np.array(hz["mean"]), np.array(hz["std"])
    z = coef[0] + ((X - mean) / np.where(std == 0, 1.0, std)) @ coef[1:]
    return 1.0 / (1.0 + np.exp(-np.clip(z, -40, 40)))


def score_rows(today: pd.DataFrame, model: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """{symbol: {horizon: {p, p0, validated, auc, note, source, p_card, card_validated}}} for one day's rows (the same columns the replay writes)."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    if today.empty:
        return out
    df = today.copy()
    df["d"] = df["d"].iloc[0]
    for c in model.get("columns") or []:
        if c not in df:
            df[c] = np.nan
    for h, hz in (model.get("horizons") or {}).items():
        if not hz.get("coef"):
            continue
        X = matrix(df, hz["design"])
        p = predict(hz, X)
        card = hz.get("card") or {}
        pc = predict(card, X) if card.get("coef") else None
        val, cval = hz.get("validation") or {}, card.get("validation") or {}
        for i, sym in enumerate(df["symbol"]):
            out.setdefault(sym, {})[h] = {"p": round(float(p[i]), 4), "p0": hz.get("p0"), "validated": bool(val.get("passed")), "auc": val.get("auc"), "note": val.get("note"),
                                          "source": model.get("version"), "p_card": None if pc is None else round(float(pc[i]), 4),
                                          "card_validated": bool(cval.get("passed"))}
    return out
