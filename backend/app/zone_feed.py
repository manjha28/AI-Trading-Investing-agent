"""Zone board live feed: during the NSE session, one Dhan live market feed socket in Full mode streams, on every trade and book change, the last price, the
day's open/high/low and cumulative volume, the total pending buy and sell quantity, and the five best bid and ask levels for every stock the board shows (up to
1000, well under Dhan's 5000 a socket). The newest of each is written every second to ``live_quote_latest`` and ``quote_depth_latest``, so the board's price,
volume and bid/ask are about a second old.

The socket has its own limits (five sockets per account, 5000 instruments each, subscriptions sent 100 at a time) and spends none of Dhan's Data API request
allowance, so the 1-minute candles, option chains and OI keep their whole share. While the feed is current the 2-minute bid/ask request in zone_live_refresh is
skipped, which also frees Dhan's 1-a-second quote allowance for the derivatives jobs.

Read-only market data; no order endpoint is touched. The 1-minute candles the zones are built from still come from Dhan's candle API, because candles built from
feed snapshots could differ from the exchange's own. A price of exactly zero is Dhan's "not traded yet" and is never stored; an empty book side stays NULL."""
from __future__ import annotations

import asyncio
import json
import logging
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger("zone_feed")
FLUSH_SECONDS = 1                 # how often the newest quotes and books are written
RESUBSCRIBE_SECONDS = 600         # the board's stock list is read again this often (new zones, newly shown stocks)
MAX_STOCKS = 1000
END_CHECK_SECONDS = 30            # how often the session end is checked
FULL_SUBSCRIBE = 21               # Dhan v2 feed request code: subscribe in Full mode (quote + 5-level depth)
FULL_PACKET = 8                   # response code of a Full packet
FULL_LENGTH = 162
SEGMENTS = {1: "NSE_EQ", 4: "BSE_EQ"}
FALLBACK_TICK = Decimal("0.01")   # used only when the scrip master gives no tick; feed prices are already on the exchange's tick, so 0.01 keeps every paisa


@dataclass
class FullQuote:
    last_price: Decimal
    last_trade_at: datetime
    day_volume: int
    day_open: Decimal | None
    day_high: Decimal | None
    day_low: Decimal | None
    total_buy_qty: int | None
    total_sell_qty: int | None
    levels: list[dict[str, Any]]          # best first: {"bid", "bid_qty", "bid_orders", "ask", "ask_qty", "ask_orders"}; a side with no order is None


class FeedReconnect(Exception):
    """Dhan asked the client to reconnect (response code 50); the message carries Dhan's disconnect code."""


def decode_full(packet: bytes, tick: Decimal) -> FullQuote | None:
    """One Full packet (162 bytes, little-endian; Dhan v2 layout): LTP f32@8, LTQ i16@12, LTT i32@14, ATP f32@18, volume i32@22, total sell qty i32@26,
    total buy qty i32@30, OI i32@34..42, open f32@46, close f32@50, high f32@54, low f32@58, then five 20-byte depth levels from @62 (bid qty i32, ask qty i32,
    bid orders i16, ask orders i16, bid price f32, ask price f32). None when the stock has not traded yet (last price zero)."""
    from app.broker_adapters import _dhan_ist_epoch_to_utc, _float32_wire_to_price
    if len(packet) != FULL_LENGTH:
        raise ValueError("full packet has an unexpected length")
    ltp, = struct.unpack_from("<f", packet, 8)
    if ltp <= 0:
        return None
    ltt, = struct.unpack_from("<i", packet, 14)
    vol, sell, buy = struct.unpack_from("<iii", packet, 22)
    o, _c, h, lo = struct.unpack_from("<ffff", packet, 46)

    def px(x: float) -> Decimal | None:
        return _float32_wire_to_price(x, tick) if x > 0 else None

    levels = []
    for i in range(5):
        bq, aq, bo, ao, bp, ap = struct.unpack_from("<iihhff", packet, 62 + 20 * i)
        bid_ok, ask_ok = bp > 0 and bq > 0, ap > 0 and aq > 0
        levels.append({"bid": str(px(bp)) if bid_ok else None, "bid_qty": bq if bid_ok else None, "bid_orders": bo if bid_ok else None,
                       "ask": str(px(ap)) if ask_ok else None, "ask_qty": aq if ask_ok else None, "ask_orders": ao if ask_ok else None})
    return FullQuote(last_price=_float32_wire_to_price(ltp, tick), last_trade_at=_dhan_ist_epoch_to_utc(ltt), day_volume=max(vol, 0),
                     day_open=px(o), day_high=px(h), day_low=px(lo), total_buy_qty=buy if buy >= 0 else None, total_sell_qty=sell if sell >= 0 else None,
                     levels=levels)


