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
