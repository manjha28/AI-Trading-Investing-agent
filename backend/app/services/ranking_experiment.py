"""Ranking experiment: does a tree model that ranks stocks against each other beat simple rules on the server's own stored data?

Offline research only. Nothing here is read by the app, the verdict engines or the call book; the script that runs it (scripts/ranking_experiment.py)
reads the database and prints a scorecard. A model is worth wiring in only when ``passes`` says so against the straight-line baseline.

Inputs, all point in time (a value is used only from the session after it was public):
- price features: the wider model's ranked features (engine_v4_wide.ranked_features)
- quarterly results from NSE filings (instrument_fundamentals rows with filed_on): earnings surprise against the same quarter a year earlier, sales growth,
  earnings yield, days since the result; both quarters of a comparison must be on the same statement basis
- NSE announcements (news_items, source "nse"): each announcement type's average move over the next sessions, learnt only from earlier announcements

Trades: a signal seen at a session's close is entered at the NEXT session's close and exited a horizon later, after costs and slippage.

Test: walk forward by calendar year; a test year is scored by a model trained only on rows whose outcome was known before the year began, less an embargo.
Long-term stays rules only; this covers swing and positional. Decision support, not investment advice."""
from __future__ import annotations

from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

from app.services import engine_v4_wide as w

VERSION = "ranking-exp-0.3.0"
HORIZONS = ("swing", "positional")
SLIPPAGE = 0.001                               # per side: the fill is assumed this much worse than the session's close
COST = w.COST + 2 * SLIPPAGE                   # round trip with slippage, as a fraction of the price
TOP = 0.2                                      # top and bottom fifth
MIN_TRAIN_YEARS = 2
EMBARGO_DAYS = {"swing": 21, "positional": 90}  # calendar days between the last training outcome and the test year
RESULT_STALE_DAYS = 200                        # a result older than this is treated as unknown
SUE_MIN_HISTORY = 4                            # past year-on-year changes needed to judge a surprise
SUE_HISTORY = 8
EVENT_WINDOW = 5                               # sessions over which an announcement's move is measured, from the session after it
EVENT_MIN_COUNT = 20                           # earlier announcements of a type needed before its average is used
EVENT_LOOKBACK = {"swing": 10, "positional": 30}
NEUTRAL_COLUMNS = ("mom_12_1_pct", "vol_63d_pct")
NEUTRAL_SHARE = 0.5
SEEDS = (0, 1, 2)
# the bar a model must clear before it may be wired in; t of 3 rather than 2 because several models are tried on the same data
PASS = {"min_ic": 0.02, "min_t": 3.0, "min_years": 3, "max_excess_drawdown": 0.30, "max_drawdown_vs_baseline": 0.05, "max_turnover_vs_baseline": 0.10}

PRICE_COLUMNS = list(w.RANKED) + list(w.REGIME)
RESULT_COLUMNS = ["sue_pct", "rev_yoy_pct", "ep_pct", "days_since_result"]
EVENT_COLUMNS = ["event_score_pct", "event_count"]


