"""Our calls and expected timing (owner ask, 15 Dec 2026). TEST DATA: hand-made daily bars and verdict rows, never real prices."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Instrument, User
from app.models.stock_verdict import StockVerdict
from app.services import call_tracker as ct
from app.services import research_report as rr

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def _bars(closes, start="2026-06-01", spread=1.0):
    """TEST DATA: a daily frame on business days, high/low ``spread`` around each close."""
    idx = pd.bdate_range(start, periods=len(closes))
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"open": c, "high": c + spread, "low": c - spread, "close": c, "volume": 1000.0}, index=idx)


def _night(day, verdict="buy_on_trigger", planned=100.0, stop=95.0, t1=110.0, status="WAIT_FOR_ENTRY"):
    return SimpleNamespace(as_of=day, verdict=verdict, reasons={"levels": {"planned_entry": str(planned), "stop": str(stop), "targets": [{"price": str(t1), "label": "T1"}], "entry_status": status}})


def test_expected_timing_rising_stock_reaches_target_before_stop():
    rng = np.random.default_rng(7)
    closes = 100 + np.cumsum(0.4 + rng.normal(0, 1.0, 700))          # TEST DATA: steady rise with noise
    f = _bars(closes)
    entry = float(closes[-1])
    t = ct.expected_timing(f, entry, entry - 3, entry + 3, 60, start=date(2026, 12, 15))
    assert t is not None and t["sample"] >= ct.TIMING_MIN_SAMPLE
    assert t["target"]["chance_pct"] > t["stop"]["chance_pct"]
    assert 1 <= t["target"]["sessions"] <= 60 and t["target"]["by"] > "2026-12-15"
    assert abs(t["target"]["chance_pct"] + t["stop"]["chance_pct"] + t["neither_pct"] - 100) < 0.2


def test_expected_timing_needs_history_and_sane_levels():
    f = _bars([100.0] * 40)
    assert ct.expected_timing(f, 100, 95, 110, 15) is None              # too short
    assert ct.expected_timing(_bars(np.linspace(50, 150, 700)), 100, 101, 110, 15) is None   # stop above entry


def test_a_call_that_fills_then_reaches_target_is_right():
    closes = [105.0] * 3 + [100.0] + [104.0, 108.0, 112.0] + [112.0] * 3      # TEST DATA: dips into the entry, then rises through T1
    f = _bars(closes, start="2026-11-02")
    c = ct.follow([_night(date(2026, 10, 30))], f, "swing", NOW.date(), date(2026, 12, 15))
    assert c["status"] == "t1" and c["filled_on"] == "2026-11-05" and c["entry"] == 100.0


def test_a_call_that_hits_the_stop_is_wrong_and_open_calls_report_their_return():
    f = _bars([100.0, 97.0, 93.0, 92.0], start="2026-11-02", spread=0.5)
    assert ct.follow([_night(date(2026, 10, 30))], f, "swing", NOW.date(), date(2026, 12, 15))["status"] == "stop"
    g = _bars([100.0, 101.0, 103.0], start="2026-12-10", spread=0.5)
    c = ct.follow([_night(date(2026, 12, 9))], g, "swing", NOW.date(), date(2026, 12, 15))
    assert c["status"] == "open" and c["return_pct"] == 3.0 and c["sessions"] == 3


def test_an_unfilled_call_waits_while_renewed_and_is_missed_after():
    f = _bars([120.0] * 10, start="2026-12-01")
    nights = [_night(date(2026, 12, 1) + timedelta(days=d)) for d in range(0, 14, 1)]
    assert ct.follow(nights, f, "swing", NOW.date(), date(2026, 12, 15))["status"] == "waiting"
    assert ct.follow(nights[:2], f, "swing", NOW.date(), date(2026, 12, 15))["status"] == "missed"


def test_a_break_of_more_than_five_sessions_starts_a_new_call():
    days = [date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 20), date(2026, 11, 21)]
    eps = ct._episodes([SimpleNamespace(as_of=d) for d in days])
    assert [len(e) for e in eps] == [2, 2]


@pytest.fixture
def db():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    with Session(e) as s:
        yield s
    Base.metadata.drop_all(e)
    e.dispose()


def _verdict(db, uid, iid, day, verdict="watch"):
    for h in ("swing", "positional", "long_term"):
        db.add(StockVerdict(instrument_id=iid, user_id=uid, as_of=day, computed_at=NOW, horizon=h, verdict=verdict, lens={}, reasons={}, model_version="test"))
    db.commit()


def test_report_keeps_each_stocks_own_newest_verdict_while_the_nightly_run_is_part_way(db):
    uid = uuid4()
    db.add(User(id=uid, email="t@example.invalid", password_hash="x", email_verified=True, created_at=NOW))
    a, b, old = (Instrument(id=uuid4(), symbol=s, display_name=s, asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata", is_synthetic=False,
                            relink_required=False, created_at=NOW) for s in ("AAA", "BBB", "OLD"))
    db.add_all([a, b, old])
    db.commit()
    _verdict(db, uid, a.id, date(2026, 12, 14), "buy_now")
    _verdict(db, uid, b.id, date(2026, 12, 14), "buy_on_trigger")
    _verdict(db, uid, a.id, date(2026, 12, 15), "watch")                # tonight's run has reached AAA only
    _verdict(db, uid, old.id, date(2026, 12, 1), "buy_now")              # older than the keep window
    rows, day = rr.latest_verdicts(db, uid)
    got = {(r.instrument_id, r.horizon): r.verdict for r in rows}
    assert got[(a.id, "swing")] == "watch" and got[(b.id, "swing")] == "buy_on_trigger"
    assert old.id not in day and day[b.id] == date(2026, 12, 14) and len(rows) == 6


def test_build_lists_every_call_with_todays_verdict(db, monkeypatch):
    uid = uuid4()
    db.add(User(id=uid, email="u@example.invalid", password_hash="x", email_verified=True, created_at=NOW))
    i = Instrument(id=uuid4(), symbol="CCC", display_name="CCC", asset_class="equity", venue="BSE", currency="INR", country="IN", timezone="Asia/Kolkata", is_synthetic=False, relink_required=False, created_at=NOW)
    db.add(i)
    db.commit()
    for d in (date(2026, 12, 10), date(2026, 12, 11)):
        n = _night(d)
        db.add(StockVerdict(instrument_id=i.id, user_id=uid, as_of=d, computed_at=NOW, horizon="swing", verdict="buy_on_trigger", lens={}, reasons=n.reasons, model_version="test"))
    db.commit()
    from app.services import research_pipeline as rp
    monkeypatch.setattr(rp, "_daily_frame", lambda *a, **k: _bars([120.0, 121.0, 122.0], start="2026-12-11"))
    out = ct.build(db, uid, NOW, latest_verdicts={i.id: {"swing": "watch"}})
    assert len(out["calls"]) == 1
    c = out["calls"][0]
    assert c["symbol"] == "CCC" and c["status"] == "waiting" and c["today_verdict"] == "watch" and c["called_on"] == "2026-12-10"
    assert ct.open_by_instrument(out)[str(i.id)][0]["status"] == "waiting"
