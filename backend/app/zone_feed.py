"""Zone board live feed: during the NSE session the zone board joins Market watch's shared Dhan live feed socket (DhanLiveFeedHub, "ticker") as a background
group. Its stocks are subscribed in Full mode on that one socket, so every trade and book change brings the last price, the day's open/high/low and volume,
the total pending buy and sell quantity and the five best bid and ask levels. The newest of each is written every second to ``live_quote_latest`` and
``quote_depth_latest``.

No second connection is opened: Market watch and the zone board share one socket (Dhan allows 5000 instruments on it), so neither can push the other off. The
socket spends none of Dhan's Data API request allowance, so the 1-minute candles, option chains and OI keep their whole share; while the feed is current the
2-minute bid/ask request in zone_live_refresh is skipped. If a browser joins the shared socket with another Dhan login, the zone board gives way and retries a
minute later.

Every trade also feeds a 1-minute candle per stock (MinuteBuilder), written to ``live_minute_bars`` every second, so the board and its chart can use a minute
as soon as it ends instead of waiting for Dhan's 1-minute candle API; Dhan's own candle replaces the feed one as soon as it is stored.

Read-only market data; no order endpoint is touched. A price of exactly zero is Dhan's "not traded
yet" and is never stored; an empty book side stays NULL."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
MINUTE_GRACE_SECONDS = 3          # a minute with no later trade is treated as ended this long after it ends (feed delay)
KEEP_MINUTES_DAYS = 4             # feed-built minutes older than this are deleted at the start of each session (Dhan's own candles are kept for good)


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


@dataclass
class _Minute:
    minute: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    vol_start: int | None          # the day's volume before this minute's first trade (None: not seen, so the minute's volume is unknown)
    vol_last: int | None
    known_start: bool              # the stock was already seen trading before this minute began, so its open and volume are this minute's own
    ended: bool = False


@dataclass
class _Stock:
    cur: _Minute
    last_volume: int | None
    day_high: Decimal | None
    day_low: Decimal | None


def _floor_minute(t: datetime) -> datetime:
    t = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc).replace(second=0, microsecond=0)


class MinuteBuilder:
    """Builds 1-minute candles from the feed's quotes (last price and time, the day's high/low and cumulative volume). A minute is bucketed by the last
    trade time. Its volume is the day's volume at its last quote less the day's volume before it began. It counts as complete once it has ended (a later
    trade arrived, or the clock passed its end plus a short grace) and the stock was seen trading before it began, so its open and volume are known. The
    first minute seen for a stock (at the open, or after a restart) stays incomplete, and Dhan's own candle fills it."""

    def __init__(self) -> None:
        self.stocks: dict[str, _Stock] = {}
        self.dirty: dict[tuple[str, datetime], _Minute] = {}
        self.taken: dict[tuple[str, datetime], _Minute] = {}

    def on_tick(self, iid: str, bar: Any) -> None:
        price = Decimal(bar.close) if bar.close is not None else None
        if price is None or price <= 0 or bar.timestamp is None:
            return
        minute = _floor_minute(bar.timestamp)
        volume = int(bar.volume) if bar.volume is not None else None
        day_high = Decimal(bar.high) if bar.high else None
        day_low = Decimal(bar.low) if bar.low else None
        st = self.stocks.get(iid)
        if st is None:
            st = _Stock(_Minute(minute, price, price, price, price, None, volume, False), volume, day_high, day_low)
            self.stocks[iid] = st
            self.dirty[(iid, minute)] = st.cur
            return
        cur = st.cur
        if minute < cur.minute:                          # an out-of-order quote for a minute already passed: only the running volume moves on
            known = [v for v in (st.last_volume, volume) if v is not None]
            st.last_volume = max(known) if known else None
            return
        if minute > cur.minute:
            cur.ended = True
            self.dirty[(iid, cur.minute)] = cur
            cur = _Minute(minute, price, price, price, price, st.last_volume, volume, True)
            st.cur = cur
        else:
            cur.high, cur.low, cur.close, cur.vol_last = max(cur.high, price), min(cur.low, price), price, volume
            # a new day high or low since the previous quote in this same minute was traded in this minute, even if the quotes never showed that price
            if day_high is not None and st.day_high is not None and day_high > st.day_high:
                cur.high = max(cur.high, day_high)
            if day_low is not None and st.day_low is not None and day_low < st.day_low:
                cur.low = min(cur.low, day_low)
        st.last_volume, st.day_high, st.day_low = volume, day_high, day_low
        self.dirty[(iid, minute)] = cur

    def end_due(self, now: datetime) -> None:
        """Marks minutes ended by the clock (no later trade yet), so a quiet stock's last minute is used without waiting for its next trade."""
        cutoff = now - timedelta(seconds=60 + MINUTE_GRACE_SECONDS)
        for iid, st in self.stocks.items():
            if not st.cur.ended and st.cur.minute <= cutoff:
                st.cur.ended = True
                self.dirty[(iid, st.cur.minute)] = st.cur

    def take(self, now: datetime) -> list[dict[str, Any]]:
        """The changed minutes as rows for live_minute_bars, and clears the change list."""
        rows = []
        self.taken = dict(self.dirty)
        for (iid, minute), m in self.dirty.items():
            vol = m.vol_last - m.vol_start if m.vol_last is not None and m.vol_start is not None and m.vol_last >= m.vol_start else None
            rows.append({"instrument_id": UUID(str(iid)), "minute": minute, "open": m.open, "high": m.high, "low": m.low, "close": m.close, "volume": vol,
                         "complete": bool(m.ended and m.known_start and vol is not None), "updated_at": now})
        self.dirty.clear()
        return rows

    def restore(self) -> None:
        """After a failed write: the minutes last taken are marked changed again."""
        for k, m in self.taken.items():
            self.dirty.setdefault(k, m)


