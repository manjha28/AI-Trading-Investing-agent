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

VERSION = "engine-v4-wide-0.1.0"
MODEL_PATH = Path(__file__).with_name("var") / "engine_v4_wide_model.json"
HORIZON_DAYS = {"swing": 15, "positional": 60, "long_term": 250}
SAMPLE_EVERY = {"swing": 5, "positional": 10, "long_term": 21}     # trading days between sampled dates: fewer overlapping outcomes
COST = 0.003                                                         # round trip, as a fraction of the price
JUMP_DOWN, JUMP_UP = -0.45, 0.90                                     # one-day moves treated as an unadjusted split or bonus
MIN_STOCKS_PER_DAY = 30                                              # a day with fewer stocks gives no ranks worth learning from
MIN_ROWS = 500
FOLDS = 5
L2 = 5.0
RANKED = [f"{c}_pct" for c in FEATURE_COLUMNS]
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


def ranked_features(bars: pd.DataFrame) -> pd.DataFrame:
    """The scanner's features for every stock-day, plus their percentile among that day's stocks (0..1). Rows whose last 252 sessions include an
    unadjusted jump get NaN features. bars must be sorted by (symbol, d)."""
    feat = build_features(bars)
    jump = _jumps(feat)
    back = jump.groupby(feat["symbol"], sort=False).transform(lambda s: s.rolling(253, min_periods=1).sum())
    feat.loc[back > 0, FEATURE_COLUMNS] = np.nan
    ok = feat[FEATURE_COLUMNS].notna().all(axis=1)
    counts = ok.groupby(feat["d"]).transform("sum")
    feat.loc[counts < MIN_STOCKS_PER_DAY, FEATURE_COLUMNS] = np.nan
    ok = feat[FEATURE_COLUMNS].notna().all(axis=1)
    sub = feat.loc[ok]
    for c, rc in zip(FEATURE_COLUMNS, RANKED):
        feat[rc] = np.nan
        feat.loc[ok, rc] = sub.groupby("d")[c].rank(pct=True)
    feat["_jump"] = jump
    return feat


def labelled(feat: pd.DataFrame, horizon: str) -> pd.DataFrame:
    """Rows of one horizon with a known outcome: win = forward return after costs above the median stock's forward return that day. finish = the day the
    outcome was known. Rows on unsampled dates, without features, or whose forward window spans a jump are dropped (never imputed)."""
    n = HORIZON_DAYS[horizon]
    f = feat.copy()
    g = f.groupby("symbol", sort=False)
    f["fwd_close"] = g["close"].shift(-n)
    f["finish"] = g["d"].shift(-n)
    ahead = g["_jump"].transform(lambda s: s[::-1].rolling(n, min_periods=1).sum()[::-1].shift(-1))
    f = f[f[RANKED].notna().all(axis=1) & f["fwd_close"].notna() & (ahead.fillna(1) == 0)]
    dates = np.sort(f["d"].unique())
    keep = set(dates[::SAMPLE_EVERY[horizon]])
    f = f[f["d"].isin(keep)].copy()
    f["fwd_ret"] = f["fwd_close"] / f["close"] - 1.0
    med = f.groupby("d")["fwd_ret"].transform("median")
    f["win"] = ((f["fwd_ret"] - COST) > med).astype(float)
    return f.sort_values(["d", "symbol"]).reset_index(drop=True)


# ───────────────────────── training ─────────────────────────
def _design(df: pd.DataFrame) -> np.ndarray:
    x = df[RANKED].to_numpy(dtype=float)
    return np.hstack([x, (x - 0.5) ** 2])          # level and distance from the middle: lets a feature matter at both extremes


def walk_forward(rows: pd.DataFrame, folds: int = FOLDS) -> dict[str, Any]:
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
        train = rows[rows["finish"] < a]
        test = rows[(rows["d"] >= a) & (rows["d"] < b)]
        if len(train) < MIN_ROWS or train["win"].nunique() < 2 or test.empty:
            continue
        m = fit_logistic(_design(train), train["win"].to_numpy(), l2=L2)
        p = m.predict_proba(_design(test))
        y = test["win"].to_numpy()
        ys.append(y); ps.append(p); bs.append(np.full(len(y), train["win"].mean()))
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


def train_horizon(rows: pd.DataFrame) -> dict[str, Any]:
    from app.research.ml_scanner.logistic import fit_logistic

    validation = walk_forward(rows)
    if len(rows) < MIN_ROWS or rows["win"].nunique() < 2:
        return {"n": int(len(rows)), "p0": None, "coef": [], "mean": [], "std": [], "validation": validation}
    m = fit_logistic(_design(rows), rows["win"].to_numpy(), l2=L2)
    return {"n": int(len(rows)), "stocks": int(rows["symbol"].nunique()), "first": str(rows["d"].min().date()), "last": str(rows["d"].max().date()),
            "p0": round(float(rows["win"].mean()), 5), "coef": [round(float(c), 6) for c in m.coef],
            "mean": [round(float(c), 6) for c in m.feature_mean], "std": [round(float(c), 6) for c in m.feature_std], "validation": validation}


def train(bars: pd.DataFrame, now: datetime | None = None) -> dict[str, Any]:
    feat = ranked_features(bars)
    out: dict[str, Any] = {"version": VERSION, "built_at": (now or datetime.now(timezone.utc)).isoformat(), "features": RANKED, "cost": COST,
                           "sample": {"bars": int(len(bars)), "stocks": int(bars["symbol"].nunique()), "first": str(bars["d"].min().date()) if len(bars) else None,
                                      "last": str(bars["d"].max().date()) if len(bars) else None,
                                      "universe": "stocks the app tracks today, stored Dhan daily bars (survivorship: stocks dropped years ago are missing)"},
                           "horizons": {}}
    for h in HORIZON_DAYS:
        out["horizons"][h] = train_horizon(labelled(feat, h))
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
    return 1.0 / (1.0 + np.exp(-np.clip(z, -40, 40)))


def score_latest(bars: pd.DataFrame, model: dict[str, Any] | None = None, *, max_age_days: int = 7) -> dict[Any, dict[str, dict[str, Any]]]:
    """{instrument_id: {horizon: {p, p0, validated, auc, note, source}}} for each stock whose latest stored bar is within ``max_age_days`` of the newest
    day, ranked among those stocks on that day exactly as in training. Stocks without enough history get nothing (the engine then has no model input)."""
    model = model if model is not None else load_model()
    hzs = {h: hz for h, hz in (model.get("horizons") or {}).items() if hz.get("coef")}
    if not hzs or bars.empty:
        return {}
    feat = build_features(bars)
    jump = _jumps(feat)
    back = jump.groupby(feat["symbol"], sort=False).transform(lambda s: s.rolling(253, min_periods=1).sum())
    feat.loc[back > 0, FEATURE_COLUMNS] = np.nan
    last = feat.groupby("symbol", sort=False).tail(1)
    newest = last["d"].max()
    last = last[(last["d"] >= newest - timedelta(days=max_age_days)) & last[FEATURE_COLUMNS].notna().all(axis=1)].copy()
    if len(last) < MIN_STOCKS_PER_DAY:
        return {}
    for c, rc in zip(FEATURE_COLUMNS, RANKED):
        last[rc] = last[c].rank(pct=True)
    X = _design(last)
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
    if not load_model().get("horizons"):
        return {}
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
            "horizons": {h: {"n": hz.get("n"), "stocks": hz.get("stocks"), "base_rate": hz.get("p0"), "validation": hz.get("validation")}
                         for h, hz in model["horizons"].items()}}
