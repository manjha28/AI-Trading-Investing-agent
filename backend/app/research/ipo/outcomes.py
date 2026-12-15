"""Listing outcome: listing-day open and close, and the close about 30 days later, against the final issue price.

Dhan's daily candles (the owner's data source, through the app's existing history path) give the trading days. Dhan's history is adjusted for later splits and
bonuses, which Dhan cannot undo, so when NSE can be reached the prices themselves come from NSE's own daily file for those dates (listing_prices): the prices as
they traded. Such an outcome is stored with source 'dhan_nse'; one on Dhan's prices alone stays 'dhan' and is checked again later ('dhan_unmatched' when NSE's
file for the day does not hold the symbol). Nothing is estimated: no candle
on the listing day means no outcome."""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Instrument, MarketBar, User
from app.models.ipo import IpoIssue, IpoOutcome

logger = logging.getLogger(__name__)
IST_OFFSET = timedelta(hours=5, minutes=30)


def _instrument(db: Session, symbol: str) -> Instrument | None:
    return db.scalar(select(Instrument).where(func.upper(Instrument.symbol) == symbol.upper(), Instrument.venue == "NSE", Instrument.asset_class == "equity",
                                              Instrument.is_synthetic.is_(False)).limit(1))


def instrument_for(db: Session, user_id: UUID, symbol: str, provider: Any = None) -> Instrument | None:
    """The NSE equity instrument for a listed IPO, added through Dhan's own instrument search when the app does not have it yet (exact symbol match only)."""
    inst = _instrument(db, symbol)
    if inst is not None:
        return inst
    from app.api.market_data import _upsert_provider_instrument, _validated_candidate
    from app.services.research_pipeline import dhan_only_provider
    provider = provider or dhan_only_provider(db, user_id)
    by_name = {p.name: p for p in getattr(provider, "providers", [provider])}
    for cand in provider.search_instruments(symbol, 10):
        if cand.symbol.upper() == symbol.upper() and cand.venue == "NSE" and cand.asset_class == "equity" and cand.provider in by_name:
            inst = _upsert_provider_instrument(db, _validated_candidate(by_name[cand.provider], cand), datetime.now(timezone.utc))
            db.flush()
            return inst
    return None


def _bars(db: Session, instrument_id: UUID, start: date, limit: int = 40) -> list[MarketBar]:
    since = datetime.combine(start, time(0), tzinfo=timezone.utc) - IST_OFFSET
    return list(db.scalars(select(MarketBar).where(MarketBar.instrument_id == instrument_id, MarketBar.interval == "1d", MarketBar.is_synthetic.is_(False),
                                                   MarketBar.timestamp >= since).order_by(MarketBar.timestamp).limit(limit)))


def _bar_day(bar: MarketBar) -> date:
    return (bar.timestamp + IST_OFFSET).date() if bar.timestamp.tzinfo else bar.timestamp.date()


def fetch_bars(db: Session, user_id: UUID, inst: Instrument, listing: date, provider: Any = None) -> None:
    from fastapi import HTTPException

    from app.api.market_data import MAX_BARS, sync_history
    from app.services.research_pipeline import dhan_only_provider
    provider = provider or dhan_only_provider(db, user_id)
    user = db.get(User, user_id)
    start = datetime.combine(listing - timedelta(days=3), time(0), tzinfo=timezone.utc)
    end = min(datetime.combine(listing + timedelta(days=50), time(0), tzinfo=timezone.utc), datetime.now(timezone.utc))
    try:
        sync_history(instrument_id=inst.id, start=start, end=end, background_tasks=None, interval="1d", limit=MAX_BARS, provider=provider, _user=user, db=db)
    except HTTPException as exc:
        db.rollback()
        logger.info("ipo_outcome_history_unavailable symbol=%s status=%s", inst.symbol, exc.status_code)


def pct(a: Decimal, b: Decimal) -> float:
    return round(float((a - b) / b * 100), 2)


# A first-day open below 40% or above 400% of the issue price has not happened on the mainboard; a candle like that is a price adjusted for a later split or bonus
# (Dhan's daily history is adjusted), not the listing day as it traded. Such an outcome is kept out of the track record and out of training.
PLAUSIBLE_OPEN_RATIO = (Decimal("0.4"), Decimal("4"))