# ───────────────────────── quarterly results ─────────────────────────
def result_rows(fund: pd.DataFrame) -> pd.DataFrame:
    """Per filed quarter: the surprise, sales growth and trailing EPS, known from the session after filing. Point in time: a quarter's figures use only
    quarters filed on or before its own filing date (a year-ago quarter or a surprise history filed later, such as a restatement, is not used).
    fund columns: instrument_id, period_end, filed_on, basis, revenue, net_income, eps (quarterly rows only)."""
    cols = ["instrument_id", "known_from", "sue", "rev_yoy", "eps_ttm"]
    if fund.empty:
        return pd.DataFrame(columns=cols)
    f = fund.dropna(subset=["filed_on"]).copy()
    f["period_end"] = pd.to_datetime(f["period_end"])
    f["filed_on"] = pd.to_datetime(f["filed_on"])
    for c in ("revenue", "net_income", "eps"):
        f[c] = pd.to_numeric(f[c], errors="coerce")
    out: list[dict[str, Any]] = []
    for iid, g in f.sort_values(["instrument_id", "period_end"]).groupby("instrument_id", sort=False):
        g = g.reset_index(drop=True)
        # earlier year-on-year changes per (statement basis, measure): (date the change became known, change), so a surprise only uses changes known by then
        changes: dict[tuple[str, str], list[tuple[pd.Timestamp, float]]] = {}
        for k in range(len(g)):
            r = g.iloc[k]
            sue = rev_yoy = eps_ttm = None
            if r["basis"] is not None and pd.notna(r["basis"]):
                # the basis is chosen first (this quarter's); every comparison and the trailing sum use only quarters on that basis, filed by this filing
                same = g[(g["basis"] == r["basis"]) & (g["period_end"] <= r["period_end"]) & (g["filed_on"] <= r["filed_on"])]
                prev = same[(r["period_end"] - same["period_end"]).between(pd.Timedelta(days=350), pd.Timedelta(days=380))]
                if len(prev):
                    p = prev.iloc[-1]
                    measure = "eps" if pd.notna(r["eps"]) and pd.notna(p["eps"]) else "net_income"
                    now_e, then_e = r[measure], p[measure]
                    if pd.notna(now_e) and pd.notna(then_e):
                        change = float(now_e - then_e)
                        key = (str(r["basis"]), measure)
                        hist = [c for known, c in changes.get(key, []) if known <= r["filed_on"]][-SUE_HISTORY:]
                        if len(hist) >= SUE_MIN_HISTORY:
                            sd = float(np.std(hist, ddof=1))
                            # changes that barely vary (rounding noise) give no spread to judge a surprise by
                            sue = change / sd if sd > 1e-9 * max(1.0, abs(float(np.mean(hist)))) else None
                        changes.setdefault(key, []).append((max(r["filed_on"], p["filed_on"]), change))
                    if pd.notna(r["revenue"]) and pd.notna(p["revenue"]) and p["revenue"] > 0:
                        rev_yoy = float(r["revenue"] / p["revenue"] - 1.0)
                last4 = same.tail(4)
                if len(last4) == 4 and last4["eps"].notna().all() and (last4["period_end"].iloc[-1] - last4["period_end"].iloc[0]).days <= 300:
                    eps_ttm = float(last4["eps"].sum())
            out.append({"instrument_id": iid, "known_from": r["filed_on"] + pd.Timedelta(days=1), "sue": sue, "rev_yoy": rev_yoy, "eps_ttm": eps_ttm})
    return pd.DataFrame(out, columns=cols)


def attach_results(rows: pd.DataFrame, results: pd.DataFrame) -> pd.DataFrame:
    """The latest result known by each row's day (as of the session after filing), or NaN when none or stale."""
    out = rows.copy()
    for c in ("sue", "rev_yoy", "ep", "days_since_result"):
        out[c] = np.nan
    if results.empty or out.empty:
        return out
    left = out[["instrument_id", "d", "close"]].reset_index()
    left["d"] = pd.to_datetime(left["d"]).astype("datetime64[ns]")
    left = left.sort_values("d")
    right = results.assign(known_from=pd.to_datetime(results["known_from"]).astype("datetime64[ns]")).sort_values("known_from")
    m = pd.merge_asof(left, right, left_on="d", right_on="known_from", by="instrument_id", direction="backward")
    days = (m["d"] - m["known_from"]).dt.days
    fresh = days.notna() & (days <= RESULT_STALE_DAYS)
    m = m.set_index("index")
    fresh.index = m.index
    out.loc[m.index, "sue"] = pd.to_numeric(m["sue"], errors="coerce").where(fresh)
    out.loc[m.index, "rev_yoy"] = pd.to_numeric(m["rev_yoy"], errors="coerce").where(fresh)
    out.loc[m.index, "ep"] = (pd.to_numeric(m["eps_ttm"], errors="coerce") / m["close"]).where(fresh)
    out.loc[m.index, "days_since_result"] = days.where(fresh)
    return out


# ───────────────────────── announcements ─────────────────────────
def _sessions(bars: pd.DataFrame) -> dict[Any, np.ndarray]:
    return {iid: g["d"].to_numpy() for iid, g in bars.groupby("instrument_id", sort=False)}


def market_index(bars: pd.DataFrame) -> pd.Series:
    """Cumulative log return of the median stock, by day, for measuring a move against the market."""
    r = bars.groupby("instrument_id", sort=False)["close"].pct_change()
    med = r.groupby(bars["d"]).median().sort_index().fillna(0.0).clip(-0.2, 0.2)
    return np.log1p(med).cumsum()


