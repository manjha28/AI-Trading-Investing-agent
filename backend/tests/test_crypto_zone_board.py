"""Crypto zone board cold-start fix: a symbol with little/no stored history must get a full-window sync,
not just the 2-hour top-up (which can never reach the multi-day warmup floor on its own)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models.crypto_delta import CryptoCandle
from app.services import crypto_zone_board as czb

NOW = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)


@pytest.fixture
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


def add_candles(db, symbol, n, end=NOW):
    for i in range(n):
        t = end - timedelta(minutes=5 * (n - i))
        db.add(CryptoCandle(id=uuid4(), symbol=symbol, resolution="5m", open_time=t, open=Decimal("100"), high=Decimal("101"),
                            low=Decimal("99"), close=Decimal("100"), volume=Decimal("10"), source="delta", fetched_at=end))
    db.commit()


def test_a_never_synced_symbol_gets_the_full_lookback_window_not_just_two_hours(engine):
    with Session(engine) as db:
        with patch.object(czb, "sync_candles") as mocked, patch.object(czb, "load_candles", return_value=[]):
            czb._refresh_and_load(db, "NEWCOIN", NOW)
    args = mocked.call_args[0]
    requested_start = args[3]
    assert requested_start == NOW - timedelta(days=czb.LOOKBACK_DAYS)      # not NOW - 2h


def test_a_well_stocked_symbol_only_gets_the_light_two_hour_top_up(engine):
    with Session(engine) as db:
        add_candles(db, "OLDCOIN", czb.COLD_START_FLOOR + 10)
        with patch.object(czb, "sync_candles") as mocked, patch.object(czb, "load_candles", return_value=[]):
            czb._refresh_and_load(db, "OLDCOIN", NOW)
    args = mocked.call_args[0]
    requested_start = args[3]
    assert requested_start == NOW - timedelta(hours=2)


# ---- crypto-specific rebuild: tradeable filter, cost-aware R:R, ranking, between-zones -------------------

def _zone(lo, hi, atr, direction=1):
    return {"hi": hi, "lo": lo, "atr": atr, "direction": direction}


def test_zone_tradeable_has_no_fixed_price_floor_unlike_equity():
    # a sub-cent altcoin at $0.005 must not be rejected just for being cheap - only width and turnover matter.
    tradeable, reasons = czb.zone_tradeable(_zone(0.0048, 0.0052, 0.0002), last=0.005, turnover_usd=5_000_000.0)
    assert tradeable is True and reasons == []


def test_zone_tradeable_flags_narrow_zones_and_thin_turnover():
    narrow, r1 = czb.zone_tradeable(_zone(99.9, 100.1, 2.0), last=100.0, turnover_usd=5_000_000.0)
    assert narrow is False and any("wide" in x for x in r1)
    thin, r2 = czb.zone_tradeable(_zone(90.0, 110.0, 2.0), last=100.0, turnover_usd=100_000.0)
    assert thin is False and any("turnover" in x for x in r2)


def test_zone_tradeable_treats_unknown_turnover_as_untradeable():
    tradeable, reasons = czb.zone_tradeable(_zone(90.0, 110.0, 2.0), last=100.0, turnover_usd=None)
    assert tradeable is False and any("unknown" in x for x in reasons)


def test_realistic_reward_risk_uses_deltas_fee_not_dhans():
    # bullish: stop = lo - 0.1*ATR = 49900 - 2 = 49898; risk = 50000-49898 = 102.
    # entry 50000, target 50500: gross reward 500, cost = 50000 * 0.00118 = 59.0 (Delta's round-trip, not Dhan's).
    z = _zone(49900.0, 49950.0, 20.0, direction=1)
    rr = czb.realistic_reward_risk(z, 50000.0, 50500.0, czb.CFG)
    stop = 49900.0 - 0.1 * 20.0
    risk = 50000.0 - stop
    cost = 50000.0 * czb.CFG.round_trip_cost_pct / 100
    expected = round((500.0 - cost) / risk, 1)
    assert rr == expected and 0 < expected < 20


def test_realistic_reward_risk_none_when_cost_eats_the_reward():
    z = _zone(49900.0, 49950.0, 20.0, direction=1)
    assert czb.realistic_reward_risk(z, 50000.0, 50010.0, czb.CFG) is None


def test_mark_between_zones_keeps_the_nearer_zone_once():
    live = {"bullish": {"distance_atr": 0.4, "tradeable": True, "tradeable_reasons": []},
            "bearish": {"distance_atr": 0.9, "tradeable": True, "tradeable_reasons": []}}
    czb.mark_between_zones(live)
    assert "bearish" not in live
    assert live["bullish"]["tradeable"] is False and live["bullish"]["tradeable_reasons"] == ["Between zones: skip"]


def test_rank_key_orders_by_checks_then_distance_then_turnover():
    strong_far = {"symbol": "A", "turnover_usd": "50000000", "zones": {"bullish": {"passed": 4, "distance_atr": 2.0, "tradeable": True}}}
    weak_near = {"symbol": "B", "turnover_usd": "50000000", "zones": {"bullish": {"passed": 1, "distance_atr": 0.1, "tradeable": True}}}
    ordered = sorted([weak_near, strong_far], key=lambda c: czb._rank_key(c, "bullish"))
    assert [c["symbol"] for c in ordered] == ["A", "B"]   # more checks beats being closer, same rule as equity B2
