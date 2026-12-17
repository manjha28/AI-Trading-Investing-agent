"""Zone board live feed: during the NSE session the zone board joins Market watch's shared Dhan live feed socket (DhanLiveFeedHub, "ticker") as a background
group. Its stocks are subscribed in Full mode on that one socket, so every trade and book change brings the last price, the day's open/high/low and volume,
the total pending buy and sell quantity and the five best bid and ask levels. The newest of each is written every second to ``live_quote_latest`` and
``quote_depth_latest``.

No second connection is opened: Market watch and the zone board share one socket (Dhan allows 5000 instruments on it), so neither can push the other off. The
socket spends none of Dhan's Data API request allowance, so the 1-minute candles, option chains and OI keep their whole share; while the feed is current the
2-minute bid/ask request in zone_live_refresh is skipped. If a browser joins the shared socket with another Dhan login, the zone board gives way and retries a
minute later.

Read-only market data; no order endpoint is touched. The zones are still built from Dhan's 1-minute candle API. A price of exactly zero is Dhan's "not traded
yet" and is never stored; an empty book side stays NULL."""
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
FLUSH_SECONDS = 1                 # how often the newest quotes and books are written
RESUBSCRIBE_SECONDS = 600         # the board's stock list is read again this often (new zones, newly shown stocks)
END_CHECK_SECONDS = 30            # how often the session end is checked
MAX_STOCKS = 1000
GROUP_ID = "zone-board-feed"
QUEUE_SIZE = 20_000               # a burst of ticks for ~1000 stocks fits; only the newest per stock is kept anyway


class FeedStopped(Exception):
    """The shared socket stopped or moved to another Dhan login; retried a minute later."""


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


def _upsert(db: Session, model: Any, rows: list[dict[str, Any]]) -> None:
    """One bulk insert-or-update by primary key (instrument_id) for PostgreSQL or SQLite."""
    if not rows:
        return
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(model).values(rows)
    stmt = stmt.on_conflict_do_update(index_elements=["instrument_id"], set_={k: stmt.excluded[k] for k in rows[0] if k != "instrument_id"})
    db.execute(stmt)


def store(db: Session, live: dict[str, Any], books: dict[str, dict[str, Any]], received_at: datetime) -> int:
    """Writes the newest quote (a HistoricalBar: close = last price, open/high/low = the day's, volume = the day's, timestamp = last trade) and the newest book
    (total buy/sell quantity and five levels, best first) per instrument, in one transaction. Returns instruments written."""
    from app.models.live_quote import LiveQuote
    from app.models.quote_depth import QuoteDepth
    live_rows, book_rows = [], []
    for iid, bar in live.items():
        live_rows.append({"instrument_id": UUID(str(iid)), "last_price": Decimal(bar.close), "last_trade_at": bar.timestamp, "day_open": Decimal(bar.open),
                          "day_high": Decimal(bar.high), "day_low": Decimal(bar.low), "day_volume": int(bar.volume) if bar.volume is not None else None,
                          "received_at": received_at})
    for iid, d in books.items():
        best = (d.get("levels") or [{}])[0]
        book_rows.append({"instrument_id": UUID(str(iid)), "captured_at": received_at, "last_trade_at": d.get("last_trade_at"),
                          "bid": Decimal(best["bid"]) if best.get("bid") else None, "bid_qty": best.get("bid_qty"),
                          "ask": Decimal(best["ask"]) if best.get("ask") else None, "ask_qty": best.get("ask_qty"),
                          "total_buy_qty": d.get("total_buy_qty"), "total_sell_qty": d.get("total_sell_qty"), "levels": d.get("levels")})
    _upsert(db, LiveQuote, live_rows)
    _upsert(db, QuoteDepth, book_rows)
    db.commit()
    return len(set(live) | set(books))


def feed_current(db: Session, now: datetime, within_seconds: int = 60) -> bool:
    """True when the feed wrote a book within the last ``within_seconds`` (so the REST bid/ask request can be skipped)."""
    from sqlalchemy import func

    from app.models.quote_depth import QuoteDepth
    newest = db.scalar(select(func.max(QuoteDepth.captured_at)).where(QuoteDepth.levels.is_not(None)))
    if newest is None:
        return False
    if newest.tzinfo is None:
        newest = newest.replace(tzinfo=timezone.utc)
    return (now - newest).total_seconds() <= within_seconds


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