def event_reactions(events: pd.DataFrame, bars: pd.DataFrame) -> pd.DataFrame:
    """Each announcement's move against the median stock over EVENT_WINDOW sessions, starting the session after it was published, and the day that move
    became known. events columns: instrument_id, published (date), category."""
    cols = ["instrument_id", "category", "t0", "known", "reaction"]
    if events.empty or bars.empty:
        return pd.DataFrame(columns=cols)
    sess = _sessions(bars)
    close = {iid: g["close"].to_numpy() for iid, g in bars.groupby("instrument_id", sort=False)}
    mkt = market_index(bars)
    out = []
    ev = events.copy()
    ev["published"] = pd.to_datetime(ev["published"])
    for iid, g in ev.groupby("instrument_id", sort=False):
        days = sess.get(iid)
        if days is None or len(days) == 0:
            continue
        idx = np.searchsorted(days, g["published"].to_numpy(dtype="datetime64[ns]"), side="right")
        for (cat, i0) in zip(g["category"], idx):
            i1 = i0 + EVENT_WINDOW
            if i1 >= len(days):
                continue
            t0, t1 = days[i0], days[i1]
            stock = close[iid][i1] / close[iid][i0] - 1.0
            m = float(np.expm1(mkt.get(t1, np.nan) - mkt.get(t0, np.nan)))
            if not np.isfinite(stock) or not np.isfinite(m):
                continue
            out.append({"instrument_id": iid, "category": cat, "t0": t0, "known": t1, "reaction": stock - m})
    return pd.DataFrame(out, columns=cols)


def category_scores(reactions: pd.DataFrame) -> pd.DataFrame:
    """Each announcement with the average move of EARLIER announcements of its type (only those whose move was known before it), or NaN when fewer than
    EVENT_MIN_COUNT came before."""
    if reactions.empty:
        return reactions.assign(score=pd.Series(dtype=float))
    parts = []
    for _, g in reactions.groupby("category", sort=False):
        known = g.sort_values("known")
        k = known["known"].to_numpy(dtype="datetime64[ns]")
        cs = np.concatenate([[0.0], np.cumsum(known["reaction"].to_numpy(dtype=float))])
        n = np.searchsorted(k, g["t0"].to_numpy(dtype="datetime64[ns]"), side="left")
        score = np.where(n >= EVENT_MIN_COUNT, cs[n] / np.maximum(n, 1), np.nan)
        parts.append(g.assign(score=score))
    return pd.concat(parts).sort_values(["instrument_id", "t0"])


def attach_events(rows: pd.DataFrame, scored: pd.DataFrame, bars: pd.DataFrame, lookback: int) -> pd.DataFrame:
    """Per row: the mean type score of the stock's announcements whose first tradable session falls in the last ``lookback`` sessions up to the row's day,
    and how many announcements there were."""
    out = rows.copy()
    out["event_score"] = np.nan
    out["event_count"] = 0.0
    if scored.empty or out.empty:
        return out
    sess = _sessions(bars)
    by_inst = {iid: g for iid, g in scored.groupby("instrument_id", sort=False)}
    for iid, idx in out.groupby("instrument_id", sort=False).groups.items():
        g = by_inst.get(iid)
        days = sess.get(iid)
        if g is None or days is None:
            continue
        n = len(days)
        pos = np.searchsorted(days, g["t0"].to_numpy(dtype="datetime64[ns]"))
        has = np.isfinite(g["score"].to_numpy(dtype=float))
        cnt = np.bincount(pos, minlength=n + 1)[:n + 1].astype(float)
        ssum = np.bincount(pos[has], weights=g["score"].to_numpy(dtype=float)[has], minlength=n + 1)[:n + 1]
        scnt = np.bincount(pos[has], minlength=n + 1)[:n + 1].astype(float)
        c_cnt, c_sum, c_scnt = (np.concatenate([[0.0], np.cumsum(a)]) for a in (cnt, ssum, scnt))
        rd = out.loc[idx, "d"].to_numpy(dtype="datetime64[ns]")
        hi = np.searchsorted(days, rd, side="right")          # sessions up to and including the row's day
        lo = np.maximum(hi - lookback, 0)
        total = c_cnt[hi] - c_cnt[lo]
        sc = c_scnt[hi] - c_scnt[lo]
        out.loc[idx, "event_count"] = total
        out.loc[idx, "event_score"] = np.where(sc > 0, (c_sum[hi] - c_sum[lo]) / np.maximum(sc, 1), np.nan)
    return out


def cross_rank(rows: pd.DataFrame, columns: Iterable[str]) -> pd.DataFrame:
    """Each column's percentile among that day's stocks that have it (unknown stays unknown)."""
    out = rows.copy()
    for c in columns:
        out[f"{c}_pct"] = out.groupby("d")[c].rank(pct=True)
    return out