def _upsert(db: Session, model: Any, rows: list[dict[str, Any]], keys: tuple[str, ...] = ("instrument_id",)) -> None:
    """One bulk insert-or-update by primary key for PostgreSQL or SQLite."""
    if not rows:
        return
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(model).values(rows)
    stmt = stmt.on_conflict_do_update(index_elements=list(keys), set_={k: stmt.excluded[k] for k in rows[0] if k not in keys})
    db.execute(stmt)


def store_minutes(db: Session, rows: list[dict[str, Any]]) -> int:
    """Writes feed-built 1-minute candles (insert or update by stock and minute)."""
    from app.models.live_minute_bar import LiveMinuteBar
    for i in range(0, len(rows), 500):
        _upsert(db, LiveMinuteBar, rows[i:i + 500], ("instrument_id", "minute"))
    db.commit()
    return len(rows)


def prune_minutes(db: Session, now: datetime) -> int:
    """Deletes feed-built minutes older than KEEP_MINUTES_DAYS."""
    from sqlalchemy import delete

    from app.models.live_minute_bar import LiveMinuteBar
    n = db.execute(delete(LiveMinuteBar).where(LiveMinuteBar.minute < now - timedelta(days=KEEP_MINUTES_DAYS))).rowcount or 0
    db.commit()
    return n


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
            try:
                prune_minutes(db, datetime.now(timezone.utc))
            except Exception as error:  # noqa: BLE001 - old feed minutes are only clutter; the feed still starts
                db.rollback()
                logger.warning("zone_feed_prune_failed error_class=%s", type(error).__name__)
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
    minutes = MinuteBuilder()
    stats: dict[str, Any] = {"stocks": len(subs), "stored": 0, "ticks": 0, "books": 0, "crossed_books": 0, "minutes": 0}

    async def flush() -> None:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            now = datetime.now(timezone.utc)
            minutes.end_due(now)
            rows = minutes.take(now)
            if live or books or rows:
                a, b = dict(live), dict(books)
                live.clear()
                books.clear()
                try:
                    stats["stored"] += await asyncio.to_thread(_store_fresh, a, b, rows)
                    stats["minutes"] += len(rows)
                except Exception as error:  # noqa: BLE001 - one failed write skips one second; an unguarded error ended the flush task for the session
                    stats["store_errors"] = stats.get("store_errors", 0) + 1
                    minutes.restore()       # the same candles are written again next second (their newest state)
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
                minutes.on_tick(str(msg["instrument_id"]), msg["bar"])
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
        now = datetime.now(timezone.utc)
        minutes.end_due(now)
        rows = minutes.take(now)
        if live or books or rows:
            stats["stored"] += await asyncio.to_thread(_store_fresh, dict(live), dict(books), rows)
            stats["minutes"] += len(rows)
    return stats


def _store_fresh(live: dict, books: dict, rows: list[dict[str, Any]] | None = None) -> int:
    from app.db import engine
    with Session(engine) as db:
        n = store(db, live, books, datetime.now(timezone.utc)) if (live or books) else 0
        if rows:
            store_minutes(db, rows)
        return n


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