def decode_frame(frame: bytes, owners: dict[tuple[str, str], str], ticks: dict[tuple[str, str], Decimal]) -> tuple[list[tuple[str, FullQuote]], int]:
    """Splits a binary frame into packets. Returns (decoded Full quotes for subscribed stocks, count of packets of other kinds or lengths). Code 50 raises
    FeedReconnect. A malformed header raises ValueError (the socket is reopened)."""
    out: list[tuple[str, FullQuote]] = []
    other = 0
    offset = 0
    while offset < len(frame):
        if len(frame) - offset < 8:
            raise ValueError("feed packet has an invalid header")
        code = frame[offset]
        length = int.from_bytes(frame[offset + 1:offset + 3], "little")
        if length < 8 or offset + length > len(frame):
            raise ValueError("feed packet has an invalid header")
        packet = frame[offset:offset + length]
        offset += length
        if code == 50:
            from app.broker_adapters import _dhan_disconnect_message
            raise FeedReconnect(_dhan_disconnect_message(packet))
        if code != FULL_PACKET or length != FULL_LENGTH:
            other += 1
            continue
        key = (SEGMENTS.get(packet[3], ""), str(int.from_bytes(packet[4:8], "little", signed=True)))
        iid = owners.get(key)
        if iid is None:
            continue
        q = decode_full(packet, ticks.get(key) or FALLBACK_TICK)
        if q is not None:
            out.append((iid, q))
    return out, other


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


def store(db: Session, latest: dict[str, FullQuote], received_at: datetime) -> int:
    """Writes the newest Full quote per instrument to live_quote_latest and quote_depth_latest in one transaction. Returns stocks written."""
    from app.models.live_quote import LiveQuote
    from app.models.quote_depth import QuoteDepth
    live, books = [], []
    for iid, q in latest.items():
        uid = UUID(str(iid))
        live.append({"instrument_id": uid, "last_price": q.last_price, "last_trade_at": q.last_trade_at, "day_open": q.day_open, "day_high": q.day_high,
                     "day_low": q.day_low, "day_volume": q.day_volume, "received_at": received_at})
        best = q.levels[0] if q.levels else {}
        books.append({"instrument_id": uid, "captured_at": received_at, "last_trade_at": q.last_trade_at,
                      "bid": Decimal(best["bid"]) if best.get("bid") else None, "bid_qty": best.get("bid_qty"),
                      "ask": Decimal(best["ask"]) if best.get("ask") else None, "ask_qty": best.get("ask_qty"),
                      "total_buy_qty": q.total_buy_qty, "total_sell_qty": q.total_sell_qty, "levels": q.levels})
    _upsert(db, LiveQuote, live)
    _upsert(db, QuoteDepth, books)
    db.commit()
    return len(live)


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


def _ticks(subs: dict[str, tuple[str, str]]) -> dict[tuple[str, str], Decimal]:
    from app.broker_adapters import DhanAdapter
    out: dict[tuple[str, str], Decimal] = {}
    for seg, sid in subs.values():
        try:
            t = DhanAdapter.price_tick_for(seg, sid)
        except Exception:  # noqa: BLE001 - scrip master unavailable: the fallback tick keeps the exact wire price
            t = None
        if t is not None:
            out[(seg, sid)] = t
    return out


def _subscribe_messages(subs: dict[str, tuple[str, str]]) -> list[str]:
    items = list(dict.fromkeys(subs.values()))
    return [json.dumps({"RequestCode": FULL_SUBSCRIBE, "InstrumentCount": len(part),
                        "InstrumentList": [{"ExchangeSegment": seg, "SecurityId": sid} for seg, sid in part]})
            for part in (items[i:i + 100] for i in range(0, len(items), 100))]


