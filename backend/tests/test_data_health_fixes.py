"""11 Dec 2026 data-gap fixes: scan data skips on the Signals dashboard, the public status endpoint, Dhan holdings on the zone board,
the after-close holdings value window. TEST DATA only (fixtures below never reach a runtime path)."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import BrokerMirror, Instrument, MarketBar, User
from app.models.jobs import ScanRun
from app.models.strategies import ScanRejection

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def test_engine():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    yield e
    Base.metadata.drop_all(e)
    e.dispose()


def _user(db: Session) -> User:
    u = User(email=f"{uuid4().hex[:8]}@example.com", password_hash="x", created_at=datetime.now(timezone.utc), email_verified=True)
    db.add(u)
    db.commit()
    return u


def _scan(db: Session, user_id, started: datetime, rejections: list[tuple]) -> None:
    """One scan of two strategies; ``rejections`` are (strategy index, instrument id, reason code)."""
    group, strategies = uuid4(), [uuid4(), uuid4()]
    instruments = list({iid for _s, iid, _c in rejections}) + [uuid4()]
    for sid in strategies:
        db.add(ScanRun(scan_run_id=group, user_id=user_id, strategy_id=sid, trigger="schedule", status="succeeded", started_at=started,
                       finished_at=started, pairs_scanned=len(instruments), instrument_ids=[str(i) for i in instruments]))
    for s, iid, code in rejections:
        db.add(ScanRejection(user_id=user_id, scan_run_id=group, strategy_id=strategies[s], strategy_version_id=uuid4(), instrument_id=iid,
                             reason_code=code, recorded_at=started, payload={}))
    db.commit()


def test_dashboard_counts_the_newest_scans_data_skips_once_per_stock(test_engine):
    from app.api.signals_lab import latest_scan_data_skips

    a, b, c = uuid4(), uuid4(), uuid4()
    with Session(test_engine) as db:
        u = _user(db)
        assert latest_scan_data_skips(db, u.id) is None
        _scan(db, u.id, datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc), [(0, a, "stale_data")])
        # newest scan: both strategies skip stock a as stale (one stock, not two), b has no history, c is a non-data rejection
        _scan(db, u.id, datetime(2026, 12, 11, 9, 45, tzinfo=timezone.utc),
              [(0, a, "stale_data"), (1, a, "stale_data"), (1, b, "no_history"), (0, c, "other")])
        out = latest_scan_data_skips(db, u.id)
    assert out["data_skips"] == 2
    assert out["data_skips_by_reason"] == {"stale_data": 1, "no_history": 1}
    assert out["instruments_scanned"] == 4


def test_public_status_reports_times_states_and_counts_only(test_engine, monkeypatch):
    from app.api import status

    monkeypatch.setattr(status, "engine", test_engine)
    now = datetime(2026, 12, 11, 5, 0, tzinfo=timezone.utc)          # Fri 10:30 IST, session open
    with Session(test_engine) as db:
        u = _user(db)
        inst = Instrument(symbol="RELIANCE", display_name="RELIANCE", asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                          created_at=now)
        db.add(inst)
        db.commit()
        db.add(MarketBar(instrument_id=inst.id, interval="1m", timestamp=datetime(2026, 12, 11, 4, 58, tzinfo=timezone.utc), open=Decimal(1), high=Decimal(1),
                         low=Decimal(1), close=Decimal(1), volume=Decimal(1), source="dhan", retrieved_at=now, is_synthetic=False))
        db.commit()
        _scan(db, u.id, datetime(2026, 12, 11, 4, 30, tzinfo=timezone.utc), [(0, uuid4(), "stale_data")])
        user_id = str(u.id)
    body = status.build_status(now)
    assert body["nse_session"] == "open" and body["database"] == "available"
    assert body["minute_data"]["age_seconds"] == 120
    assert body["latest_scan"]["skipped_for_data"] == 1 and body["latest_scan"]["status"] == "succeeded"
    assert body["ok"] is True and body["problems"] == []
    text = repr(body)
    assert user_id not in text and "@example.com" not in text
    for forbidden in ("token", "holding", "balance", "order", "position", "strategy", "password", "secret"):
        assert forbidden not in text.lower(), forbidden

    late = datetime(2026, 12, 11, 7, 0, tzinfo=timezone.utc)          # 12:30 IST: minute data 2 h old, scan 2.5 h old
    body = status.build_status(late)
    assert body["ok"] is False and "minute data is stale" in body["problems"] and "no scan in the last hour" in body["problems"]


def test_public_status_session_state():
    from app.api.status import nse_session_state

    assert nse_session_state(datetime(2026, 12, 11, 5, 0, tzinfo=timezone.utc)) == "open"      # Fri 10:30 IST
    assert nse_session_state(datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)) == "closed"   # Fri 17:30 IST
    assert nse_session_state(datetime(2026, 12, 12, 5, 0, tzinfo=timezone.utc)) == "closed"    # Saturday


def test_zone_board_my_holdings_include_holdings_that_exist_only_at_dhan(test_engine):
    from app.api.zone_board import held_symbols

    with Session(test_engine) as db:
        u = _user(db)
        now = datetime.now(timezone.utc)
        db.add(BrokerMirror(user_id=u.id, broker="dhan", kind="holding", symbol="JAMNAAUTO-EQ", exchange="NSE", product="", quantity=Decimal("3"), synced_at=now))
        db.add(BrokerMirror(user_id=u.id, broker="dhan", kind="holding", symbol="SOLD", exchange="NSE", product="", quantity=Decimal("0"), synced_at=now))
        db.add(BrokerMirror(user_id=u.id, broker="dhan", kind="position", symbol="INTRA", exchange="NSE", product="", quantity=Decimal("1"), synced_at=now))
        db.commit()
        assert held_symbols(db, u.id) == {"JAMNAAUTO"}


def test_after_close_holdings_value_is_due_from_1535_until_midnight_on_trading_days_only():
    from app.market_data_scheduler import _close_capture_day

    def at(y, m, d, hh, mm):
        return datetime(y, m, d, hh, mm, tzinfo=IST).astimezone(timezone.utc)

    assert _close_capture_day(at(2026, 12, 11, 15, 0)) is None                 # session still open
    assert str(_close_capture_day(at(2026, 12, 11, 15, 35))) == "2026-12-11"
    assert str(_close_capture_day(at(2026, 12, 11, 21, 40))) == "2026-12-11"    # past the old 16:10 cut-off: a restart no longer loses the day
    assert _close_capture_day(at(2026, 12, 12, 16, 0)) is None                 # Saturday
    assert _close_capture_day(at(2026, 11, 24, 16, 0)) is None                 # NSE holiday
