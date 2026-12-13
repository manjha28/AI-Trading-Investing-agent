"""Engine v4, wider model: the same trained-model layer, learned from every stock in every sampled week of the stored daily history,
not only from the days a setup fired (the first model had 460 / 1,455 / 756 past setups; this one has tens of thousands of rows).

What it predicts, per horizon: will this stock beat the median stock of the tracked universe over the next N sessions, after 0.3% round-trip costs?
  swing 15 sessions, positional 60, long_term 250 (the same windows the rest of the engine uses).
Features (point in time, only bars up to the day): the ML scanner's eleven technical features (returns 21/63/126/252, volatility 21/63, distance from the
52-week high and low, volume trend, relative strength 63/126), each turned into its percentile among the stocks that have it that day, so the model learns
"stronger than the others" rather than one market regime's levels.
Validation: walk-forward over the later half of the dates in five periods; each period is predicted by a model trained only on rows whose outcome was
already known before the period started (no overlap), compared with the base rate known at that time. It counts in the score only if it passes the same
mark as the first model (AUC >= engine_v4.ML_MIN_AUC and a Brier score better than the base rate).
Data: stored Dhan daily bars (``market_bars`` 1d) for the stocks the app tracks; funds, ETFs and synthetic instruments are left out. Known limit: the tracked
list is today's, so stocks that were dropped or delisted years ago are missing (survivorship). A day-to-day move beyond -45% / +90% is treated as a
split or bonus that the stored bars did not adjust, and no row whose window spans one is used.
Version 0.2 adds, after the 0.1 model scored AUC 0.53 to 0.55 on the server: eight more point-in-time features (5-day reversal, 12-1 momentum, momentum per
unit of risk, biggest one-day rise in 21 sessions, share of up days in 63, distance from the 50- and 200-day averages, 63-session drawdown, traded value as
a size and liquidity measure), two market-wide readings of the day (share of stocks above their 200-day average, median 63-session return) that enter only
through interactions with a few stock ranks (what works in a broad rally differs from a narrow or falling market), and training on the clearer rows (the top
and bottom 35% of each day's forward returns). The test is unchanged: every row of each test period, the same mark. ``scripts/engine_wide_experiments.py``
prints the score of each step on the server's own data, so a change is kept only when the data says it helps.
Training runs on the server (``scripts/train_engine_v4_wide.py``) and writes ``var/engine_v4_wide_model.json``; nothing here fetches data.
Decision support, not investment advice."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

from app.research.ml_scanner.features import FEATURE_COLUMNS, build_features

logger = logging.getLogger(__name__)

VERSION = "engine-v4-wide-0.2.0"
MODEL_PATH = Path(__file__).with_name("var") / "engine_v4_wide_model.json"
HORIZON_DAYS = {"swing": 15, "positional": 60, "long_term": 250}
SAMPLE_EVERY = {"swing": 5, "positional": 10, "long_term": 21}     # trading days between sampled dates: fewer overlapping outcomes
COST = 0.003                                                         # round trip, as a fraction of the price
JUMP_DOWN, JUMP_UP = -0.45, 0.90                                     # one-day moves treated as an unadjusted split or bonus
MIN_STOCKS_PER_DAY = 30                                              # a day with fewer stocks gives no ranks worth learning from
MIN_ROWS = 500
FOLDS = 5
L2 = 5.0
EXTRA_COLUMNS = ["ret_5d", "mom_12_1", "mom_per_risk", "max_up_21d", "up_share_63d", "dist_dma50", "dist_dma200", "drawdown_63d", "traded_value_63d"]
ALL_COLUMNS = FEATURE_COLUMNS + EXTRA_COLUMNS
RANKED_V1 = [f"{c}_pct" for c in FEATURE_COLUMNS]
RANKED = [f"{c}_pct" for c in ALL_COLUMNS]
REGIME = ["breadth_200", "mkt_ret_63d"]                               # the same for every stock on a day; centred before use
REGIME_CENTRE = {"breadth_200": 0.5, "mkt_ret_63d": 0.0}
INTERACT = ["mom_12_1_pct", "ret_5d_pct", "vol_63d_pct", "traded_value_63d_pct", "pct_of_252d_high_pct"]
TRAIN_TAILS = 0.35                                                     # train on the top and bottom 35% of each day's forward returns; test on all rows
DESIGN_V1 = {"ranked": RANKED_V1, "squares": True, "regime": [], "interact": [], "tails": None}
DESIGN = {"ranked": RANKED, "squares": True, "regime": REGIME, "interact": INTERACT, "tails": TRAIN_TAILS}
SOURCE_PRIORITY = {"dhan": 0}


# ───────────────────────── data ─────────────────────────
def load_bars(db: Any, instrument_ids: Iterable[Any] | None = None, since: datetime | None = None) -> pd.DataFrame:
    """Stored daily bars of the tracked stocks as [instrument_id, symbol, d, high, low, close, volume]; one row per stock per day (Dhan first when two sources
    stored the same day)."""
    from sqlalchemy import select

    from app.models import Instrument, MarketBar
    from app.services import instrument_kind

    q = select(Instrument).where(Instrument.asset_class == "equity", Instrument.is_synthetic.is_(False))
    if instrument_ids is not None:
        q = q.where(Instrument.id.in_(list(instrument_ids)))
    insts = {i.id: i.symbol for i in db.scalars(q) if not instrument_kind.is_fund(i)}
    if not insts:
        return pd.DataFrame(columns=["instrument_id", "symbol", "d", "high", "low", "close", "volume"])
    bq = select(MarketBar.instrument_id, MarketBar.timestamp, MarketBar.high, MarketBar.low, MarketBar.close, MarketBar.volume, MarketBar.source).where(
        MarketBar.interval == "1d", MarketBar.is_synthetic.is_(False), MarketBar.instrument_id.in_(list(insts)))
    if since is not None:
        bq = bq.where(MarketBar.timestamp >= since)
    rows = db.execute(bq).all()
    df = pd.DataFrame(rows, columns=["instrument_id", "ts", "high", "low", "close", "volume", "source"])
    if df.empty:
        return pd.DataFrame(columns=["instrument_id", "symbol", "d", "high", "low", "close", "volume"])
    df["d"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None).dt.normalize()
    for c in ("high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c].astype(float), errors="coerce")
    df["prio"] = df["source"].map(SOURCE_PRIORITY).fillna(9)
    df = df.sort_values(["instrument_id", "d", "prio"]).drop_duplicates(["instrument_id", "d"], keep="first")
    df["symbol"] = df["instrument_id"].map(insts)
    df = df[(df["close"] > 0)].dropna(subset=["close"])
    return df[["instrument_id", "symbol", "d", "high", "low", "close", "volume"]].sort_values(["symbol", "d"]).reset_index(drop=True)


# ───────────────────────── features and labels ─────────────────────────
def _jumps(bars: pd.DataFrame) -> pd.Series:
    r = bars.groupby("symbol", sort=False)["close"].pct_change()
    return ((r < JUMP_DOWN) | (r > JUMP_UP)).astype(int)


def extra_features(feat: pd.DataFrame) -> pd.DataFrame:
    """Version 0.2's extra point-in-time features, per stock (only bars up to each day), and the two market-wide readings of each day."""
    out = feat
    g = out.groupby("symbol", sort=False)
    close = out["close"]
    r1 = g["close"].pct_change()
    out["ret_5d"] = close / g["close"].shift(5) - 1.0
    out["mom_12_1"] = g["close"].shift(21) / g["close"].shift(252) - 1.0
    out["mom_per_risk"] = out["ret_126d"] / (out["vol_63d"] * np.sqrt(126)).where(out["vol_63d"] > 0)
    out["max_up_21d"] = r1.groupby(out["symbol"], sort=False).transform(lambda s: s.rolling(21).max())
    out["up_share_63d"] = (r1 > 0).astype(float).where(r1.notna()).groupby(out["symbol"], sort=False).transform(lambda s: s.rolling(63).mean())
    sma50 = g["close"].transform(lambda s: s.rolling(50).mean())
    sma200 = g["close"].transform(lambda s: s.rolling(200).mean())
    out["dist_dma50"] = close / sma50 - 1.0
    out["dist_dma200"] = close / sma200 - 1.0
    out["drawdown_63d"] = close / g["close"].transform(lambda s: s.rolling(63).max()) - 1.0
    value = (close * out["volume"]).where(out["volume"] > 0)
    out["traded_value_63d"] = np.log(value.groupby(out["symbol"], sort=False).transform(lambda s: s.rolling(63, min_periods=40).median()))
    above = (out["dist_dma200"] > 0).astype(float).where(out["dist_dma200"].notna())
    out["breadth_200"] = above.groupby(out["d"]).transform("mean")
    out["mkt_ret_63d"] = out.groupby("d")["ret_63d"].transform("median")
    return out


