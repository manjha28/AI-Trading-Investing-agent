"""GET /market-data/universe/stats: the extra Market watch columns (52-week range, relative volume, delivery %).

Read-only, from stored real data only: Dhan daily bars and the NSE full bhavcopy delivery % already kept by the
nightly job. Loaded after the main table so the table itself stays fast. Anything that cannot be derived is null with a
reason, never 0 or a favourable default. Decision support, not investment advice.
"""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.api.market_data import (
    _daily_session_date, _last_completed_session, _sessions_behind, _universe_instrument_ids, require_verified_market_session,
)
from app.db import get_db
from app.models import CorporateAction, Instrument, MarketBar, UserSession, WatchlistInstrument
from app.models.delivery import DeliveryPercentage
from app.models.market_watch import MarketWatchExtra

router = APIRouter(prefix="/market-data", tags=["market data"])

DISCLAIMER = "Decision support, not investment advice."
YEAR_DAYS = 370                 # calendar days read for the 52-week range (a little over a year, for holidays)
MIN_YEAR_SESSIONS = 200         # fewer stored sessions than this is not a 52-week range
VOLUME_DAYS = 40                # calendar days read for relative volume
VOLUME_SESSIONS = 20            # average of this many sessions before the last one
MIN_VOLUME_SESSIONS = 10
DELIVERY_DAYS = 20
SPLIT_DOWN, SPLIT_UP = Decimal("0.7"), Decimal("1.45")   # a one-day close ratio outside this is far more likely a split or bonus than a real move
CACHE_SECONDS = 15 * 60

_cache: dict[UUID, tuple[float, dict[str, Any]]] = {}
_cache_lock = threading.Lock()


def _q(value: Decimal, places: str) -> str:
    return str(value.quantize(Decimal(places)))


def compute(db: Session, instruments: dict[UUID, Instrument], now: datetime, split_ids: set[UUID]) -> dict[UUID, dict[str, Any]]:
    """Per-instrument stats. `split_ids` are instruments with a recorded split or bonus inside the year (range hidden)."""
    ids = list(instruments)
    if not ids:
        return {}
    out: dict[UUID, dict[str, Any]] = {iid: {"week52_high": None, "week52_low": None, "week52_reason": None, "week52_last_close": None,
                                             "rel_volume": None, "rel_volume_day": None, "rel_volume_reason": None,
                                             "delivery_pct": None, "delivery_day": None, "delivery_avg": None, "delivery_reason": None,
                                             "stale": False} for iid in ids}
    base = (MarketBar.instrument_id.in_(ids), MarketBar.interval == "1d", MarketBar.source == "dhan", MarketBar.is_synthetic.is_(False))

    # 52-week range: aggregated in the database (with the largest one-day close ratio, to catch an unadjusted split)
    since = now - timedelta(days=YEAR_DAYS)
    prev = func.lag(MarketBar.close).over(partition_by=MarketBar.instrument_id, order_by=MarketBar.timestamp)
    sub = (select(MarketBar.instrument_id.label("iid"), MarketBar.timestamp.label("ts"), MarketBar.high.label("high"),
                  MarketBar.low.label("low"), MarketBar.close.label("close"), prev.label("prev"))
           .where(*base, MarketBar.timestamp >= since).subquery())
    ratio = sub.c.close / sub.c.prev
    year = db.execute(select(sub.c.iid, func.max(sub.c.high), func.min(sub.c.low), func.count(), func.max(sub.c.ts),
                             func.max(ratio), func.min(ratio)).group_by(sub.c.iid)).all()
    newest: dict[UUID, date] = {}
    for iid, high, low, count, last_ts, up, down in year:
        row = out[iid]
        newest[iid] = _daily_session_date(last_ts)
        if count < MIN_YEAR_SESSIONS:
            row["week52_reason"] = f"only {count} stored sessions in the last year"
        elif iid in split_ids or (up is not None and Decimal(str(up)) >= SPLIT_UP) or (down is not None and Decimal(str(down)) <= SPLIT_DOWN):
            row["week52_reason"] = "a split or bonus in the last year may distort the range"
        elif high is None or low is None or Decimal(str(high)) <= Decimal(str(low)):
            row["week52_reason"] = "no price range stored"
        else:
            row["week52_high"], row["week52_low"] = str(Decimal(str(high))), str(Decimal(str(low)))

    # last close and relative volume: last session's volume against the average of the sessions before it
    series: dict[UUID, list[tuple[date, Decimal, Decimal]]] = {}
    for iid, ts, close, volume in db.execute(
            select(MarketBar.instrument_id, MarketBar.timestamp, MarketBar.close, MarketBar.volume)
            .where(*base, MarketBar.timestamp >= now - timedelta(days=VOLUME_DAYS))
            .order_by(MarketBar.instrument_id, MarketBar.timestamp.desc())):
        series.setdefault(iid, []).append((_daily_session_date(ts), close, volume))
    for iid, inst in instruments.items():
        row = out[iid]
        bars = series.get(iid, [])
        if not bars:
            row["stale"] = True
            row["rel_volume_reason"] = "no stored daily bars"
            row["week52_reason"] = row["week52_reason"] or "no stored daily bars"
            continue
        last_day, last_close, last_volume = bars[0]
        behind = _sessions_behind(inst, last_day, _last_completed_session(inst, now)) if last_day < _last_completed_session(inst, now) else 0
        row["stale"] = behind >= 2
        if row["stale"]:
            # true for its own date, but not current: never shown as today's figure
            row["week52_high"] = row["week52_low"] = None
            row["week52_reason"] = row["rel_volume_reason"] = f"last stored close is {last_day.isoformat()}"
            continue
        row["week52_last_close"] = str(last_close)
        prior = [v for _d, _c, v in bars[1:1 + VOLUME_SESSIONS]]
        if len(prior) < MIN_VOLUME_SESSIONS:
            row["rel_volume_reason"] = f"only {len(prior)} earlier sessions stored"
        else:
            avg = sum(prior, Decimal(0)) / len(prior)
            if avg <= 0:
                row["rel_volume_reason"] = "no traded volume in the earlier sessions"
            else:
                row["rel_volume"], row["rel_volume_day"] = _q(last_volume / avg, "0.01"), last_day.isoformat()

    # delivery %: the NSE bhavcopy figure for the last stored session, and the average of the ones before it
    symbols = {inst.symbol.upper(): iid for iid, inst in instruments.items()}
    by: dict[str, dict[date, Decimal]] = {}
    for sym, day, pct, series_kind in db.execute(
            select(DeliveryPercentage.symbol, DeliveryPercentage.session_date, DeliveryPercentage.deliv_per, DeliveryPercentage.series)
            .where(DeliveryPercentage.symbol.in_(list(symbols)), DeliveryPercentage.session_date >= (now - timedelta(days=DELIVERY_DAYS)).date())):
        days = by.setdefault(sym, {})
        if day not in days or series_kind == "EQ":
            days[day] = pct
    for sym, iid in symbols.items():
        row = out[iid]
        days = by.get(sym)
        if not days:
            row["delivery_reason"] = "no delivery figure stored for this symbol"
            continue
        ordered = sorted(days, reverse=True)
        latest = ordered[0]
        if iid in newest and latest < newest[iid] - timedelta(days=7):
            row["delivery_reason"] = f"last delivery figure is {latest.isoformat()}"
            continue
        row["delivery_pct"], row["delivery_day"] = _q(days[latest], "0.1"), latest.isoformat()
        prior = [days[d] for d in ordered[1:]]
        if len(prior) >= 3:
            row["delivery_avg"] = _q(sum(prior, Decimal(0)) / len(prior), "0.1")
    return out