def _connect(url: str) -> Any:
    from app.broker_adapters import _DHAN_PING_TIMEOUT_SECONDS, _single_dhan_live_connection
    return _single_dhan_live_connection(url, open_timeout=10, ping_interval=10, ping_timeout=_DHAN_PING_TIMEOUT_SECONDS, close_timeout=5)


async def run_session() -> dict[str, Any]:
    """Streams until the session ends, reconnecting on drops (1 s, doubling to 30 s). A rejected token (HTTP 401/403 at the handshake) ends the session; the loop
    retries a minute later. Returns counts for the log."""
    from websockets.exceptions import InvalidStatus

    from app.broker_adapters import _dhan_feed_url
    from app.db import engine
    from app.zone_live_refresh import in_session
    with Session(engine) as db:
        got = _dhan(db)
        subs = subscriptions(db) if got else {}
    if got is None or not subs:
        return {"stocks": len(subs), "stored": 0, "reason": "no Dhan data user" if got is None else "no board stocks with a Dhan mapping"}
    _adapter, token, tokens = got
    url = _dhan_feed_url(token, tokens["client_id"])
    ticks = await asyncio.to_thread(_ticks, subs)
    state: dict[str, Any] = {"subs": subs, "changed": False}
    latest: dict[str, FullQuote] = {}
    stats: dict[str, Any] = {"stocks": len(subs), "ticks_known": len(ticks), "stored": 0, "packets": 0, "other_packets": 0, "crossed_books": 0, "reconnects": 0}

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
            if new and new != state["subs"]:
                ticks.update(await asyncio.to_thread(_ticks, {k: v for k, v in new.items() if k not in state["subs"]}))
                state["subs"], state["changed"] = new, True
                stats["stocks"] = len(new)

    async def stream() -> None:
        delay = 1.0
        while True:
            subs_now = state["subs"]
            owners = {v: k for k, v in subs_now.items()}
            state["changed"] = False
            try:
                async with _connect(url) as ws:
                    for msg in _subscribe_messages(subs_now):
                        await ws.send(msg)
                    logger.warning("zone_feed_status state=subscribed mode=full stocks=%d", len(owners))
                    delay = 1.0
                    while not state["changed"]:
                        try:
                            frame = await asyncio.wait_for(ws.recv(), timeout=5)
                        except asyncio.TimeoutError:
                            continue                     # quiet book; also lets a changed stock list take effect
                        if isinstance(frame, str):
                            continue
                        got_quotes, other = decode_frame(frame, owners, ticks)
                        stats["other_packets"] += other
                        for iid, q in got_quotes:
                            best = q.levels[0]
                            if best["bid"] and best["ask"] and Decimal(best["bid"]) > Decimal(best["ask"]):
                                stats["crossed_books"] += 1      # should stay near zero outside the auctions; a large count means the layout is misread
                            latest[iid] = q
                            stats["packets"] += 1
            except InvalidStatus as error:
                code = getattr(getattr(error, "response", None), "status_code", None)
                if code in (401, 403):
                    raise
                logger.warning("zone_feed_status state=reconnecting reason=handshake_%s", code)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - any drop (code 50, bad frame, network) is retried with backoff
                logger.warning("zone_feed_status state=reconnecting reason=%s %s", type(error).__name__, str(error)[:120])
            if state["changed"]:
                continue                                  # resubscribe at once with the new list
            stats["reconnects"] += 1
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)

    async def session_end() -> None:
        while in_session(datetime.now(timezone.utc)):
            await asyncio.sleep(END_CHECK_SECONDS)

    helpers = [asyncio.create_task(flush()), asyncio.create_task(resubscribe())]
    main = asyncio.create_task(stream())
    end = asyncio.create_task(session_end())
    try:
        done, _ = await asyncio.wait({main, end}, return_when=asyncio.FIRST_COMPLETED)
        if main in done:
            main.result()               # a rejected token surfaces here and is logged by the loop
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