# ───────────────────────── models ─────────────────────────
def _matrix(df: pd.DataFrame, cols: Sequence[str]) -> np.ndarray:
    return df[list(cols)].to_numpy(dtype=float)


def fit_predict(train: pd.DataFrame, test: pd.DataFrame, cols: Sequence[str], kind: str, seeds: Sequence[int] = (0,)) -> np.ndarray:
    """Predicted forward rank (centred) for the test rows. 'ridge' fills unknowns with the middle; 'trees' learns from unknowns as they are."""
    y = train["fwd_rank"].to_numpy(dtype=float) - 0.5
    if kind == "ridge":
        def prep(df: pd.DataFrame) -> np.ndarray:
            x = np.nan_to_num(_matrix(df, cols), nan=0.5) - 0.5
            return np.hstack([np.ones((len(x), 1)), x])
        x = prep(train)
        lam = 1.0 * len(x) / 100.0
        reg = lam * np.eye(x.shape[1])
        reg[0, 0] = 0.0
        beta = np.linalg.solve(x.T @ x + reg, x.T @ y)
        return prep(test) @ beta
    from sklearn.ensemble import HistGradientBoostingRegressor
    cols = [c for c in cols if train[c].nunique(dropna=True) >= 2]       # an input not yet known in the training years teaches nothing
    if not cols:
        return np.zeros(len(test))
    preds = []
    for s in seeds:
        m = HistGradientBoostingRegressor(learning_rate=0.05, max_iter=250, max_leaf_nodes=31, min_samples_leaf=300, l2_regularization=1.0,
                                          max_features=0.7, random_state=s)
        m.fit(_matrix(train, cols), y)
        preds.append(m.predict(_matrix(test, cols)))
    return np.mean(preds, axis=0)


def neutralise(pred: np.ndarray, rows: pd.DataFrame, cols: Sequence[str] = NEUTRAL_COLUMNS, share: float = NEUTRAL_SHARE) -> np.ndarray:
    """Take out ``share`` of the prediction's straight-line lean on a few risky features, day by day."""
    out = np.asarray(pred, dtype=float).copy()
    have = [c for c in cols if c in rows]
    if not have:
        return out
    for _, idx in rows.reset_index(drop=True).groupby(rows["d"].to_numpy()).indices.items():
        x = np.nan_to_num(rows[have].to_numpy(dtype=float)[idx], nan=0.5) - 0.5
        x = np.hstack([np.ones((len(idx), 1)), x])
        if len(idx) <= x.shape[1]:
            continue
        beta, *_ = np.linalg.lstsq(x, out[idx], rcond=None)
        out[idx] = out[idx] - share * (x[:, 1:] @ beta[1:])
    return out


# ───────────────────────── outcomes ─────────────────────────
def labelled_next(feat: pd.DataFrame, horizon: str) -> pd.DataFrame:
    """Like engine_v4_wide.labelled, but the trade is entered at the next session's close (the signal is only known after the close it was computed
    on) and held for the horizon from there. finish = the session the outcome is known. Rows whose window spans a data jump are dropped."""
    n = w.HORIZON_DAYS[horizon]
    f = feat.copy()
    g = f.groupby("symbol", sort=False)
    f["entry_close"] = g["close"].shift(-1)
    f["fwd_close"] = g["close"].shift(-(n + 1))
    f["finish"] = g["d"].shift(-(n + 1))
    ahead = g["_jump"].transform(lambda x: x[::-1].rolling(n + 1, min_periods=1).sum()[::-1].shift(-1))
    f = f[f[list(w.RANKED)].notna().all(axis=1) & f["entry_close"].notna() & f["fwd_close"].notna() & (ahead.fillna(1) == 0)]
    dates = np.sort(f["d"].unique())
    keep = set(dates[::w.SAMPLE_EVERY[horizon]])
    f = f[f["d"].isin(keep)].copy()
    f["fwd_ret"] = f["fwd_close"] / f["entry_close"] - 1.0
    med = f.groupby("d")["fwd_ret"].transform("median")
    f["win"] = ((f["fwd_ret"] - COST) > med).astype(float)
    f["fwd_rank"] = f.groupby("d")["fwd_ret"].rank(pct=True)
    return f.sort_values(["d", "symbol"]).reset_index(drop=True)