def ranked_features(bars: pd.DataFrame, columns: Sequence[str] | None = None) -> pd.DataFrame:
    """All features for every stock-day, plus their percentile among that day's stocks (0..1). Rows whose last 252 sessions include an unadjusted jump get
    NaN features. bars must be sorted by (symbol, d). ``columns`` picks which features must be present for a row to be ranked (default: all)."""
    cols = list(columns or ALL_COLUMNS)
    feat = extra_features(build_features(bars))
    jump = _jumps(feat)
    back = jump.groupby(feat["symbol"], sort=False).transform(lambda s: s.rolling(253, min_periods=1).sum())
    feat.loc[back > 0, ALL_COLUMNS] = np.nan
    ok = feat[cols].notna().all(axis=1)
    counts = ok.groupby(feat["d"]).transform("sum")
    feat.loc[counts < MIN_STOCKS_PER_DAY, ALL_COLUMNS] = np.nan
    ok = feat[cols].notna().all(axis=1)
    sub = feat.loc[ok]
    for c in ALL_COLUMNS:
        rc = f"{c}_pct"
        feat[rc] = np.nan
        feat.loc[ok, rc] = sub.groupby("d")[c].rank(pct=True)
    feat["_jump"] = jump
    return feat


def labelled(feat: pd.DataFrame, horizon: str, ranked: Sequence[str] | None = None) -> pd.DataFrame:
    """Rows of one horizon with a known outcome: win = forward return after costs above the median stock's forward return that day. finish = the day the
    outcome was known. Rows on unsampled dates, without features, or whose forward window spans a jump are dropped (never imputed)."""
    n = HORIZON_DAYS[horizon]
    f = feat.copy()
    g = f.groupby("symbol", sort=False)
    f["fwd_close"] = g["close"].shift(-n)
    f["finish"] = g["d"].shift(-n)
    ahead = g["_jump"].transform(lambda s: s[::-1].rolling(n, min_periods=1).sum()[::-1].shift(-1))
    f = f[f[list(ranked or RANKED)].notna().all(axis=1) & f["fwd_close"].notna() & (ahead.fillna(1) == 0)]
    dates = np.sort(f["d"].unique())
    keep = set(dates[::SAMPLE_EVERY[horizon]])
    f = f[f["d"].isin(keep)].copy()
    f["fwd_ret"] = f["fwd_close"] / f["close"] - 1.0
    med = f.groupby("d")["fwd_ret"].transform("median")
    f["win"] = ((f["fwd_ret"] - COST) > med).astype(float)
    f["fwd_rank"] = f.groupby("d")["fwd_ret"].rank(pct=True)
    return f.sort_values(["d", "symbol"]).reset_index(drop=True)


