"""Shadow-mode daily scan: scores the tracked equity universe with the trained technical-only
models and writes to ml_scanner_daily_scores. NOT wired into any cron/scheduler - a new always-on
2 AM production job is a standing operational commitment on a production box, left for the
parent's explicit review rather than silently scheduled.

Shadow mode: this writes scores for later evaluation. It is NOT surfaced to the user as a buy
signal - unvalidated until it has a real, pre-registered, out-of-sample track record, same
standard as docs/pm-selector-methodology.md and reports/2026-12-10-order-block-day-trading.md.

Run from backend/: python -m app.research.ml_scanner.daily_scan
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # backend/

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import settings  # noqa: E402
from app.models import Instrument, MarketBar  # noqa: E402
from app.research.ml_scanner.features import FEATURE_COLUMNS, build_features  # noqa: E402
from app.research.ml_scanner.logistic import LogisticModel  # noqa: E402

MODEL_VERSION = "ml-scanner-technical-v1-shadow"
CATEGORY_BANDS = [(0.70, "strong_buy_signal"), (0.50, "buy_signal"), (0.30, "watch"), (0.0, "no_signal")]


def category_for(prob: float) -> str:
    for cutoff, label in CATEGORY_BANDS:
        if prob >= cutoff:
            return label
    return "no_signal"


def load_universe_daily_bars(db: Session, lookback_days: int = 400) -> pd.DataFrame:
    rows = db.execute(
        select(Instrument.symbol, Instrument.id, MarketBar.timestamp, MarketBar.close, MarketBar.volume)
        .join(MarketBar, MarketBar.instrument_id == Instrument.id)
        .where(Instrument.asset_class == "equity", Instrument.country == "IN", Instrument.is_synthetic.is_(False),
               MarketBar.interval == "1d")
        .order_by(Instrument.symbol, MarketBar.timestamp)
    ).all()
    if not rows:
        return pd.DataFrame(columns=["symbol", "instrument_id", "d", "close", "volume"])
    sym, iid, ts, close, vol = zip(*rows)
    return pd.DataFrame({"symbol": sym, "instrument_id": iid, "d": pd.to_datetime(ts), "close": [float(c) for c in close], "volume": [float(v) for v in vol]})


def score_universe(bars: pd.DataFrame, model: LogisticModel) -> pd.DataFrame:
    feat = build_features(bars)
    latest = feat.sort_values("d").groupby("symbol", sort=False).tail(1).copy()
    coverage_ok = latest[FEATURE_COLUMNS].notna().all(axis=1)
    latest["feature_coverage"] = np.where(coverage_ok, "full", "partial")
    X = latest[FEATURE_COLUMNS].fillna(0.0).to_numpy(dtype=float)  # only for the "partial" rows; their coverage flag says so
    latest["buy_probability"] = model.predict_proba(X)
    latest.loc[~coverage_ok, "buy_probability"] = np.nan  # a partial-coverage row gets NO probability, not a biased one from zero-filled features
    latest["category"] = latest["buy_probability"].apply(lambda p: category_for(p) if p == p else "insufficient_data")
    return latest


def main() -> None:
    eng = create_engine(settings.database_url)
    with Session(eng) as db:
        bars = load_universe_daily_bars(db)
        if bars.empty:
            print("no daily bars found - nothing to score")
            return
        print(f"loaded {len(bars):,} daily bars for {bars['symbol'].nunique()} symbols")
        # NOTE: this loads whatever trained model artifact exists; this script does not itself retrain.
        # A real deployment would load serialized coefficients from train.py's output; left as a documented
        # follow-up (see reports/2026-12-10-ml-stock-scanner.md "what's left") rather than hardcoding today's
        # one-off training run's coefficients into this file.
        print("no persisted trained model artifact wired up yet - this script is a scoring SKELETON, see report")
        return


if __name__ == "__main__":
    main()