@router.get("/universe/stats")
def get_market_universe_stats(
    response: Response,
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """52-week range, relative volume and delivery % for the caller's Market watch instruments. Shared market data,
    cached for 15 minutes per instrument. Decision support, not investment advice."""
    response.headers["Cache-Control"] = "no-store"
    ids = _universe_instrument_ids(db) | set(db.scalars(
        select(MarketWatchExtra.instrument_id).where(MarketWatchExtra.user_id == active_session.user_id))) | set(db.scalars(
        select(WatchlistInstrument.instrument_id).where(WatchlistInstrument.user_id == active_session.user_id)))
    now = datetime.now(timezone.utc)
    clock = time.monotonic()
    with _cache_lock:
        fresh = {iid: hit[1] for iid in ids if (hit := _cache.get(iid)) and clock - hit[0] < CACHE_SECONDS}
    missing = ids - set(fresh)
    # a split or bonus the caller recorded always hides the range for them, so instruments with one are never served from cache
    split_ids = set(db.scalars(select(CorporateAction.instrument_id).where(
        CorporateAction.user_id == active_session.user_id, CorporateAction.instrument_id.in_(list(ids)) if ids else False,
        CorporateAction.action_type.in_(("split", "bonus")), CorporateAction.ex_date >= (now - timedelta(days=YEAR_DAYS)).date())))
    missing |= split_ids & ids
    if missing:
        instruments = {i.id: i for i in db.scalars(select(Instrument).where(Instrument.id.in_(list(missing)), Instrument.is_synthetic.is_(False)))}
        computed = compute(db, instruments, now, split_ids)
        with _cache_lock:
            for iid, stats in computed.items():
                if iid not in split_ids:
                    _cache[iid] = (clock, stats)
        fresh.update(computed)
    return {
        "stats": {str(iid): stats for iid, stats in fresh.items()},
        "notes": {
            "week52": "Highest high and lowest low of the stored daily bars over the last year. Hidden when a split or bonus may distort it.",
            "rel_volume": "Last completed session's volume divided by the average of the 20 sessions before it.",
            "delivery": "Share of traded quantity marked for delivery, from the NSE bhavcopy, for the symbols the app tracks.",
        },
        "disclaimer": DISCLAIMER,
    }