def plausible(listing_open: Decimal | None, issue_price: Decimal | None) -> bool:
    if listing_open is None or issue_price is None or issue_price <= 0:
        return False
    lo, hi = PLAUSIBLE_OPEN_RATIO
    return lo <= Decimal(listing_open) / Decimal(issue_price) <= hi


def outcome_from_bars(bars: list[MarketBar], listing: date, issue_price: Decimal | None) -> dict[str, Any] | None:
    """Pure: the outcome from stored candles, or None when the first candle is not on the listing day (a candle within 3 days is accepted for a listing-date slip).
    The gains stay None when the first candle is not plausible against the issue price (see ``plausible``)."""
    if not bars:
        return None
    first = bars[0]
    if not (listing <= _bar_day(first) <= listing + timedelta(days=3)):
        return None
    out: dict[str, Any] = {"listing_date": _bar_day(first), "listing_open": Decimal(str(first.open)), "listing_close": Decimal(str(first.close)),
                           "day30_close": Decimal(str(bars[21].close)) if len(bars) > 21 else None, "gain_open_pct": None, "gain_close_pct": None}
    if issue_price is not None and issue_price > 0 and plausible(out["listing_open"], issue_price):
        out["gain_open_pct"] = pct(out["listing_open"], issue_price)
        out["gain_close_pct"] = pct(out["listing_close"], issue_price)
    return out


# NSE's close divided by Dhan's close is the adjustment Dhan applied. When it differs by more than this between the listing day and day 30, a split or bonus fell
# in between, so the day-30 close cannot be set against the issue price and is left out.
SAME_ADJUSTMENT = Decimal("0.02")


def with_exchange_prices(got: dict[str, Any], *, dhan_close: Decimal, dhan_close30: Decimal | None, nse_first: tuple[Decimal | None, Decimal] | None,
                         nse_30: tuple[Decimal | None, Decimal] | None, issue_price: Decimal | None) -> dict[str, Any] | None:
    """Pure: the outcome with NSE's listing-day open and close as traded, and NSE's day-30 close when no split or bonus came in between. None when NSE has no
    price for the listing day (the outcome then stays on Dhan's prices)."""
    if nse_first is None or not dhan_close:
        return None
    op, cl = nse_first
    factor = cl / Decimal(dhan_close)
    out = dict(got)
    out["listing_close"] = cl
    out["listing_open"] = op if op is not None else (Decimal(got["listing_open"]) * factor).quantize(Decimal("0.01"))
    out["day30_close"] = None
    if nse_30 is not None and dhan_close30:
        if abs((nse_30[1] / Decimal(dhan_close30)) / factor - 1) <= SAME_ADJUSTMENT:
            out["day30_close"] = nse_30[1]
    out["gain_open_pct"] = out["gain_close_pct"] = None
    if issue_price is not None and issue_price > 0:
        out["gain_open_pct"] = pct(out["listing_open"], issue_price)
        out["gain_close_pct"] = pct(out["listing_close"], issue_price)
    return out


