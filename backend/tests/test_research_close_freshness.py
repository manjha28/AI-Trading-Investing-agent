"""Daily research is done for a stock only when its run used the last completed session's close; otherwise it is retried once the close is stored,
or after an hour, at most a few times. Test data: hand-made instruments, runs, briefs and bars in an in-memory database."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Instrument, InstrumentResearchBrief, InstrumentResearchRun, MarketBar, User
from app.research_daily import CLOSE_RETRY_ATTEMPTS, done_with_close

NOW = datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc)          # Wed 18:00 IST, after the 16 Dec close
TODAY_BAR = datetime(2026, 12, 16, 3, 45, tzinfo=timezone.utc)     # the 16 Dec daily candle
YESTERDAY_BAR = datetime(2026, 12, 15, 3, 45, tzinfo=timezone.utc)


@pytest.fixture
def db():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    with Session(e) as s:
        yield s
    e.dispose()


def _setup(db):
    u = User(id=uuid4(), email=f"{uuid4()}@example.invalid", password_hash="x", email_verified=True, created_at=NOW)
    i = Instrument(id=uuid4(), symbol="AAA", display_name="AAA", asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                   is_synthetic=False, relink_required=False, created_at=NOW)
    db.add_all([u, i])
    db.commit()
    return u.id, i.id


def _run(db, uid, iid, started, bar):
    run = InstrumentResearchRun(id=uuid4(), user_id=uid, instrument_id=iid, started_at=started, finished_at=started, status="complete")
    db.add(run)
    db.flush()
    db.add(InstrumentResearchBrief(id=uuid4(), run_id=run.id, instrument_id=iid, sections={"technicals": {"latest_bar": bar.isoformat()}}, renderer="template", created_at=started))
    db.commit()


def _bar(db, iid, ts):
    db.add(MarketBar(id=uuid4(), instrument_id=iid, interval="1d", timestamp=ts, open=Decimal(100), high=Decimal(101), low=Decimal(99), close=Decimal(100),
                     volume=Decimal(1), source="dhan", retrieved_at=NOW, is_synthetic=False))
    db.commit()


def test_run_with_todays_close_is_done(db):
    uid, iid = _setup(db)
    _run(db, uid, iid, NOW - timedelta(minutes=20), TODAY_BAR)
    assert iid in done_with_close(db, uid, NOW)


def test_run_with_yesterdays_close_is_retried_as_soon_as_the_close_is_stored(db):
    uid, iid = _setup(db)
    _run(db, uid, iid, NOW - timedelta(minutes=20), YESTERDAY_BAR)
    _bar(db, iid, YESTERDAY_BAR)
    assert iid in done_with_close(db, uid, NOW)          # close not stored yet: waits up to an hour
    _bar(db, iid, TODAY_BAR)
    assert iid not in done_with_close(db, uid, NOW)      # close stored: redo now


def test_run_with_yesterdays_close_is_retried_after_an_hour_then_given_up(db):
    uid, iid = _setup(db)
    _run(db, uid, iid, NOW - timedelta(minutes=90), YESTERDAY_BAR)
    assert iid not in done_with_close(db, uid, NOW)
    for k in range(CLOSE_RETRY_ATTEMPTS - 1):
        _run(db, uid, iid, NOW - timedelta(minutes=80 - k), YESTERDAY_BAR)
    assert iid in done_with_close(db, uid, NOW)          # no close after several tries (suspended, no trade): stop retrying this session


def test_a_run_left_running_by_a_restart_is_researched_again(db):
    uid, iid = _setup(db)
    db.add(InstrumentResearchRun(id=uuid4(), user_id=uid, instrument_id=iid, started_at=NOW - timedelta(minutes=5), finished_at=None, status="running"))
    db.commit()
    assert iid in done_with_close(db, uid, NOW)          # still running: leave it alone
    assert iid not in done_with_close(db, uid, NOW + timedelta(minutes=30))   # cut off by a restart: research it again
