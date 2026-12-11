"""NIFTY 50 INDEX daily closes, Dhan first (the paid source), Yahoo (^NSEI) only for dates Dhan does not have. Used by the Nexus v2 factor rank and the calibration scripts; v1's
tracking-ETF benchmark (research_pipeline._benchmark_series) is unchanged. Source of every value is kept: bars are stored per source in market_bars (``dhan`` / ``yfinance``)."""
from __future__ import annotations

from typing import Any

from datetime import timezone
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

SYMBOL = "^NSEI"
IST = ZoneInfo("Asia/Kolkata")


def index_series(db: Session) -> tuple[pd.Series | None, dict[str, Any]]:
    from app.models import Instrument, MarketBar
    inst_id = db.scalar(select(Instrument.id).where(Instrument.symbol == SYMBOL, Instrument.asset_class == "index"))
    rows = [] if inst_id is None else db.execute(select(MarketBar.timestamp, MarketBar.close, MarketBar.source).where(
        MarketBar.instrument_id == inst_id, MarketBar.interval == "1d", MarketBar.source.in_(("dhan", "yfinance")))).all()
    dates = lambda ts: pd.Timestamp((ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(IST).date())      # noqa: E731 - the session date in IST
    dhan = {dates(ts): float(c) for ts, c, src in rows if src == "dhan"}
    yahoo = {dates(ts): float(c) for ts, c, src in rows if src == "yfinance"}
    if not dhan and not yahoo:
        return None, {"status": "unavailable", "reason": "No NIFTY 50 index bars are stored (run scripts/backfill_nifty_index.py and scripts/backfill_nifty_index_dhan.py)."}
    merged = {**yahoo, **dhan}                                    # Dhan wins on every date it has
    s = pd.Series(merged).sort_index()
    fallback_days = sorted(d for d in yahoo if d not in dhan)
    info = {"status": "available", "primary": "dhan" if dhan else "yfinance", "dhan_days": len(dhan), "yahoo_fallback_days": len(fallback_days), "bars": len(s),
            "first": str(s.index[0].date()), "last": str(s.index[-1].date()), "first_dhan": str(min(dhan).date()) if dhan else None,
            "join": f"Yahoo used only before {min(dhan).date()} and on {len([d for d in fallback_days if d > min(dhan)])} later gap days" if dhan and fallback_days else None}
    return s, info


def refresh_from_dhan(db: Session, days: int = 30) -> dict[str, Any]:
    """Nightly top-up of the NIFTY 50 INDEX daily bars from Dhan (IDX_I, security id 13), the recent window of scripts/backfill_nifty_index_dhan.py.

    Read-only market data with the owner's stored Dhan session (no order endpoint). Without it the index stopped at the last manual backfill, so the
    stock verdict's 60-day relative strength (which needs an index bar within 7 days of the stock's) went unknown for every stock. Never raises."""
    from datetime import datetime, timedelta
    from uuid import uuid4

    from sqlalchemy.dialects.postgresql import insert

    from app.api.market_data import _market_data_credentials
    from app.models import BrokerCredential, Instrument, MarketBar

    try:
        inst = db.scalar(select(Instrument).where(Instrument.symbol == SYMBOL, Instrument.asset_class == "index"))
        if inst is None:
            return {"status": "skipped", "reason": "no ^NSEI instrument (run scripts/backfill_nifty_index.py once)"}
        cred = db.scalar(select(BrokerCredential).where(BrokerCredential.broker == "dhan"))
        if cred is None:
            return {"status": "skipped", "reason": "no Dhan credential"}
        _, provider, _ = _market_data_credentials(db, cred.user_id, "dhan")
        if provider is None:
            return {"status": "skipped", "reason": "Dhan session unavailable"}
        end = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        start = end - timedelta(days=days)
        bars = provider.adapter.get_historical_bars(provider.tokens["access_token"], provider.tokens, "IDX_I", "13", "1d",
                                                    start.astimezone(timezone.utc), end.astimezone(timezone.utc), instrument="INDEX")
        now = datetime.now(timezone.utc)
        uniq = {b.timestamp: b for b in bars if b.timestamp.astimezone(IST).date() < now.astimezone(IST).date() or now.astimezone(IST).hour >= 16}
        if not uniq:
            return {"status": "empty"}
        rows = [{"id": uuid4(), "instrument_id": inst.id, "interval": "1d", "timestamp": b.timestamp, "open": b.open, "high": b.high, "low": b.low, "close": b.close,
                 "volume": b.volume, "source": "dhan", "retrieved_at": now, "is_synthetic": False} for b in sorted(uniq.values(), key=lambda b: b.timestamp)]
        db.execute(insert(MarketBar).values(rows).on_conflict_do_nothing(constraint="uq_market_bars_instrument_interval_time_source"))
        db.commit()
        return {"status": "ok", "bars": len(rows), "last": str(max(uniq).astimezone(IST).date())}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return {"status": "failed", "error_class": type(exc).__name__}
