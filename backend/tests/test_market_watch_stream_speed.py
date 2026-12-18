"""Market watch speed: every stock's newest price reaches the page each second, together, and nothing in the
shared Dhan feed (gap bookkeeping, tick storage) holds the socket read loop back. TEST DATA only: hand-made bars."""
import asyncio
import json
import threading
from datetime import datetime, timezone
from decimal import Decimal

from app.api import market_data as md
from app.broker_adapters import HistoricalBar

NOW = datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc)


def _bar(close: str) -> HistoricalBar:
    value = Decimal(close)
    return HistoricalBar(timestamp=NOW, open=value, high=value, low=value, close=value, volume=Decimal("10"))


def _drain(queue: asyncio.Queue) -> list[dict]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


def test_universe_batch_sends_every_ticked_stock_in_one_message(monkeypatch):
    class Quote:
        def __init__(self, close):
            self.close = close

        def model_dump(self, mode):
            assert mode == "json"
            return {"bar": {"close": self.close}}

    monkeypatch.setattr(
        md, "_fast_universe_quote",
        lambda entry, bar, _prev: None if entry == "closed" else Quote(str(bar.close)),
    )
    text, sent, closed = md._universe_batch_json(
        {"a": _bar("10.5"), "b": _bar("20"), "unknown": _bar("1"), "z": _bar("2")},
        {"a": "entry", "b": "entry", "z": "closed"},
        {},
        {"a": "11", "b": "22"},
        {"is_live": True},
    )
    payload = json.loads(text)
    assert payload["type"] == "ticks" and payload["feed_health"] == {"is_live": True}
    assert [(i["instrument_id"], i["security_id"], i["quote"]["bar"]["close"]) for i in payload["items"]] == [
        ("a", "11", "10.5"), ("b", "22", "20"),
    ]
    assert sent == 2 and closed is True
    assert md._universe_batch_json({}, {}, {}, {}, None) == ("", 0, False)


def test_repeated_packets_close_gaps_and_announce_active_once_per_connection(monkeypatch):
    hub = md.DhanLiveFeedHub()
    closes: list[str] = []
    monkeypatch.setattr(hub, "_close_feed_gaps", lambda feed: closes.append(feed))
    monkeypatch.setattr(hub, "_open_feed_gaps", lambda *_a: None)
    queue: asyncio.Queue = asyncio.Queue()
    hub._groups["ticker"]["g"] = ({}, queue)

    async def fake_stream(_token, _tokens, _initial, _updates, status_callback, **_kwargs):
        for _ in range(50):
            await status_callback("packet_received")
        await status_callback("connection_failure", "closed")
        await status_callback("reconnecting", "closed", 1.0, None)
        for _ in range(50):
            await status_callback("packet_received")
        if False:
            yield "instrument", None

    monkeypatch.setattr(hub._adapter, "stream_watchlist_market_quotes", fake_stream)
    asyncio.run(hub._run_feed("ticker", "", {}, {}, asyncio.Queue()))
    assert closes == ["ticker", "ticker"]  # once per connection, not once per packet
    actives = [m for m in _drain(queue) if m.get("type") == "status" and m.get("status") == "active"]
    assert len(actives) == 2
    assert hub.health("ticker")["last_successful_packet_at"] is not None


def test_a_slow_tick_write_never_delays_prices_to_clients(monkeypatch):
    started, release = threading.Event(), threading.Event()
    writes: list[int] = []

    def slow_write(batch):
        writes.append(len(batch))
        started.set()
        release.wait(5)

    monkeypatch.setattr(md, "_persist_dhan_packets", slow_write)
    hub = md.DhanLiveFeedHub()
    monkeypatch.setattr(hub, "_close_feed_gaps", lambda *_a: None)
    monkeypatch.setattr(hub, "_open_feed_gaps", lambda *_a: None)
    queue: asyncio.Queue = asyncio.Queue()
    hub._groups["ticker"]["g"] = ({"i1": ("NSE_EQ", "1")}, queue)
    published_while_writing: list[int] = []

    async def fake_stream(_token, _tokens, _initial, _updates, _status_callback, **_kwargs):
        for n in range(450):
            yield "i1", _bar(str(100 + n))
        await asyncio.sleep(0.05)
        published_while_writing.append(sum(1 for m in list(queue._queue) if m.get("type") == "tick"))
        assert started.is_set()
        release.set()

    monkeypatch.setattr(hub._adapter, "stream_watchlist_market_quotes", fake_stream)
    asyncio.run(hub._run_feed("ticker", "", {}, {}, asyncio.Queue()))
    assert published_while_writing == [450]  # every tick reached the client while the first write was still held
    assert writes[0] == 200
