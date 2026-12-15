"""Today's daily candle built from Dhan's 1-minute candles while Dhan has not published the day's daily candle yet.
All bars below are TEST DATA (fixtures), not market data."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.models import MarketBar
from app.models.daily_bar_from_minutes import DailyBarFromMinutes
from app.services import research_pipeline as rp
from test_latest_candle_recovery import NOW, SESSION, clean_state, db, make_instrument, seed_history, stub_sync, used  # noqa: F401

IST = rp.IST


def minute(day, hh, mm, o, h, l, c, v):  # TEST DATA
    ts = datetime(day.year, day.month, day.day, hh, mm, tzinfo=IST).astimezone(timezone.utc)
    return SimpleNamespace(timestamp=ts, open=Decimal(o), high=Decimal(h), low=Decimal(l), close=Decimal(c), volume=Decimal(v))


TEST_MINUTES = [
    minute(SESSION, 9, 10, "90", "90", "90", "90", "5"),          # pre-open: ignored
    minute(SESSION, 9, 15, "100", "103", "99", "102", "10"),
    minute(SESSION, 12, 0, "102", "108", "101", "107", "20"),
    minute(SESSION, 15, 29, "107", "107", "97", "98", "30"),
    minute(SESSION + timedelta(days=1), 9, 15, "1", "1", "1", "1", "1"),  # another day: ignored
]


class FakeDhan:
    name = "dhan"

    def __init__(self, minutes, daily=None):
        self.minutes, self.daily, self.calls = minutes, daily or [], []

    def get_historical_bars(self, candidate, interval, start, end, limit):
        self.calls.append(interval)
        return list(self.minutes if interval == "1m" else self.daily)


@pytest.fixture
def dhan(monkeypatch):
    holder = {}

    def use(minutes, daily=None):
        holder["p"] = FakeDhan(minutes, daily)
        monkeypatch.setattr(rp, "_dhan_provider_item", lambda *_a: holder["p"])
        monkeypatch.setattr(rp, "_resolve_provider_candidate", lambda *_a: ("cand", None))
        return holder["p"]
    return use


def test_aggregates_only_the_regular_session_of_that_day():
    agg = rp.daily_from_minutes(TEST_MINUTES, SESSION)
    assert (agg["open"], agg["high"], agg["low"], agg["close"], agg["volume"], agg["minute_bars"]) == (
        Decimal("100"), Decimal("108"), Decimal("97"), Decimal("98"), Decimal("60"), 3)
    assert rp.daily_from_minutes(TEST_MINUTES, SESSION - timedelta(days=1)) is None


def test_empty_daily_candle_is_built_from_minutes_and_counts_as_present(db, monkeypatch, dhan):
    inst = make_instrument(db)
    seed_history(db, inst)
    stub_sync(monkeypatch, lambda kw: used())          # Dhan's daily endpoint returns nothing for today
    dhan(TEST_MINUTES)
    result = rp.ensure_latest_daily_candle(db, inst, None, now=NOW)
    assert result["action"] == "built_from_minutes" and result["persisted"] is True and result["reason"] is None
    assert result["from_minutes"]["minute_bars"] == 3
    assert rp.latest_session_candle_state(db, inst, SESSION) == "present"
    row = db.query(MarketBar).filter_by(instrument_id=inst.id, interval="1d", timestamp=datetime(2026, 11, 5, tzinfo=timezone.utc)).one()
    assert (row.close, row.high, row.source, row.is_synthetic) == (Decimal("98"), Decimal("108"), "dhan", False)
    assert db.query(DailyBarFromMinutes).filter_by(instrument_id=inst.id, session_date=SESSION).one().minute_bars == 3


def test_no_minute_candles_either_still_fails_with_the_reason(db, monkeypatch, dhan):
    inst = make_instrument(db)
    seed_history(db, inst)
    stub_sync(monkeypatch, lambda kw: used())
    dhan([])
    result = rp.ensure_latest_daily_candle(db, inst, None, now=NOW)
    assert result["action"] == "failed" and result["persisted"] is False
    assert "1-minute" in result["from_minutes"]["reason"]
    assert db.query(MarketBar).filter_by(instrument_id=inst.id, timestamp=datetime(2026, 11, 5, tzinfo=timezone.utc)).count() == 0


def test_built_candle_is_replaced_by_dhans_own_daily_candle_later(db, monkeypatch, dhan):
    inst = make_instrument(db)
    seed_history(db, inst)
    stub_sync(monkeypatch, lambda kw: used())
    dhan(TEST_MINUTES)
    rp.ensure_latest_daily_candle(db, inst, None, now=NOW)
    official = SimpleNamespace(timestamp=datetime(2026, 11, 4, 18, 30, tzinfo=timezone.utc), open=Decimal("100"), high=Decimal("108"),
                               low=Decimal("97"), close=Decimal("98.40"), volume=Decimal("61"))  # TEST DATA, Dhan epoch = 00:00 IST
    dhan([], daily=[official])
    later = NOW + timedelta(hours=3)
    assert rp.replace_minute_built_candles(db, inst, None, later) == 1
    row = db.query(MarketBar).filter_by(instrument_id=inst.id, interval="1d", timestamp=datetime(2026, 11, 5, tzinfo=timezone.utc)).one()
    assert row.close == Decimal("98.40")
    assert db.query(DailyBarFromMinutes).count() == 0


def test_marker_is_dropped_after_repeated_misses_and_the_built_candle_stays(db, monkeypatch, dhan):
    inst = make_instrument(db)
    seed_history(db, inst)
    stub_sync(monkeypatch, lambda kw: used())
    dhan(TEST_MINUTES)
    rp.ensure_latest_daily_candle(db, inst, None, now=NOW)
    dhan([], daily=[])
    for i in range(rp.MINUTE_REPLACE_MAX_ATTEMPTS):
        assert rp.replace_minute_built_candles(db, inst, None, NOW + timedelta(hours=3 + i)) == 0
    assert db.query(DailyBarFromMinutes).count() == 0
    assert db.query(MarketBar).filter_by(instrument_id=inst.id, timestamp=datetime(2026, 11, 5, tzinfo=timezone.utc)).one().close == Decimal("98")