def record(db: Session, user_id: UUID, issue: IpoIssue, *, provider: Any = None, now: datetime | None = None, nse: Any = None) -> IpoOutcome | None:
    """Stores the issue's listing outcome. With ``nse`` (a PoliteNse client) the prices are NSE's as traded on those dates; without it, Dhan's."""
    now = now or datetime.now(timezone.utc)
    if issue.status == "withdrawn":
        row = db.get(IpoOutcome, issue.id) or IpoOutcome(issue_id=issue.id, source="exchange", recorded_at=now)
        row.withdrawn, row.recorded_at = True, now
        db.merge(row)
        return row
    if not issue.symbol or not issue.listing_date or issue.listing_date > now.date():
        return None
    try:
        inst = instrument_for(db, user_id, issue.symbol, provider)
    except Exception as exc:  # noqa: BLE001 - Dhan's search failing must not stop NSE's own listing-day prices below
        db.rollback()
        logger.info("ipo_outcome_instrument_failed symbol=%s error_class=%s", issue.symbol, type(exc).__name__)
        inst = None
    bars: list[MarketBar] = []
    if inst is not None:
        bars = _bars(db, inst.id, issue.listing_date)
        if len(bars) < 22 and (now.date() - issue.listing_date).days > 1:
            fetch_bars(db, user_id, inst, issue.listing_date, provider)
            bars = _bars(db, inst.id, issue.listing_date)
    got = outcome_from_bars(bars, issue.listing_date, issue.issue_price)
    if got is None:
        # no daily candle from Dhan yet (a listing of today or yesterday, or a new symbol Dhan does not have): the listing day as traded, from NSE's own file
        got = nse_only(nse, issue) if nse is not None else None
        if got is None:
            return None
        return _store(db, issue, got, "nse", now)
    source = "dhan"
    if nse is not None:
        from app.research.ipo import listing_prices as LP
        bar30 = bars[21] if len(bars) > 21 else None
        first_day = LP.day_prices(nse, _bar_day(bars[0]))
        if first_day is not None:
            sym = (issue.symbol or "").upper()
            day30 = LP.day_prices(nse, _bar_day(bar30)) if bar30 is not None else None
            checked = with_exchange_prices(got, dhan_close=Decimal(str(bars[0].close)), dhan_close30=Decimal(str(bar30.close)) if bar30 is not None else None,
                                           nse_first=first_day.get(sym), nse_30=day30.get(sym) if day30 else None, issue_price=issue.issue_price)
            # NSE's file for the day was read but does not hold the symbol (renamed since): the outcome stays on Dhan's prices and is not looked up again
            got, source = (checked, "dhan_nse") if checked is not None else (got, "dhan_unmatched")
    return _store(db, issue, got, source, now)


def _store(db: Session, issue: IpoIssue, got: dict[str, Any], source: str, now: datetime) -> IpoOutcome:
    row = db.get(IpoOutcome, issue.id) or IpoOutcome(issue_id=issue.id, source=source, recorded_at=now)
    for k, v in got.items():
        setattr(row, k, v)
    row.issue_price, row.withdrawn, row.source, row.recorded_at = issue.issue_price, False, source, now
    db.add(row)
    db.flush()
    return row


NSE_SLIP_DAYS = 3        # a listing that slipped by a day or two is still found on its first trading day


def nse_only(nse: Any, issue: IpoIssue) -> dict[str, Any] | None:
    """The listing-day open and close as traded on NSE, from NSE's daily price file for the listing date (or the first of the next few days that holds the
    symbol), with the gains against the issue price. None when NSE has no such price yet. The day-30 close comes later, once Dhan's candles are there."""
    from app.research.ipo import listing_prices as LP
    sym = (issue.symbol or "").upper()
    if not sym or issue.listing_date is None:
        return None
    for back in range(NSE_SLIP_DAYS + 1):
        day = issue.listing_date + timedelta(days=back)
        if day.weekday() >= 5:
            continue
        rows = LP.day_prices(nse, day)
        if rows is None and (date.today() - day).days <= 1:
            try:                                                   # today's or yesterday's file may not be published yet: ask again at the next pass
                (LP._cache(nse) / f"{day:%Y%m%d}.none").unlink(missing_ok=True)
            except OSError:
                pass
        if not rows or sym not in rows:
            continue
        op, cl = rows[sym]
        out: dict[str, Any] = {"listing_date": day, "listing_open": op, "listing_close": cl, "day30_close": None, "gain_open_pct": None, "gain_close_pct": None}
        if issue.issue_price is not None and issue.issue_price > 0:
            if op is not None:
                out["gain_open_pct"] = pct(op, issue.issue_price)
            out["gain_close_pct"] = pct(cl, issue.issue_price)
        return out
    return None


def nifty_change_before(db: Session, day: date | None, days: int = 30) -> float | None:
    """NIFTY 50 % change over the ``days`` calendar days before ``day``, from stored daily candles. None when either end is missing."""
    if day is None:
        return None
    from app.services.research_pipeline import _benchmark_series
    s = _benchmark_series(db)
    if s is None or s.empty:
        return None
    import pandas as pd
    before = s[s.index < pd.Timestamp(day)]
    start = s[s.index <= pd.Timestamp(day - timedelta(days=days))]
    if before.empty or start.empty or (pd.Timestamp(day) - before.index[-1]).days > 7:
        return None
    return round(float(before.iloc[-1] / start.iloc[-1] - 1) * 100, 2)