# ───────────────────────── scoring ─────────────────────────
def day_scores(rows: pd.DataFrame, pred: np.ndarray) -> pd.DataFrame:
    """Per test day: rank correlation of the prediction with the forward return, the top fifth's forward return on its own, against the median stock
    and against the bottom fifth, after costs and slippage, and which stocks made the top fifth (for turnover)."""
    df = pd.DataFrame({"d": rows["d"].to_numpy(), "p": pred, "r": rows["fwd_ret"].to_numpy(dtype=float), "s": rows["symbol"].to_numpy()})
    out = []
    for d, g in df.groupby("d"):
        if len(g) < w.MIN_STOCKS_PER_DAY:
            continue
        ic = g["p"].rank().corr(g["r"].rank())
        q = g["p"].rank(pct=True)
        top, bot = g.loc[q > 1 - TOP, "r"], g.loc[q <= TOP, "r"]
        med = g["r"].median()
        out.append({"d": d, "ic": ic, "top_ret": top.mean() - COST, "med_ret": med, "top_excess": top.mean() - med - COST,
                    "spread": top.mean() - bot.mean() - 2 * COST, "top_set": frozenset(g.loc[q > 1 - TOP, "s"])})
    return pd.DataFrame(out, columns=DAY_COLUMNS)


DAY_COLUMNS = ["d", "ic", "top_ret", "med_ret", "top_excess", "spread", "top_set"]


def _curve(returns: pd.Series) -> pd.Series:
    return (1.0 + returns.astype(float)).cumprod()


def _drawdown(curve: pd.Series) -> float | None:
    """Worst fall of a money curve from its previous high, as a fraction (0.25 = a 25% fall)."""
    if curve.empty:
        return None
    return float((1.0 - curve / curve.cummax()).max())


def summarise(days: pd.DataFrame, horizon: str) -> dict[str, Any]:
    """Overall and per-year scores. The t-value, turnover, money curves and yearly totals use test days a horizon apart (one non-overlapping holding each),
    so overlapping outcomes don't count twice. Money is compounded: the top fifth's curve (after costs) and the median stock's curve; the relative curve
    is one over the other, so 'excess' and its worst fall are what holding the top fifth instead of the median stock would have done to the money."""
    empty = {"days": 0, "ic": None, "t": None, "top_excess": None, "spread": None, "turnover": None, "drawdown": None, "excess_drawdown": None,
             "excess_total": None, "years": {}}
    if days.empty:
        return empty
    days = days.sort_values("d").reset_index(drop=True)
    step = max(1, int(round(w.HORIZON_DAYS[horizon] / w.SAMPLE_EVERY[horizon])))
    held = days.iloc[::step].reset_index(drop=True)
    apart = held["ic"].dropna()
    t = float(apart.mean() / apart.std(ddof=1) * np.sqrt(len(apart))) if len(apart) > 2 and apart.std(ddof=1) > 0 else None
    turns = [1.0 - len(a & b) / len(b) for a, b in zip(held["top_set"].iloc[:-1], held["top_set"].iloc[1:]) if len(b)]
    strat, bench = _curve(held["top_ret"]), _curve(held["med_ret"])
    rel = strat / bench
    years = {}
    for y, g in days.groupby(days["d"].dt.year):
        h = held[held["d"].dt.year == y]
        if len(h):
            sy, by = float((1.0 + h["top_ret"]).prod()), float((1.0 + h["med_ret"]).prod())
        years[int(y)] = {"ic": round(float(g["ic"].mean()), 4), "top_excess": round(float(g["top_excess"].mean()), 4), "days": int(len(g)),
                         "top_return": round(sy - 1.0, 4) if len(h) else None, "median_return": round(by - 1.0, 4) if len(h) else None,
                         "excess_total": round(sy / by - 1.0, 4) if len(h) else None}
    return {"days": int(len(days)), "ic": round(float(days["ic"].mean()), 4), "t": None if t is None else round(t, 2),
            "top_excess": round(float(days["top_excess"].mean()), 4), "spread": round(float(days["spread"].mean()), 4),
            "turnover": round(float(np.mean(turns)), 3) if turns else None,
            "drawdown": None if (dd := _drawdown(strat)) is None else round(dd, 4),
            "excess_drawdown": None if (xd := _drawdown(rel)) is None else round(xd, 4),
            "excess_total": round(float(rel.iloc[-1]) - 1.0, 4), "years": years}


