"""Delivery % and futures open interest for the zone board. Read-only, from stored data only (NSE full bhavcopy DELIV_PER; Dhan daily futures candles). Unknown stays None with a stated reason;
nothing is estimated or carried forward as if current. Decision support, not investment advice."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.delivery import DeliveryPercentage
from app.models.derivatives import DerivativeContract, FuturesCandle1d

PRIOR_SESSIONS = 10
MIN_PRIOR = 3
ROLL_JUMP_PCT = 40.0          # a one-day OI move this large on the provider-rolled series is far more likely a contract roll than positioning, so no change is shown


def delivery(db: Session, symbols: list[str], session: date | None) -> dict[str, dict[str, Any]]:
    """Latest stored delivery % per symbol, with the average of the sessions before it. `current` is True only when it is the board session's own figure."""
    if not symbols or session is None:
        return {}
    rows = db.execute(select(DeliveryPercentage.symbol, DeliveryPercentage.session_date, DeliveryPercentage.deliv_per, DeliveryPercentage.series)
                      .where(DeliveryPercentage.symbol.in_([s.upper() for s in symbols]), DeliveryPercentage.session_date <= session)
                      .order_by(DeliveryPercentage.symbol, DeliveryPercentage.session_date.desc())).all()
    by: dict[str, dict[date, Decimal]] = {}
    for sym, day, pct, series in rows:
        d = by.setdefault(sym, {})
        if day not in d or series == "EQ":
            d[day] = pct
    out: dict[str, dict[str, Any]] = {}
    for sym, days in by.items():
        ordered = sorted(days, reverse=True)
        latest = ordered[0]
        prior = [days[x] for x in ordered[1:1 + PRIOR_SESSIONS]]
        avg = (sum(prior, Decimal(0)) / len(prior)).quantize(Decimal("0.1")) if len(prior) >= MIN_PRIOR else None
        out[sym] = {"pct": str(days[latest].quantize(Decimal("0.1"))), "day": latest.isoformat(), "current": latest == session, "prior_avg": str(avg) if avg is not None else None, "prior_n": len(prior)}
    return out


def open_interest(db: Session, symbols: list[str], session: date | None) -> dict[str, dict[str, Any]]:
    """Latest stored daily futures open interest (Dhan provider-rolled near-month series) per F&O stock, and its one-day change. `current` only when the row is the board session's own."""
    if not symbols or session is None:
        return {}
    syms = [s.upper() for s in symbols]
    sec = (select(DerivativeContract.security_id, DerivativeContract.underlying_symbol).where(DerivativeContract.instrument_type == "FUTSTK", DerivativeContract.underlying_symbol.in_(syms))
           .distinct().subquery())
    rows = db.execute(select(sec.c.underlying_symbol, FuturesCandle1d.day, FuturesCandle1d.open_interest)
                      .join(sec, sec.c.security_id == FuturesCandle1d.security_id)
                      .where(FuturesCandle1d.series_kind == "provider_rolled", FuturesCandle1d.expiry_code == 0, FuturesCandle1d.day <= session, FuturesCandle1d.open_interest.is_not(None))
                      .order_by(sec.c.underlying_symbol, FuturesCandle1d.day.desc())).all()
    by: dict[str, list[tuple[date, int]]] = {}
    for sym, day, oi in rows:
        lst = by.setdefault(sym, [])
        if len(lst) < 2 and all(day != d for d, _ in lst):
            lst.append((day, int(oi)))
    out: dict[str, dict[str, Any]] = {}
    for sym, lst in by.items():
        day, oi = lst[0]
        change = None
        note = None
        if len(lst) == 2 and lst[1][1] > 0:
            pct = (oi - lst[1][1]) / lst[1][1] * 100
            if abs(pct) >= ROLL_JUMP_PCT:
                note = "Change hidden: a move this large on the rolled series is probably a contract roll."
            else:
                change = round(pct, 1)
        out[sym] = {"oi": oi, "day": day.isoformat(), "current": day == session, "change_pct": change, "note": note}
    return out


def attach(db: Session, symbols: list[str], session: date | None, fno: set[str]) -> dict[str, dict[str, Any]]:
    """{symbol: {"delivery": ..|None, "oi": ..|None}} for the given symbols; OI only for F&O stocks."""
    d = delivery(db, symbols, session)
    o = open_interest(db, [s for s in symbols if s.upper() in fno], session)
    return {s: {"delivery": d.get(s.upper()), "oi": o.get(s.upper())} for s in symbols}


def newest_oi_day(db: Session) -> date | None:
    return db.scalar(select(func.max(FuturesCandle1d.day)).where(FuturesCandle1d.series_kind == "provider_rolled"))