# ───────────────────────── training ─────────────────────────
def _design(df: pd.DataFrame, design: dict[str, Any] | None = None) -> np.ndarray:
    """Columns: each ranked feature, its distance from the middle squared (lets a feature matter at both extremes), and each chosen rank times each
    centred market-wide reading of the day. The model file stores ``design`` so runtime builds the very same columns."""
    d = design or DESIGN_V1
    x = df[list(d["ranked"])].to_numpy(dtype=float)
    parts = [x]
    if d.get("squares", True):
        parts.append((x - 0.5) ** 2)
    for r in d.get("regime") or []:
        reg = (df[r].to_numpy(dtype=float) - REGIME_CENTRE.get(r, 0.0))[:, None]
        cols = df[list(d.get("interact") or [])].to_numpy(dtype=float) - 0.5
        parts.append(cols * reg)
    return np.hstack(parts)


def _train_rows(rows: pd.DataFrame, tails: float | None) -> pd.DataFrame:
    if not tails or "fwd_rank" not in rows:
        return rows
    return rows[(rows["fwd_rank"] <= tails) | (rows["fwd_rank"] > 1 - tails)]


def walk_forward(rows: pd.DataFrame, folds: int = FOLDS, design: dict[str, Any] | None = None) -> dict[str, Any]:
    """Each test period is scored on ALL its rows (never only the clearer ones), by a model trained only on rows whose outcome was known before it."""
    design = design or DESIGN
    from app.research.ml_scanner.logistic import fit_logistic, roc_auc
    from app.services.engine_v4 import ML_MIN_AUC

    v: dict[str, Any] = {"passed": False, "auc": None, "brier": None, "brier_base_rate": None, "n_test": 0, "window": None, "min_auc": ML_MIN_AUC, "per_period": []}
    if len(rows) < MIN_ROWS or rows["win"].nunique() < 2:
        v["note"] = "Not enough rows with a known outcome to test yet."
        return v
    dates = np.sort(rows["d"].unique())
    cut_dates = dates[np.linspace(len(dates) // 2, len(dates), folds + 1).astype(int)[:-1]].tolist() + [dates[-1] + np.timedelta64(1, "D")]
    ys, ps, bs = [], [], []
    for a, b in zip(cut_dates[:-1], cut_dates[1:]):
        known = rows[rows["finish"] < a]
        train = _train_rows(known, design.get("tails"))
        test = rows[(rows["d"] >= a) & (rows["d"] < b)]
        if len(train) < MIN_ROWS or train["win"].nunique() < 2 or test.empty:
            continue
        m = fit_logistic(_design(train, design), train["win"].to_numpy(), l2=L2)
        p = m.predict_proba(_design(test, design))
        if design.get("tails"):
            p = _calibrate(m.predict_proba(_design(known, design)), known["win"].to_numpy(), p)
        y = test["win"].to_numpy()
        ys.append(y); ps.append(p); bs.append(np.full(len(y), known["win"].mean()))
        v["per_period"].append({"from": str(pd.Timestamp(a).date()), "n": int(len(y)), "auc": round(float(roc_auc(y, p)), 3) if 0 < y.sum() < len(y) else None})
    if not ys:
        v["note"] = "No test period had enough earlier rows with a known outcome."
        return v
    y, p, base = np.concatenate(ys), np.concatenate(ps), np.concatenate(bs)
    auc = float(roc_auc(y, p))
    brier, bb = float(np.mean((p - y) ** 2)), float(np.mean((base - y) ** 2))
    tested = rows[rows["d"] >= cut_dates[0]]
    v.update(auc=round(auc, 3), brier=round(brier, 5), brier_base_rate=round(bb, 5), n_test=int(len(y)),
             window=[str(pd.Timestamp(tested["d"].min()).date()), str(pd.Timestamp(tested["d"].max()).date())], passed=bool(auc >= ML_MIN_AUC and brier < bb))
    top = p >= np.quantile(p, 0.9)
    v["top_decile_win_rate"] = round(float(y[top].mean()), 3) if top.any() else None
    v["base_rate_tested"] = round(float(y.mean()), 3)
    return v


def _calibrate(p_known: np.ndarray, y_known: np.ndarray, p: np.ndarray) -> np.ndarray:
    """A model trained on the clearer rows ranks well but its probabilities run too far from the middle; refit a one-feature logistic (Platt) on the
    rows already known, so the Brier comparison with the base rate is fair. Never uses the rows being scored."""
    a, b = _platt(p_known, y_known)
    return _apply_platt(p, a, b)


def _logit(p: np.ndarray) -> np.ndarray:
    q = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(q / (1 - q))


def _platt(p: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    from app.research.ml_scanner.logistic import fit_logistic

    m = fit_logistic(_logit(p)[:, None], y, l2=1e-3)
    slope = float(m.coef[1] / m.feature_std[0])
    return float(m.coef[0] - slope * m.feature_mean[0]), slope


def _apply_platt(p: np.ndarray, a: float, b: float) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(a + b * _logit(p), -40, 40)))


def train_horizon(rows: pd.DataFrame, design: dict[str, Any] | None = None) -> dict[str, Any]:
    from app.research.ml_scanner.logistic import fit_logistic

    design = design or DESIGN
    validation = walk_forward(rows, design=design)
    train = _train_rows(rows, design.get("tails"))
    if len(train) < MIN_ROWS or train["win"].nunique() < 2:
        return {"n": int(len(rows)), "p0": None, "coef": [], "mean": [], "std": [], "validation": validation}
    m = fit_logistic(_design(train, design), train["win"].to_numpy(), l2=L2)
    out = {"n": int(len(rows)), "stocks": int(rows["symbol"].nunique()), "first": str(rows["d"].min().date()), "last": str(rows["d"].max().date()),
           "p0": round(float(rows["win"].mean()), 5), "coef": [round(float(c), 6) for c in m.coef],
           "mean": [round(float(c), 6) for c in m.feature_mean], "std": [round(float(c), 6) for c in m.feature_std], "validation": validation}
    if design.get("tails"):
        a, b = _platt(m.predict_proba(_design(rows, design)), rows["win"].to_numpy())
        out["platt"] = [round(a, 6), round(b, 6)]
    return out


def train(bars: pd.DataFrame, now: datetime | None = None, design: dict[str, Any] | None = None) -> dict[str, Any]:
    design = design or DESIGN
    feat = ranked_features(bars, [r[:-4] for r in design["ranked"]])
    out: dict[str, Any] = {"version": VERSION, "built_at": (now or datetime.now(timezone.utc)).isoformat(), "features": list(design["ranked"]),
                           "design": design, "cost": COST,
                           "sample": {"bars": int(len(bars)), "stocks": int(bars["symbol"].nunique()), "first": str(bars["d"].min().date()) if len(bars) else None,
                                      "last": str(bars["d"].max().date()) if len(bars) else None,
                                      "universe": "stocks the app tracks today, stored Dhan daily bars (survivorship: stocks dropped years ago are missing)"},
                           "horizons": {}}
    for h in HORIZON_DAYS:
        out["horizons"][h] = train_horizon(labelled(feat, h, design["ranked"]), design)
    return out


# ───────────────────────── runtime ─────────────────────────
_MODEL: dict[str, Any] | None = None


def load_model(path: Path | None = None) -> dict[str, Any]:
    global _MODEL
    if path is not None:
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return {}
    if _MODEL is None:
        try:
            _MODEL = json.loads(MODEL_PATH.read_text())
        except (OSError, ValueError):
            _MODEL = {}
    return _MODEL


def _predict(hz: dict[str, Any], X: np.ndarray) -> np.ndarray:
    coef, mean, std = np.array(hz["coef"]), np.array(hz["mean"]), np.array(hz["std"])
    z = coef[0] + ((X - mean) / np.where(std == 0, 1.0, std)) @ coef[1:]
    p = 1.0 / (1.0 + np.exp(-np.clip(z, -40, 40)))
    if hz.get("platt"):
        p = _apply_platt(p, *hz["platt"])
    return p


def score_latest(bars: pd.DataFrame, model: dict[str, Any] | None = None, *, max_age_days: int = 7) -> dict[Any, dict[str, dict[str, Any]]]:
    """{instrument_id: {horizon: {p, p0, validated, auc, note, source}}} for each stock whose latest stored bar is within ``max_age_days`` of the newest
    day, ranked among those stocks on that day exactly as in training. Stocks without enough history get nothing (the engine then has no model input)."""
    model = model if model is not None else load_model()
    hzs = {h: hz for h, hz in (model.get("horizons") or {}).items() if hz.get("coef")}
    if not hzs or bars.empty:
        return {}
    design = model.get("design") or DESIGN_V1          # a 0.1 model file has no design: it used the scanner's eleven features only
    cols = [r[:-4] for r in design["ranked"]]
    feat = extra_features(build_features(bars))
    jump = _jumps(feat)
    back = jump.groupby(feat["symbol"], sort=False).transform(lambda s: s.rolling(253, min_periods=1).sum())
    feat.loc[back > 0, ALL_COLUMNS] = np.nan
    last = feat.groupby("symbol", sort=False).tail(1)
    newest = last["d"].max()
    last = last[(last["d"] >= newest - timedelta(days=max_age_days)) & last[cols].notna().all(axis=1)].copy()
    if len(last) < MIN_STOCKS_PER_DAY:
        return {}
    for c in cols:
        last[f"{c}_pct"] = last[c].rank(pct=True)
    for r in design.get("regime") or []:                 # the day's market-wide reading, from that day's own rows (stale stocks' days are not mixed in)
        day = feat[feat["d"] == newest]
        last[r] = float(day[r].iloc[0]) if len(day) else np.nan
    X = _design(last, design)
    if not np.isfinite(X).all():
        return {}
    out: dict[Any, dict[str, dict[str, Any]]] = {}
    for h, hz in hzs.items():
        p = _predict(hz, X)
        val = hz.get("validation") or {}
        for iid, pi in zip(last["instrument_id"], p):
            out.setdefault(iid, {})[h] = {"p": round(float(pi), 4), "p0": hz.get("p0"), "validated": bool(val.get("passed")), "auc": val.get("auc"),
                                         "note": val.get("note"), "source": VERSION}
    return out


def score_universe(db: Any, instrument_ids: Sequence[Any]) -> dict[Any, dict[str, dict[str, Any]]]:
    """Runtime entry for the daily report: the last ~14 months of stored bars for these stocks, scored with the stored wide model. Never raises."""
    model = load_model()
    if not model.get("horizons"):
        return {}
    if model.get("kind") == "engine-replay":          # 0.3: learnt from the replay of every engine input on past dates; scored with the same feature code
        from app.research.engine_replay import runtime
        return runtime.score_universe(db, instrument_ids, model)
    try:
        since = datetime.now(timezone.utc) - timedelta(days=430)
        return score_latest(load_bars(db, instrument_ids, since=since))
    except Exception as exc:  # noqa: BLE001 - the model is one input among six; a failure must not stop the report
        logger.warning("engine_v4_wide_score_failed error_class=%s", type(exc).__name__)
        return {}


def summary(model: dict[str, Any] | None = None) -> dict[str, Any] | None:
    model = model if model is not None else load_model()
    if not model.get("horizons"):
        return None
    return {"version": model.get("version"), "built_at": model.get("built_at"), "sample": model.get("sample"),
            "horizons": {h: {"n": hz.get("n"), "stocks": hz.get("stocks"), "base_rate": hz.get("p0"), "validation": hz.get("validation"),
                             **({"card": {"n": hz["card"].get("n"), "base_rate": hz["card"].get("p0"), "validation": hz["card"].get("validation")}} if hz.get("card") else {})}
                         for h, hz in model["horizons"].items()}}