def meets_bar(s: dict[str, Any]) -> bool:
    """The bar on its own, failing closed: every figure must be known. Rank correlation and its t-value (high enough to survive testing several models),
    at least PASS['min_years'] test years, rank correlation, per-trade excess and the compounded excess positive in every test year, and the worst
    fall of the top fifth against the median stock within PASS['max_excess_drawdown']."""
    need = ("ic", "t", "top_excess", "spread", "turnover", "excess_drawdown", "excess_total")
    if any(s.get(k) is None for k in need) or len(s.get("years") or {}) < PASS["min_years"]:
        return False
    if s["ic"] < PASS["min_ic"] or s["t"] < PASS["min_t"] or s["excess_drawdown"] > PASS["max_excess_drawdown"]:
        return False
    for v in s["years"].values():
        if any(v.get(k) is None for k in ("ic", "top_excess", "excess_total")) or v["ic"] <= 0 or v["top_excess"] <= 0 or v["excess_total"] <= 0:
            return False
    return True


def passes(s: dict[str, Any], baseline: dict[str, Any] | None) -> bool:
    """A model passes only against a known baseline (no baseline, or any unknown baseline figure, fails): it meets the bar, beats the baseline on
    rank correlation, top-fifth excess and top-minus-bottom spread, and does not buy that with a much deeper relative fall or much more trading."""
    if baseline is None or not meets_bar(s):
        return False
    b = {k: baseline.get(k) for k in ("ic", "top_excess", "spread", "excess_drawdown", "turnover")}
    if any(v is None for v in b.values()):
        return False
    return (s["ic"] > b["ic"] and s["top_excess"] > b["top_excess"] and s["spread"] > b["spread"]
            and s["excess_drawdown"] <= b["excess_drawdown"] + PASS["max_drawdown_vs_baseline"]
            and s["turnover"] <= b["turnover"] + PASS["max_turnover_vs_baseline"])


_PREDS: dict[tuple[Any, ...], np.ndarray] = {}


def walk_forward(rows: pd.DataFrame, horizon: str, cols: Sequence[str], kind: str, seeds: Sequence[int] = (0,), neutral: bool = False) -> dict[str, Any]:
    """Test each calendar year after the first MIN_TRAIN_YEARS with a model trained only on rows whose outcome was known before the year began, less an
    embargo."""
    src = id(rows)
    rows = rows.sort_values(["d", "symbol"]).reset_index(drop=True)
    years = sorted(rows["d"].dt.year.unique())
    tested = []
    for y in years[MIN_TRAIN_YEARS:]:
        start = pd.Timestamp(year=int(y), month=1, day=1)
        test = rows[rows["d"].dt.year == y]
        train = rows[rows["finish"] < start - pd.Timedelta(days=EMBARGO_DAYS[horizon])]
        if len(train) < w.MIN_ROWS or len(test) == 0:
            continue
        key = (src, horizon, tuple(cols), kind, tuple(seeds), int(y))
        # the neutralised step runs right after the same plain step and reuses its models instead of training them again; a plain step always trains
        pred = _PREDS.get(key) if neutral else None
        if pred is None or len(pred) != len(test):
            pred = fit_predict(train, test, cols, kind, seeds)
        if not neutral:
            _PREDS.clear() if len(_PREDS) > 64 else None
            _PREDS[key] = pred
        if neutral:
            pred = neutralise(pred, test.reset_index(drop=True))
        tested.append(day_scores(test, pred))
    days = pd.concat(tested) if tested else pd.DataFrame(columns=DAY_COLUMNS)
    return summarise(days, horizon)


def steps(rows: pd.DataFrame) -> list[tuple[str, list[str], str, Sequence[int], bool]]:
    """The ladder compared on the same rows. Each step is judged against the baseline (``passes``); the script also says whether a step added anything
    over the step before it."""
    price = [c for c in PRICE_COLUMNS if c in rows]
    results = price + [c for c in RESULT_COLUMNS if c in rows]
    events = results + [c for c in EVENT_COLUMNS if c in rows]
    return [("straight-line, price only (baseline)", price, "ridge", (0,), False),
            ("trees, price only", price, "trees", (0,), False),
            ("trees, + quarterly results", results, "trees", (0,), False),
            ("trees, + announcements", events, "trees", (0,), False),
            ("trees, + three-model average", events, "trees", SEEDS, False),
            ("trees, + risk lean reduced", events, "trees", SEEDS, True)]


def survivorship(bars: pd.DataFrame, days: int = 30) -> dict[str, int]:
    """How many stocks' stored bars stop well before the latest day (delisted, suspended or dropped): their absence before then flatters results."""
    if bars.empty:
        return {"stocks": 0, "stopped_early": 0}
    last = bars.groupby("symbol")["d"].max()
    return {"stocks": int(len(last)), "stopped_early": int((last < bars["d"].max() - pd.Timedelta(days=days)).sum())}
