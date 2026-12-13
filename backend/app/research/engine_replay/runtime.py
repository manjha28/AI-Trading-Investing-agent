"""Score today's stocks with the 0.3 wider model, using the very feature code the replay used on past dates (features.stock_features), fed from the app's stored data:
Dhan daily bars, the NIFTY 50 index, the factor rank across the tracked universe, the stored delivery shares and the stored yearly results.
Reading every stock takes about a minute, so the result is kept in memory for the day (per newest session and set of stocks). Never raises."""
from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any, Sequence

import pandas as pd

from app.research.engine_replay import features as F
from app.research.engine_replay import model as M
from app.research.engine_replay import replay as R

logger = logging.getLogger(__name__)
_CACHE: dict[tuple[Any, ...], dict[Any, dict[str, dict[str, Any]]]] = {}


def _delivery(db: Any, symbols: list[str]) -> dict[str, pd.Series]:
    from sqlalchemy import select

    from app.models import DeliveryPercentage
    since = date.today() - timedelta(days=260)
    rows = db.execute(select(DeliveryPercentage.symbol, DeliveryPercentage.session_date, DeliveryPercentage.series, DeliveryPercentage.deliv_per)
                      .where(DeliveryPercentage.symbol.in_(symbols), DeliveryPercentage.session_date >= since)).all()
    if not rows:
        return {}
    df = pd.DataFrame(rows, columns=["symbol", "d", "series", "deliv_per"])
    df["rank"] = df["series"].map({"EQ": 0, "BE": 1, "BZ": 2}).fillna(9)
    df = df.sort_values(["symbol", "d", "rank"]).drop_duplicates(["symbol", "d"])
    return {s: pd.Series(g["deliv_per"].astype(float).to_numpy(), index=pd.to_datetime(g["d"])) for s, g in df.groupby("symbol")}


def _factor(db: Any) -> dict[Any, dict[str, float | None]]:
    from app.services import factor_rank
    try:
        _, table, _ = factor_rank._load(db)
    except Exception:  # noqa: BLE001 - the factor rank is one input family; unknown when it cannot be built
        return {}
    if not table:
        return {}
    out: dict[Any, dict[str, float | None]] = {}
    for iid in table["raw"].index:
        row = {k: (None if pd.isna(v) else float(v)) for k, v in table["raw"].loc[iid].items()}
        for h in F.HZ:
            v = table[h].loc[iid, "percentile"]
            row[f"rank_{F.PREFIX[h]}"] = None if pd.isna(v) else float(v)
        out[iid] = row
    return out


def rows_for(db: Any, instrument_ids: Sequence[Any]) -> tuple[pd.DataFrame, dict[str, Any]]:
    """One row per stock for its newest stored session, with the replay's columns; and {symbol: instrument_id}."""
    from sqlalchemy import select

    from app.models import Instrument
    from app.research.multibagger_ml import history as MH
    from app.services import benchmark_index
    from app.services import research_pipeline as rp

    insts = {i.id: i.symbol for i in db.scalars(select(Instrument).where(Instrument.id.in_(list(instrument_ids))))}
    frames = {}
    for iid, sym in insts.items():
        fr = rp._daily_frame(db, iid, None, limit=F.WINDOW_BARS)
        if fr is not None and len(fr) >= 260:
            frames[sym] = fr
    if not frames:
        return pd.DataFrame(), {}
    newest = max(fr.index[-1] for fr in frames.values())
    frames = {s: fr for s, fr in frames.items() if fr.index[-1] >= newest - pd.Timedelta(days=7)}
    bench, _ = benchmark_index.index_series(db)
    if bench is None or len(bench) < 150:
        bench = rp._benchmark_series(db)
    by_sym = {s: i for i, s in insts.items()}
    fac = _factor(db)
    dl = _delivery(db, list(frames))
    try:
        fund = R.Fundamentals(MH.load_db(db, symbols=list(frames), since=date.today() - timedelta(days=365 * 6)))
    except Exception:  # noqa: BLE001 - results are one input family
        fund = None
    fr_all = {s: fr.assign(traded_value=fr["close"] * fr["volume"]) for s, fr in frames.items()}
    reg = R.regime_on(newest, list(fr_all), {s: fr.loc[:newest] for s, fr in fr_all.items()}, bench)
    rows = []
    for s, fr in frames.items():
        as_of = fr.index[-1]
        try:
            feats, _ = F.stock_features(fr[["open", "high", "low", "close", "volume"]], None if bench is None else bench.loc[:as_of], as_of,
                                        delivery=dl.get(s), factor_inputs=fac.get(by_sym[s]), fund=None if fund is None else fund.on(as_of, s))
        except Exception as exc:  # noqa: BLE001 - one stock's failure skips only that stock
            logger.warning("engine_replay_runtime_stock_failed symbol=%s error=%s", s, type(exc).__name__)
            continue
        rows.append({"symbol": s, "d": newest, **reg, **feats})
    return pd.DataFrame(rows), by_sym


def score_universe(db: Any, instrument_ids: Sequence[Any], model: dict[str, Any]) -> dict[Any, dict[str, dict[str, Any]]]:
    key = (model.get("built_at"), date.today(), tuple(sorted(str(i) for i in instrument_ids)))
    if key in _CACHE:
        return _CACHE[key]
    t = time.time()
    try:
        df, by_sym = rows_for(db, instrument_ids)
        if len(df) < 30:
            return {}
        scored = M.score_rows(df, model)
        out = {by_sym[s]: v for s, v in scored.items() if s in by_sym}
    except Exception as exc:  # noqa: BLE001 - the model is one input among several; a failure must not stop the report
        logger.warning("engine_replay_runtime_failed error_class=%s", type(exc).__name__)
        return {}
    _CACHE.clear()
    _CACHE[key] = out
    logger.info("engine_replay_runtime_scored stocks=%s seconds=%.0f", len(out), time.time() - t)
    return out
