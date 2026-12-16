"""Locked buy calls: levels fixed when a buy is first shown, statuses on the daily bars, notes instead of flips, cooling after a close, Telegram on the call's own levels.
Every price, bar and row below is TEST DATA (fixtures), not market data."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.buy_band_alerts import check, trade_watch, watch_list
from app.db import Base
from app.models import BuyBandAlert, Instrument, InstrumentProviderIdentifier, User
from app.models.stock_call import StockCall
from app.models.stock_verdict import StockVerdict
from app.services import call_book as cb

CALL_DAY = date(2026, 12, 1)                                      # a Tuesday
NOW = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
SOON = datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc)          # the day after the stop: still resting
SWING = dict(cb.DEFAULTS["swing"])
POS = dict(cb.DEFAULTS["positional"])
TEST_LEVELS = {"planned_entry": 100, "stop": 95, "targets": [{"price": 110, "label": "T1"}, {"price": 120, "label": "T2"}],
               "entry_status": "WAIT_FOR_ENTRY", "entry_zone": {"low": 99, "high": 101}}


def bars(rows):  # TEST DATA: (open, high, low, close) per session after the call day
    return [r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows], [r[3] for r in rows]


# ───────────── the lifecycle on daily bars ─────────────
def test_limit_entry_then_first_target_without_part_booking():
    r = cb.play("WAIT_FOR_ENTRY", 100, 95, 110, 120, *bars([(104, 105, 102, 103), (102, 103, 99.5, 101), (101, 111, 100, 110)]), SWING)
    assert (r["status"], r["k_in"], r["entry"], r["k_out"], r["exit"]) == ("target_hit", 1, 100, 2, 110)
    assert cb.realised_pct(r) == pytest.approx(10.0)


def test_stop_is_checked_before_the_target_on_the_same_bar():
    r = cb.play("ENTER_NOW", 100, 95, 110, None, *bars([(100, 101, 99, 100), (100, 112, 94, 96)]), SWING)
    assert (r["status"], r["exit"]) == ("stop_hit", 95)
    assert cb.result_of(r["status"], cb.realised_pct(r)) == "wrong"


def test_no_target_credit_on_the_day_a_resting_entry_fills():
    r = cb.play("WAIT_FOR_ENTRY", 100, 95, 110, None, *bars([(104, 112, 99, 111)]), SWING)
    assert r["status"] == "open"


def test_entry_window_runs_out():
    r = cb.play("WAIT_FOR_ENTRY", 100, 95, 110, None, *bars([(105, 106, 104, 105)] * SWING["entry_window"]), SWING)
    assert r["status"] == "expired" and cb.result_of("expired", None) == "no_trade"
    assert cb.play("WAIT_FOR_ENTRY", 100, 95, 110, None, *bars([(105, 106, 104, 105)] * 2), SWING)["status"] == "waiting"


def test_gap_below_the_stop_cancels_an_enter_now_call():
    assert cb.play("ENTER_NOW", 100, 95, 110, None, *bars([(94, 96, 93, 95)]), SWING)["status"] == "cancelled"


def test_part_booking_moves_the_stop_to_entry():
    rows = [(100, 101, 99, 100), (101, 111, 100, 109), (108, 109, 99.5, 100)]
    r = cb.play("ENTER_NOW", 100, 95, 110, 120, *bars(rows), POS)
    assert (r["status"], r["k_book"], r["exit"]) == ("booked_exit", 1, 100)
    assert cb.realised_pct(r) == pytest.approx(5.0)                   # half at +10%, half at entry
    r = cb.play("ENTER_NOW", 100, 95, 110, 120, *bars(rows[:2] + [(109, 121, 108, 120)]), POS)
    assert r["status"] == "target_hit" and cb.realised_pct(r) == pytest.approx(15.0)
    assert cb.play("ENTER_NOW", 100, 95, 110, 120, *bars(rows[:2]), POS)["status"] == "book_profit"


def test_time_up_at_the_close_after_the_hold():
    cfg = SWING | {"hold": 3}
    r = cb.play("ENTER_NOW", 100, 95, 110, None, *bars([(100, 102, 98, 101)] * 5), cfg)
    assert (r["status"], r["k_out"], r["exit"]) == ("time_up", 3, 101)


# ───────────── the page and the database ─────────────
@pytest.fixture
def world(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = Session(engine)
    user = User(id=uuid4(), email=f"{uuid4()}@example.invalid", password_hash="x", email_verified=True, created_at=NOW)
    inst = Instrument(id=uuid4(), symbol="TESTCO", display_name="Test Co", asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                      is_synthetic=False, relink_required=False, created_at=NOW)
    db.add_all([user, inst])
    db.flush()
    db.add(InstrumentProviderIdentifier(instrument_id=inst.id, provider="dhan", provider_instrument_id="7|NSE_EQ", provider_symbol="TESTCO", is_verified=True, last_seen_at=NOW))
    db.commit()
    frames: dict = {"rows": []}

    def frame(_db, _iid, _now):
        rows = frames["rows"]
        if not rows:
            return None
        idx = pd.DatetimeIndex([pd.Timestamp(CALL_DAY + timedelta(days=k + 1)) for k in range(len(rows))])
        return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)
    monkeypatch.setattr(cb, "_frame", frame)
    cb._LAST_UPDATE.clear()
    return SimpleNamespace(db=db, user=user, inst=inst, frames=frames)


def row(w, bucket="setup_waiting", levels=None, verdict="buy_on_trigger", day=CALL_DAY):
    return {"instrument_id": str(w.inst.id), "symbol": "TESTCO", "bucket": bucket, "action": "", "stale": False, "stale_close": False, "held": False,
            "last_close_date": day.isoformat(), "stock_verdicts": {"swing": verdict}, "levels": {"swing": levels or dict(TEST_LEVELS)}}


def test_a_buy_is_locked_and_never_flips(world):
    w = world
    cb.lock_rows(w.db, w.user.id, [row(w)], NOW)
    calls = list(w.db.scalars(select(StockCall)))
    assert len(calls) == 1 and calls[0].status == "waiting" and calls[0].planned_entry == Decimal("100")
    nxt = row(w, bucket="no_new_entry", levels={**TEST_LEVELS, "planned_entry": 90, "stop": 80}, verdict="watch", day=CALL_DAY + timedelta(days=1))
    nxt["action"] = "Do not make a new entry now"
    book = cb.lock_rows(w.db, w.user.id, [nxt], NOW)
    assert nxt["bucket"] == "setup_waiting" and nxt["locked"] and nxt["levels"]["swing"]["planned_entry"] == 100
    assert nxt["action"].startswith("Waiting for entry") and len(nxt["calls"]) == 1
    assert len(list(w.db.scalars(select(StockCall)))) == 1 and book["summary"]["open"] == 1


def test_filled_call_shows_in_trade_and_a_stop_starts_the_rest(world):
    w = world
    cb.lock_rows(w.db, w.user.id, [row(w)], SOON)
    w.frames["rows"] = [(102, 103, 99.5, 101)]
    cb._LAST_UPDATE.clear()
    r = row(w, bucket="radar")
    cb.lock_rows(w.db, w.user.id, [r], SOON)
    assert r["bucket"] == "in_trade" and r["calls"][0]["status"] == "open"
    w.frames["rows"].append((100, 100, 94, 95))
    cb._LAST_UPDATE.clear()
    r = row(w, day=CALL_DAY + timedelta(days=2))
    book = cb.lock_rows(w.db, w.user.id, [r], SOON)
    call = w.db.scalar(select(StockCall))
    assert (call.status, call.result, call.exit_price) == ("stop_hit", "wrong", Decimal("95"))
    assert call.cool_until is not None and call.cool_until > call.exit_on
    assert r["bucket"] == "no_new_entry" and r["action"].startswith("Resting") and "swing" not in r["levels"]
    assert len(list(w.db.scalars(select(StockCall)))) == 1                    # no new call while resting
    assert book["summary"]["by_horizon"]["swing"]["hit_rate_pct"] == 0.0


def test_a_weaker_view_adds_a_note_and_a_hard_reason_ends_the_call(world):
    w = world
    cb.lock_rows(w.db, w.user.id, [row(w)], NOW)
    w.frames["rows"] = [(102, 103, 99.5, 101), (101, 104, 100, 103)]

    def verdict(day, v, veto=None, why="Test reason."):
        w.db.add(StockVerdict(instrument_id=w.inst.id, user_id=w.user.id, as_of=day, computed_at=NOW, horizon="swing", verdict=v, lens={},
                              reasons={"reasons": [why], "veto": veto, "unknown_veto": []}, model_version="test"))
        w.db.commit()
    verdict(CALL_DAY + timedelta(days=1), "watch")
    cb.update(w.db, w.user.id, NOW, with_review=True)
    call = w.db.scalar(select(StockCall))
    assert call.status == "open" and call.notes[-1]["kind"] == "review" and "The call stands" in call.notes[-1]["text"]
    verdict(CALL_DAY + timedelta(days=2), "avoid", veto="material_news", why="Material negative headline: test.")
    cb.update(w.db, w.user.id, NOW, with_review=True)
    call = w.db.scalar(select(StockCall))
    assert call.status == "exit_early" and call.result == "right" and call.exit_price == Decimal("103")


def test_event_veto_only_adds_a_note(world):
    w = world
    cb.lock_rows(w.db, w.user.id, [row(w)], NOW)
    w.db.add(StockVerdict(instrument_id=w.inst.id, user_id=w.user.id, as_of=CALL_DAY + timedelta(days=1), computed_at=NOW, horizon="swing", verdict="avoid", lens={},
                          reasons={"reasons": ["Results on test day."], "veto": "event", "unknown_veto": []}, model_version="test"))
    w.db.commit()
    cb.update(w.db, w.user.id, NOW, with_review=True)
    call = w.db.scalar(select(StockCall))
    assert call.status == "waiting" and call.notes[-1]["kind"] == "event"


def test_history_is_rebuilt_once_from_stored_buy_verdicts(world, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "verdict_engine", "v4")                     # under V5 no record is rebuilt from the old verdicts
    w = world
    for k in range(3):                                                         # the same buy three nights running is one call, not three
        w.db.add(StockVerdict(instrument_id=w.inst.id, user_id=w.user.id, as_of=CALL_DAY + timedelta(days=k), computed_at=NOW, horizon="swing", verdict="buy_on_trigger", lens={},
                              reasons={"reasons": ["x"], "veto": None, "levels": TEST_LEVELS}, model_version="test"))
    w.db.commit()
    w.frames["rows"] = [(104, 105, 102, 103)] * 3
    assert cb.backfill_from_verdicts(w.db, w.user.id, NOW) == 1
    assert cb.backfill_from_verdicts(w.db, w.user.id, NOW) == 0
    assert w.db.scalar(select(StockCall)).source == "history"


# ───────────── Telegram on the call's own levels ─────────────
def test_alerts_watch_the_locked_band_and_send_a_call_alert_once(world):
    w = world
    r = row(w)
    cb.lock_rows(w.db, w.user.id, [r], NOW)
    r["engine"] = {"horizons": {"swing": {"decision": "watch"}}}
    payload = {"buckets": {"setup_waiting": [r]}}
    assert watch_list(payload)[0]["bands"][0]["low"] == Decimal("99")
    w.frames["rows"] = [(102, 103, 99.5, 101)]
    cb._LAST_UPDATE.clear()
    r2 = row(w, bucket="radar")
    cb.lock_rows(w.db, w.user.id, [r2], NOW)
    payload = {"buckets": {"in_trade": [r2]}}
    assert trade_watch(payload)[0]["target"] == Decimal("110")
    sent = []
    at = datetime(2026, 12, 15, 5, 0, 20, tzinfo=timezone.utc)                # 10:30 IST
    fetch = lambda _req: {"NSE_EQ": {"7": SimpleNamespace(timestamp=at, close=Decimal("111"))}}  # noqa: E731 - TEST DATA
    out = check(w.db, w.user.id, payload, fetch, at, send_lines=lambda lines, **k: sent.append(lines) or True)
    assert out["call_alerts"] == 1 and "reached its target 110" in sent[0][0]
    out = check(w.db, w.user.id, payload, fetch, at + timedelta(minutes=15), send_lines=lambda lines, **k: sent.append(lines) or True)
    assert out["call_alerts"] == 0
    assert w.db.scalar(select(BuyBandAlert).where(BuyBandAlert.kind == "call_target")) is not None


# ───────────── the settings chosen on the server ─────────────
from app.services import call_calibration as cal  # noqa: E402


def test_sequence_makes_one_call_at_a_time_and_rests_after_a_loss():
    o, h, lo, c = bars([(100, 101, 99, 100)] * 2 + [(100, 100, 94, 95)] + [(96, 97, 95, 96)] * 20)   # TEST DATA: a fill, then the stop
    cards = [{"t": k, "status": "ENTER_NOW", "planned": 100, "stop": 95, "t1": 110, "t2": None} for k in (0, 1, 4, 12)]
    cfg = SWING | {"cool_after_loss": 5}
    out = cal.run_sequence(cards, o, h, lo, c, cfg)
    assert [t["t"] for t in out][:2] == [0, 12] and out[0]["status"] == "stop_hit" and out[0]["r"] < -1


def test_a_setting_replaces_the_defaults_only_when_the_unseen_part_agrees():
    # TEST DATA: every card fills at the open and reaches 110 two sessions later, so resting after a loss never matters and the defaults stand
    rows = [(100, 101, 99, 100), (100, 102, 99, 101), (101, 111, 100, 110)] * 60
    o, h, lo, c = bars(rows)
    cards = [{"t": k, "status": "ENTER_NOW", "planned": 100, "stop": 95, "t1": 110, "t2": None} for k in range(2, len(rows) - 5, 3)]
    out = cal.choose([{"cards": cards, "o": o, "h": h, "lo": lo, "c": c, "split": len(rows) // 2}], "swing")
    assert out["settings"]["cool_after_loss"] == cb.DEFAULTS["swing"]["cool_after_loss"]
    assert "score" not in out["default"]["test"] and out["default"]["train"]["n"] > 0


def test_flip_rate_from_stored_nightly_verdicts(world):
    w = world
    for k, v in enumerate(["buy_now", "watch", "watch", "watch", "buy_on_trigger", "buy_now", "buy_now", "buy_now"]):    # TEST DATA
        w.db.add(StockVerdict(instrument_id=w.inst.id, user_id=w.user.id, as_of=CALL_DAY + timedelta(days=k), computed_at=NOW, horizon="swing", verdict=v, lens={},
                              reasons={}, model_version="test"))
    w.db.commit()
    assert cal.flip_stats(w.db, w.user.id)["swing"] == {"new_buys": 2, "flipped_within": 3, "flipped": 1, "flip_pct": 50.0}


# ───────────── V5 calls follow V5's own exits (owner, 17 Dec 2026) ─────────────
def test_a_breakout_trigger_fills_only_when_price_trades_through_the_entry():
    r = cb.play("BUY_STOP", 100, 95, 110, None, *bars([(97, 99, 96, 98), (99, 101, 98, 100)]), SWING)
    assert (r["status"], r["k_in"], r["entry"]) == ("open", 1, 100)
    r = cb.play("BUY_STOP", 100, 95, 110, None, *bars([(102, 103, 101, 102)]), SWING)
    assert r["entry"] == 102                                                 # a gap above the trigger fills at the open


def test_v5_positional_trails_after_booking_and_exits_on_a_weekly_close_below_trend():
    rows = [(100, 101, 99, 100), (101, 111, 100, 109), (108, 109, 104, 105)]
    trail = [float("nan"), 90.0, 105.5]                                      # the average known before each bar opens
    r = cb.play("ENTER_NOW", 100, 95, 110, 130, *bars(rows), POS, trail=trail)
    assert (r["status"], r["exit"]) == ("booked_exit", 105.5)               # booked at 110, then the trail stopped the rest out
    r = cb.play("ENTER_NOW", 100, 95, 110, 130, *bars(rows[:1] + [(100, 102, 99, 98)]), POS, trend_exit=[False, True])
    assert (r["status"], r["exit"]) == ("exit_early", 98)


def test_v5_lifecycle_overrides_the_calibrated_settings():
    v5 = {**TEST_LEVELS, "engine": "engine-v5-0.1.0"}
    assert cb.cfg_for(v5, "positional", POS)["hold"] == 130 and cb.cfg_for(v5, "swing", SWING)["hold"] == 15
    assert cb.cfg_for(TEST_LEVELS, "positional", POS) == POS


def test_weekly_trend_exit_marks_only_completed_weeks_below_the_average():
    days = pd.bdate_range("2026-01-05", periods=200)
    closes = [100.0 + k * 0.5 for k in range(190)] + [60.0] * 10           # a long rise, then two weeks far below the 30-week average
    frame = pd.DataFrame({"close": closes}, index=days)
    _, trend = cb.exit_series(frame, days, {"trend_weeks": 30})
    marked = [d for d, t in zip(days, trend) if t]
    assert marked and all(d.weekday() == 4 for d in marked) and marked[0] >= days[190]


def test_long_term_v5_buys_are_not_locked(world):
    w = world
    r = row(w)
    r["levels"] = {"long_term": {**TEST_LEVELS, "engine": "engine-v5-0.1.0"}}
    r.pop("stock_verdicts")
    r["engine"] = {"horizons": {"long_term": {"decision": "buy_now"}}}
    cb.lock_rows(w.db, w.user.id, [r], NOW)
    assert list(w.db.scalars(select(StockCall))) == []


def test_history_is_not_rebuilt_from_old_verdicts_under_v5(world):
    w = world
    w.db.add(StockVerdict(instrument_id=w.inst.id, user_id=w.user.id, as_of=CALL_DAY, computed_at=NOW, horizon="swing", verdict="buy_on_trigger", lens={},
                          reasons={"reasons": ["x"], "veto": None, "levels": TEST_LEVELS}, model_version="test"))
    w.db.commit()
    assert cb.backfill_from_verdicts(w.db, w.user.id, NOW) == 0


def test_a_v5_call_ends_early_when_v5_turns_to_avoid(world):
    from app.models import InstrumentResearchBrief
    w = world
    lv = {**TEST_LEVELS, "engine": "engine-v5-0.1.0", "entry_status": "ENTER_NOW"}
    w.frames["rows"] = [(100, 101, 99, 100), (100, 102, 99, 101)]
    call = cb.open_call(w.db, w.user.id, w.inst.id, "positional", lv, "buy_now", CALL_DAY, NOW, cb.DEFAULTS["positional"])
    cb.apply_play(call, cb._frame(w.db, w.inst.id, NOW), cb.DEFAULTS["positional"], NOW)
    assert call.status == "open"
    w.db.add(InstrumentResearchBrief(run_id=uuid4(), instrument_id=w.inst.id, renderer="template", data_quality=[], created_at=NOW,
                                     sections={"engine_v5": {"horizons": {"positional": {"decision": "avoid", "why": ["The price is below a falling 30-week average."]}}}}))
    w.db.commit()
    assert cb.review(w.db, call, cb.DEFAULTS["positional"], NOW) == "exit_early"
    assert "30-week" in call.notes[-1]["text"]