def _hub() -> Any:
    from app.api.market_data import dhan_live_feed_hub
    return dhan_live_feed_hub


async def run_session() -> dict[str, Any]:
    """Joins the shared socket until the session ends. Returns counts for the log."""
    from app.db import engine
    from app.zone_live_refresh import in_session
    def _inputs() -> tuple[Any, dict]:
        with Session(engine) as db:
            got_ = _dhan(db)
            return got_, (subscriptions(db) if got_ else {})

    got, subs = await asyncio.to_thread(_inputs)       # database work off the event loop: a slow pool would otherwise freeze every live feed
    if got is None or not subs:
        return {"stocks": len(subs), "stored": 0, "reason": "no Dhan data user" if got is None else "no board stocks with a Dhan mapping"}
    _adapter, token, tokens = got
    hub = _hub()
    queue = await hub.join("ticker", GROUP_ID, subs, token, tokens, full=True, yielding=True, queue_size=QUEUE_SIZE)
    logger.warning("zone_feed_status state=joined_shared_socket mode=full stocks=%d", len(subs))
    state: dict[str, Any] = {"subs": subs}
    live: dict[str, Any] = {}
    books: dict[str, dict[str, Any]] = {}
    stats: dict[str, Any] = {"stocks": len(subs), "stored": 0, "ticks": 0, "books": 0, "crossed_books": 0}

    async def flush() -> None:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            if live or books:
                a, b = dict(live), dict(books)
                live.clear()
                books.clear()
                try:
                    stats["stored"] += await asyncio.to_thread(_store_fresh, a, b)
                except Exception as error:  # noqa: BLE001 - one failed write skips one second; an unguarded error ended the flush task for the session
                    stats["store_errors"] = stats.get("store_errors", 0) + 1
                    logger.warning("zone_feed_store_failed error_class=%s", type(error).__name__)

    async def resubscribe() -> None:
        while True:
            await asyncio.sleep(RESUBSCRIBE_SECONDS)
            try:
                new = await asyncio.to_thread(_subscriptions_fresh)
            except Exception as error:  # noqa: BLE001 - keep the current list and try again next time
                logger.warning("zone_feed_resubscribe_failed error_class=%s", type(error).__name__)
                continue
            if new and new != state["subs"]:
                state["subs"] = new
                stats["stocks"] = len(new)
                await hub.update("ticker", GROUP_ID, new)

    async def consume() -> None:
        while True:
            msg = await queue.get()
            kind = msg.get("type")
            if kind == "tick":
                live[str(msg["instrument_id"])] = msg["bar"]
                stats["ticks"] += 1
            elif kind == "depth":
                d = msg["depth"]
                best = (d.get("levels") or [{}])[0]
                if best.get("bid") and best.get("ask") and Decimal(best["bid"]) > Decimal(best["ask"]):
                    stats["crossed_books"] += 1      # should stay near zero outside the auctions; a large count means the packet layout is misread
                books[str(msg["instrument_id"])] = d
                stats["books"] += 1
            elif kind == "error":
                raise FeedStopped(str(msg.get("message") or "shared feed stopped")[:160])

    async def session_end() -> None:
        while in_session(datetime.now(timezone.utc)):
            await asyncio.sleep(END_CHECK_SECONDS)

    helpers = [asyncio.create_task(flush()), asyncio.create_task(resubscribe())]
    main = asyncio.create_task(consume())
    end = asyncio.create_task(session_end())
    try:
        done, _ = await asyncio.wait({main, end}, return_when=asyncio.FIRST_COMPLETED)
        if main in done:
            main.result()               # the shared socket stopped or moved to another login: logged by the loop, retried a minute later
    finally:
        for t in (*helpers, main, end):
            t.cancel()
        await asyncio.gather(*helpers, main, end, return_exceptions=True)
        await hub.leave("ticker", GROUP_ID, "zone board session ended")
        if live or books:
            stats["stored"] += await asyncio.to_thread(_store_fresh, dict(live), dict(books))
    return stats


def _store_fresh(live: dict, books: dict) -> int:
    from app.db import engine
    with Session(engine) as db:
        return store(db, live, books, datetime.now(timezone.utc))


def _subscriptions_fresh() -> dict:
    from app.db import engine
    with Session(engine) as db:
        return subscriptions(db)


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
