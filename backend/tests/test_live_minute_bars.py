"""1-minute candles built from the zone board's live feed. TEST DATA ONLY: hand-made quotes and bars in an in-memory database; nothing here flows into a
runtime path."""
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.orm import Session

from app import zone_feed as zf
from app import zone_live_refresh as zl
from app.services import zone_board as zb
from app.services import zone_chart as zch
from tests.test_zone_board import IST, WED, add_bars, add_instrument, engine, quiet, session_rows, today_candles  # noqa: F401  (fixtures)


def _q(ts, price, day_high, day_low, volume):
    """A feed quote as the hub hands it over: close = last price, high/low = the day's, volume = the day's so far, timestamp = last trade time."""
    return SimpleNamespace(timestamp=ts, close=Decimal(str(price)), open=Decimal("100"), high=Decimal(str(day_high)), low=Decimal(str(day_low)),
                           volume=Decimal(volume) if volume is not None else None)


def _t(minute, second):
    return datetime.combine(WED, time(11, minute, second), IST).astimezone(timezone.utc)


def test_minutes_roll_on_the_trade_time_and_take_volume_from_the_day_total():
    iid = str(uuid4())
    b = zf.MinuteBuilder()
    b.on_tick(iid, _q(_t(0, 5), 100, 101, 99, 1000))        # first quote seen: this minute's open and volume are not known
    b.on_tick(iid, _q(_t(0, 40), 101, 101.5, 99, 1200))     # a new day high inside the minute raises its high
    b.on_tick(iid, _q(_t(1, 2), 100.5, 101.5, 99, 1300))
    b.on_tick(iid, _q(_t(1, 30), 99, 101.5, 98.5, 1500))     # a new day low inside the minute lowers its low, even between quotes
    b.on_tick(iid, _q(_t(2, 1), 100, 101.5, 98.5, 1600))
    b.on_tick(iid, _q(_t(2, 3), 0, 101.5, 98.5, 1700))       # a zero price is "not traded": ignored
    rows = {r["minute"]: r for r in b.take(_t(2, 4))}
    first, second, third = rows[_t(0, 0)], rows[_t(1, 0)], rows[_t(2, 0)]
    assert first["high"] == Decimal("101.5") and first["complete"] is False
    assert (second["open"], second["high"], second["low"], second["close"]) == (Decimal("100.5"), Decimal("100.5"), Decimal("98.5"), Decimal("99"))
    assert second["volume"] == 300 and second["complete"] is True          # 1500 at its last quote less 1200 before it began
    assert third["complete"] is False and third["volume"] == 100            # still forming
    b.end_due(_t(3, 2))
    assert b.take(_t(3, 2)) == []                                          # not yet: the grace after the minute's end has not passed
    b.end_due(_t(3, 4))
    ended = b.take(_t(3, 4))
    assert len(ended) == 1 and ended[0]["minute"] == _t(2, 0) and ended[0]["complete"] is True


def test_a_minute_with_a_falling_day_volume_stays_incomplete():
    iid = str(uuid4())
    b = zf.MinuteBuilder()
    b.on_tick(iid, _q(_t(0, 5), 100, 101, 99, 1000))
    b.on_tick(iid, _q(_t(1, 5), 100, 101, 99, 900))
    b.on_tick(iid, _q(_t(2, 5), 100, 101, 99, 950))
    rows = {r["minute"]: r for r in b.take(_t(2, 6))}
    assert rows[_t(1, 0)]["volume"] is None and rows[_t(1, 0)]["complete"] is False


def test_the_board_uses_feed_minutes_only_where_dhan_has_not_stored_its_own(engine):
    with Session(engine) as db:
        inst = add_instrument(db, "FEEDCO")
        official = session_rows(WED, today_candles()[:21])                    # Dhan's candles 09:15 to 10:59
        add_bars(db, inst, official)
        mk = lambda m, c: {"instrument_id": inst.id, "minute": _t(m, 0), "open": Decimal("103.5"), "high": Decimal("104"), "low": Decimal("103"),
                           "close": Decimal(c), "volume": 500, "complete": True, "updated_at": _t(m, 30)}
        dup = {**mk(0, "103.6"), "minute": official[-1][0]}                  # the same minute as Dhan's last candle
        zf.store_minutes(db, [mk(0, "103.6"), mk(1, "103.7"), {**mk(2, "103.8"), "complete": False}, dup])
        zf.store_minutes(db, [mk(1, "103.9")])                                # a later write of the same minute replaces it
        frame = zb._load(db, zb._window_start(_t(2, 30)))
        iid = inst.id
    mine = frame[frame["instrument_id"] == iid].sort_values("time")
    assert len(mine) == len(official) + 2                                    # the two finished feed minutes; the forming one and the duplicate are left out
    assert mine["close"].iloc[-1] == 103.9 and mine["close"].iloc[-3] == float(official[-1][4])


def test_the_chart_adds_feed_minutes_and_returns_the_forming_candle_apart(engine):
    with Session(engine) as db:
        inst = add_instrument(db, "FEEDCO")
        add_bars(db, inst, session_rows(WED, today_candles()[:21]))          # 09:15 to 10:59
        row = lambda m, o, h, l, c, done: {"instrument_id": inst.id, "minute": _t(m, 0), "open": Decimal(o), "high": Decimal(h), "low": Decimal(l),
                                           "close": Decimal(c), "volume": 400, "complete": done, "updated_at": _t(m, 30)}
        zf.store_minutes(db, [row(0, "103", "104", "102.5", "103.5", True), row(1, "103.5", "105", "103", "104.5", True), row(2, "104.5", "104.8", "104", "104.2", False)])
        five = zch.chart(db, "FEEDCO", "5m", "bullish", None, _t(2, 30))
    assert five["candles"][-1]["t"] == datetime.combine(WED, time(10, 55), IST).astimezone(timezone.utc).isoformat()
    f = five["forming"]
    assert f["t"] == _t(0, 0).isoformat() and (f["o"], f["h"], f["l"], f["c"]) == ("103.00", "105.00", "102.50", "104.20")
    assert len(five["vwap"]) == len(five["candles"])                         # the forming candle is never in the overlays


def test_the_minute_rebuild_waits_six_seconds_past_each_minute():
    at = lambda s: datetime(2026, 11, 18, 5, 30, s, tzinfo=timezone.utc)
    assert zl.seconds_to_next_minute_build(at(0)) == 6 and zl.seconds_to_next_minute_build(at(6)) == 60
    assert zl.seconds_to_next_minute_build(at(30)) == 36
