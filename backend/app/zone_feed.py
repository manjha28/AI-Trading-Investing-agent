"""Zone board live feed: during the NSE session, one Dhan live market feed socket (Quote mode) streams the last traded price, the day's open, high and low and the
day's cumulative volume for every stock the board shows (up to 1000, well under Dhan's 5000 a socket). It writes the latest of each to ``live_quote_latest`` every
few seconds, so the board's price and volume are seconds old without spending any of Dhan's Data API request allowance (the socket has its own limits: five sockets
per account, 5000 instruments each, subscriptions sent 100 at a time, which the adapter already handles).

Read-only market data; no order endpoint is touched. The 1-minute candles the zones are built from still come from Dhan's candle API (zone_live_refresh), because
candles built from feed snapshots could differ from the exchange's own. A stock that has not traded yet sends no quote, and nothing is stored for it (never zero)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger("zone_feed")
FLUSH_SECONDS = 5                 # how often the newest quotes are written
RESUBSCRIBE_SECONDS = 600         # the board's stock list is read again this often (new zones, newly shown stocks)
MAX_STOCKS = 1000


def subscriptions(db: Session) -> dict[str, tuple[str, str]]:
    """{instrument_id: (segment, security_id)} for the board's shown stocks first, then hidden ones, one row per stock, NSE/BSE equity only, at most MAX_STOCKS."""
    from app.models import InstrumentProviderIdentifier
    from app.services import zone_board as zb
    from app.zone_live_refresh import _ids
    b = zb.get_board(db)
    shown = sorted(b["stocks"])
    hidden = sorted({h["symbol"] for h in b["hidden"]} - set(shown))
    ids = _ids(db, shown + hidden, b)[:MAX_STOCKS]
    if not ids:
        return {}
    mapped = {iid: pid for iid, pid in db.execute(select(InstrumentProviderIdentifier.instrument_id, InstrumentProviderIdentifier.provider_instrument_id)
                                                   .where(InstrumentProviderIdentifier.provider == "dhan", InstrumentProviderIdentifier.instrument_id.in_(ids)))}
    out: dict[str, tuple[str, str]] = {}
    for iid in ids:
        sid, _, seg = (mapped.get(iid) or "").partition("|")
        if sid.isdigit() and seg in {"NSE_EQ", "BSE_EQ"}:
            out[str(iid)] = (seg, sid)
    return out


def store(db: Session, latest: dict[str, Any], received_at: datetime) -> int:
    """Upserts the newest quote per instrument. ``latest`` maps instrument_id to a HistoricalBar from the feed (close = last price, open/high/low = the day's,
    volume = the day's cumulative volume, timestamp = last trade time)."""
    from app.models.live_quote import LiveQuote
    n = 0
    for iid, bar in latest.items():
        db.merge(LiveQuote(instrument_id=UUID(str(iid)), last_price=Decimal(bar.close), last_trade_at=bar.timestamp, day_open=Decimal(bar.open), day_high=Decimal(bar.high),
                           day_low=Decimal(bar.low), day_volume=int(bar.volume) if bar.volume is not None else None, received_at=received_at))
        n += 1
    db.commit()
    return n


def _dhan(db: Session) -> tuple[Any, str, dict[str, str]] | None:
    """(Dhan adapter, access token, tokens) of the market-data user, or None."""
    from app.api import market_data as md
    from app.zone_live_refresh import _dhan_user
    user = _dhan_user(db)
    if user is None:
        return None
    chain = md.market_data_provider_for_user(db, user.id)
    dhan = next((p for p in getattr(chain, "providers", [chain]) if p.name == "dhan" and hasattr(p, "adapter")), None)
    if dhan is None:
        return None
    return dhan.adapter, dhan.tokens["access_token"], dict(dhan.tokens)


async def run_session() -> dict[str, Any]:
    """Streams until the session ends. Returns counts for the log."""
    from app.db import engine
    from app.zone_live_refresh import in_session
    with Session(engine) as db:
        got = _dhan(db)
        subs = subscriptions(db) if got else {}
    if got is None or not subs:
        return {"stocks": len(subs), "stored": 0, "reason": "no Dhan data user" if got is None else "no board stocks with a Dhan mapping"}
    adapter, token, tokens = got
    updates: asyncio.Queue[dict[str, tuple[str, str]]] = asyncio.Queue()
    latest: dict[str, Any] = {}
    stats = {"stocks": len(subs), "stored": 0, "quotes": 0, "status": None}

    async def status(state: str, reason: str | None = None, *_: Any) -> None:
        if state in {"packet_received", "market_status_received", "unknown_response"}:
            return
        if state != stats["status"]:
            stats["status"] = state
            logger.warning("zone_feed_status state=%s reason=%s", state, (reason or "")[:120])

    async def flush() -> None:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            if latest:
                batch = dict(latest)
                latest.clear()
                with Session(engine) as db:
                    stats["stored"] += await asyncio.to_thread(store, db, batch, datetime.now(timezone.utc))

    async def resubscribe() -> None:
        while True:
            await asyncio.sleep(RESUBSCRIBE_SECONDS)
            with Session(engine) as db:
                new = await asyncio.to_thread(subscriptions, db)
            if new:
                stats["stocks"] = len(new)
                await updates.put(new)

    async def consume() -> None:
        async for item in adapter.stream_watchlist_market_quotes(token, tokens, subs, updates, status):
            if len(item) == 2:
                iid, bar = item
                latest[str(iid)] = bar
                stats["quotes"] += 1

    async def session_end() -> None:
        while in_session(datetime.now(timezone.utc)):
            await asyncio.sleep(30)

    helpers = [asyncio.create_task(flush()), asyncio.create_task(resubscribe())]
    main = asyncio.create_task(consume())
    end = asyncio.create_task(session_end())
    try:
        done, _ = await asyncio.wait({main, end}, return_when=asyncio.FIRST_COMPLETED)
        if main in done:
            main.result()               # an auth or handshake failure surfaces here and is logged by the loop
    finally:
        for t in (*helpers, main, end):
            t.cancel()
        await asyncio.gather(*helpers, main, end, return_exceptions=True)
        if latest:
            with Session(engine) as db:
                stats["stored"] += store(db, dict(latest), datetime.now(timezone.utc))
    return stats


async def zone_feed_loop() -> None:
    from app.zone_live_refresh import in_session
    while True:
        wait = 30.0
        try:
            if in_session(datetime.now(timezone.utc)):
                logger.warning("zone_feed_session %s", await run_session())
                wait = 60.0                 # a feed that ended early (auth, no stocks) is retried a minute later, not in a tight loop
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - retried a minute later; the board falls back to the candle prices meanwhile
            logger.warning("zone_feed_error error_class=%s error=%s", type(error).__name__, str(error)[:160])
            wait = 60.0
        await asyncio.sleep(wait)
