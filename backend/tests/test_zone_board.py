"""Order-block zone board. TEST DATA ONLY: hand-made candles and 1-minute bars in an in-memory database; nothing here flows into a runtime path."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app
from app.models import Instrument, MarketBar, User
from app.services import zone_board as zb

IST = zb.IST
WED = date(2026, 11, 18)          # a regular NSE trading day
TUE = date(2026, 11, 17)


def arrays(rows):
    """rows: (open, high, low, close, volume) tuples -> numpy arrays o, h, l, c, v."""
    a = np.array(rows, dtype=float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4]


def quiet(n, price=100.0):
    """n small alternating candles (range 1.0) around ``price``."""
    out = []
    for i in range(n):
        o, c = (price, price + 0.2) if i % 2 else (price + 0.2, price)
        out.append((o, price + 0.6, price - 0.4, c, 1000.0))
    return out


def with_zone(after, impulse_volume=3000.0):
    """20 quiet candles, a red candle (99-100), a big green impulse that closes beyond the prior highs, then ``after``."""
    return quiet(20) + [(100.0, 100.2, 98.8, 99.0, 1000.0), (99.0, 103.2, 98.9, 103.0, impulse_volume)] + after


def test_a_bullish_zone_is_the_last_red_candle_before_an_impulse_that_closes_beyond_structure():
    o, h, l, c, v = arrays(with_zone(quiet(5, 103.5)))
    zs = zb.find_zones(o, h, l, c, v, 1, 6)
    assert len(zs) == 1
    z = zs[0]
    assert (z["bar"], z["impulse"], z["lo"], z["hi"]) == (20, 21, 99.0, 100.0)       # the body of the red candle
    assert z["status"] == "fresh" and z["touch"] is None
    assert z["range"] / z["atr"] >= zb.CFG.impulse_atr
    assert z["vol_x"] == pytest.approx(3.0)


def test_fresh_tested_and_mitigated_use_completed_candle_closes_only():
    base = quiet(3, 103.5)
    # a wick into the zone that closes back above it: tested, not mitigated
    t = arrays(with_zone(base + [(103.0, 103.2, 99.6, 102.8, 1000.0)]))
    assert zb.find_zones(*t, 1, 6)[0]["status"] == "tested"
    # a wick below the zone that still closes above its low: tested
    w = arrays(with_zone(base + [(103.0, 103.2, 97.0, 99.4, 1000.0)]))
    assert zb.find_zones(*w, 1, 6)[0]["status"] == "tested"
    # a close below the zone low: mitigated, and the candle is recorded
    m = arrays(with_zone(base + [(103.0, 103.1, 97.5, 98.0, 1000.0)]))
    z = zb.find_zones(*m, 1, 6)[0]
    assert z["status"] == "mitigated" and z["touch"] == len(m[0]) - 1


def test_a_weak_move_or_a_wick_only_break_is_not_an_impulse():
    small = arrays(quiet(20) + [(100.0, 100.2, 98.8, 99.0, 1000.0), (99.0, 100.2, 98.9, 100.0, 1000.0)] + quiet(3, 100.5))     # range under 1.8 x ATR, close not beyond the highs
    assert zb.find_zones(*small, 1, 6) == []
    wick = arrays(quiet(20) + [(100.0, 100.2, 98.8, 99.0, 1000.0), (99.0, 105.0, 98.9, 99.8, 1000.0)] + quiet(3, 100.0))        # big range, but it closes back inside
    assert zb.find_zones(*wick, 1, 6) == []


def test_a_run_of_impulse_candles_counts_once_and_the_bearish_rule_mirrors():
    run = arrays(quiet(20) + [(100.0, 100.2, 98.8, 99.0, 1000.0), (99.0, 103.2, 98.9, 103.0, 3000.0), (103.0, 107.2, 102.9, 107.0, 3000.0)] + quiet(3, 107.5))
    assert len(zb.find_zones(*run, 1, 6)) == 1
    bear = arrays(quiet(20) + [(100.0, 101.2, 99.8, 101.0, 1000.0), (101.0, 101.1, 96.8, 97.0, 3000.0)] + quiet(3, 96.5))      # green candle, then a big red impulse
    zs = zb.find_zones(*bear, -1, 6)
    assert len(zs) == 1 and (zs[0]["lo"], zs[0]["hi"]) == (100.0, 101.0) and zs[0]["status"] == "fresh"


def test_candles_before_the_session_only_warm_up_and_never_make_a_zone():
    o, h, l, c, v = arrays(with_zone(quiet(5, 103.5)))
    assert zb.find_zones(o, h, l, c, v, 1, 25) == []          # the impulse is candle 21, before the session start at 25


def test_prices_are_decimal_strings_built_from_strings_never_floats():
    assert zb.px(1234.5) == "1234.50" and zb.px(0.1 + 0.2) == "0.30" and zb.px(None) is None and zb.px(float("nan")) is None
    assert isinstance(zb.px(99.999), str) and Decimal(zb.px(99.999)) == Decimal("100.00")


def _today1(day, rows):
    """rows: (hh, mm, close) -> a minimal today1 frame for _minute_path (only time/close are read)."""
    return pd.DataFrame({"time": [datetime.combine(day, time(hh, mm), IST).astimezone(timezone.utc) for hh, mm, _ in rows],
                         "close": [c for _, _, c in rows]})


def test_minute_path_is_against_the_previous_close_not_todays_open_when_known():
    path = zb._minute_path(_today1(WED, [(9, 15, 102.0), (9, 16, 103.0)]), day_open=102.0, prev_close=100.0)
    assert path[0] == pytest.approx(2.0)      # (102/100 - 1) * 100, NOT (102/102 - 1) * 100 = 0
    assert path[1] == pytest.approx(3.0)


def test_minute_path_falls_back_to_the_days_open_when_no_previous_close_is_stored():
    path = zb._minute_path(_today1(WED, [(9, 15, 102.0)]), day_open=102.0, prev_close=None)
    assert path[0] == pytest.approx(0.0)


def test_volume_profile_spreads_volume_over_the_candle_range_and_splits_up_and_down():
    o, h, l, c, v = (np.array(x, dtype=float) for x in ([10, 12], [11, 12], [10, 10], [11, 10], [100, 60]))   # an up minute 10-11, a down minute 12 -> 10
    p = zb.volume_profile(o, h, l, c, v, 4)
    assert abs(sum(p["up"]) - 100) <= 4 and abs(sum(p["down"]) - 60) <= 4        # nothing lost in the spreading (bins are rounded to whole shares)
    assert p["up"][3] == 0 and p["down"][3] > 0                                  # the up minute never reaches the top bin; the down minute spans all four
    assert len(p["up"]) == 4 and p["low"] == "10.00" and p["high"] == "12.00"
    assert zb.volume_profile(o, h, l, c, np.zeros(2), 4) is None               # no volume: no profile, not a flat one
    assert zb.volume_profile(np.array([5.0]), np.array([5.0]), np.array([5.0]), np.array([5.0]), np.array([9.0]), 4) is None


def test_support_and_resistance_come_from_confirmed_swings_merged_and_nearest_first():
    h = np.array([10, 11, 14, 11, 10, 11, 15, 11, 10, 11, 12, 11], dtype=float)
    l = h - 1
    lv = zb.swing_levels(h, l, 11.0)
    assert [x["price"] for x in lv["resistance"]] == ["14.00", "15.00"]
    assert all(x["kind"] in ("swing high", "session high") for x in lv["resistance"])
    assert lv["support"] and Decimal(lv["support"][0]["price"]) < Decimal("11")


def test_checks_report_unknown_as_none_not_false():
    z = {"direction": 1, "lo": 99.0, "hi": 100.0, "status": "fresh", "vol_x": None}
    checks = zb.zone_checks(z, 101.0, None, None)
    by = {x["key"]: x["pass"] for x in checks}
    assert by["impulse"] is True and by["fresh"] is True
    assert by["impulse_volume"] is None and by["vwap_side"] is None and by["at_poc"] is None


# ---- the feed state -------------------------------------------------------------------------------

def _t(day, hh, mm):
    return pd.Timestamp(datetime.combine(day, time(hh, mm), IST)).tz_convert("UTC")


def test_the_board_says_live_only_when_a_bar_from_the_open_session_is_stored():
    now = datetime.combine(WED, time(12, 0), IST).astimezone(timezone.utc)
    assert zb.market_state(_t(WED, 11, 58), now)["feed"] == "live"
    behind = zb.market_state(_t(TUE, 15, 29), now)
    assert behind["feed"] == "behind" and "not live" in behind["note"]
    after = datetime.combine(WED, time(18, 0), IST).astimezone(timezone.utc)
    closed = zb.market_state(_t(TUE, 15, 29), after)
    assert closed["feed"] == "closed" and "loaded after the close" in closed["note"]
    saturday = datetime.combine(date(2026, 11, 21), time(12, 0), IST).astimezone(timezone.utc)
    assert zb.market_state(_t(date(2026, 11, 20), 15, 29), saturday)["feed"] == "closed"
    assert zb.market_state(None, now)["feed"] == "none"


# ---- ranking and the pulse ------------------------------------------------------------------------

def _stock(sym, dist, passed, fno=False, change=0.5, sector="Banks", direction="bullish", tradeable=True, dist_atr=None, adtv=None):
    return {"symbol": sym, "name": sym, "fno": fno, "sector": sector, "change_pct": change,
            "zones": {direction: {"distance_pct": dist, "passed": passed, "tradeable": tradeable, "distance_atr": dist_atr, "adtv_crore": adtv}}}


# ---- A1: tradeable filter --------------------------------------------------------------------------

def _zone(lo, hi, atr):
    return {"hi": hi, "lo": lo, "atr": atr}


def test_zone_tradeable_flags_a_zone_narrower_than_both_atr_and_percent_floors():
    tradeable, reasons = zb.zone_tradeable(_zone(99.9, 100.1, 2.0), last=100.0, adtv_crore=20.0)   # width 0.2%, floors: 0.25*2=0.5, 0.15%=0.15 -> min 0.5
    assert tradeable is False and any("wide" in r for r in reasons)


def test_zone_tradeable_passes_a_wide_enough_liquid_zone():
    tradeable, reasons = zb.zone_tradeable(_zone(95.0, 105.0, 2.0), last=100.0, adtv_crore=20.0)
    assert tradeable is True and reasons == []


def test_zone_tradeable_flags_price_below_floor_even_if_wide():
    tradeable, reasons = zb.zone_tradeable(_zone(1.0, 2.0, 0.3), last=1.5, adtv_crore=20.0)
    assert tradeable is False and any("Price below" in r for r in reasons)


def test_zone_tradeable_treats_unknown_turnover_as_untradeable_not_a_free_pass():
    tradeable, reasons = zb.zone_tradeable(_zone(95.0, 105.0, 2.0), last=100.0, adtv_crore=None)
    assert tradeable is False and any("unknown" in r for r in reasons)


def test_zone_tradeable_flags_thin_turnover_below_the_floor():
    tradeable, reasons = zb.zone_tradeable(_zone(95.0, 105.0, 2.0), last=100.0, adtv_crore=2.0)
    assert tradeable is False and any("turnover" in r for r in reasons)


# ---- A3: clip bad opening-tick wicks -------------------------------------------------------------

def _minute_frame(day, start_hm, rows):
    """rows: (open, high, low, close, volume) tuples, one per consecutive minute from start_hm (IST) on ``day``."""
    hh, mm = start_hm
    base = datetime.combine(day, time(hh, mm), tzinfo=IST).astimezone(timezone.utc)
    return pd.DataFrame({"time": [base + timedelta(minutes=i) for i in range(len(rows))],
                         "open": [r[0] for r in rows], "high": [r[1] for r in rows], "low": [r[2] for r in rows],
                         "close": [r[3] for r in rows], "volume": [r[4] for r in rows]})


def test_clip_opening_tick_wicks_clips_a_bad_low_in_the_first_5_minutes_of_a_session():
    warm_rows = [(100.0 + 0.1 * (i % 2), 100.6, 99.6, 100.0, 1000.0) for i in range(20)]   # quiet, true range ~1.0 -> ATR14 ~1.0
    today_rows = [(100.0, 100.6, 99.6, 100.0, 1000.0),      # 09:15 normal
                  (100.0, 100.8, 85.0, 100.2, 1000.0),      # 09:16 bad: low 85.0 is 15 below the body, way past 3x ATR
                  (100.2, 100.9, 99.7, 100.3, 1000.0),       # 09:17 normal
                  (100.3, 101.0, 99.8, 100.4, 1000.0),       # 09:18 normal
                  (100.4, 101.1, 99.9, 100.5, 1000.0)]       # 09:19 normal (last of the first-5 window)
    frame = pd.concat([_minute_frame(TUE, (15, 0), warm_rows), _minute_frame(WED, (9, 15), today_rows)], ignore_index=True)
    out = zb.clip_opening_tick_wicks(frame, "TESTCO")
    bad = out.iloc[20 + 1]   # the 09:16 bar
    assert bad["low"] == bad["open"]   # clipped to the body (open < close here, so body bottom = open)
    assert bad["low"] != 85.0
    # a normal bar in the same window is left untouched
    normal = out.iloc[20]
    assert normal["low"] == 99.6


def test_clip_opening_tick_wicks_leaves_a_bad_wick_outside_the_first_5_minutes_alone():
    warm_rows = [(100.0 + 0.1 * (i % 2), 100.6, 99.6, 100.0, 1000.0) for i in range(20)]
    today_rows = [(100.0, 100.6, 99.6, 100.0, 1000.0) for _ in range(5)] + [(100.0, 100.8, 85.0, 100.2, 1000.0)]   # bad wick at minute 6, outside the window
    frame = pd.concat([_minute_frame(TUE, (15, 0), warm_rows), _minute_frame(WED, (9, 15), today_rows)], ignore_index=True)
    out = zb.clip_opening_tick_wicks(frame, "TESTCO")
    assert out.iloc[-1]["low"] == 85.0   # untouched: only the first opening_tick_bars minutes are checked


def test_realistic_reward_risk_hand_worked_example():
    # bullish zone 495-498, ATR 1.0 -> stop = 495 - 0.1*1 = 494.9; entry (last) 500 -> risk = 5.1.
    # target 510 -> gross reward 10, minus the real round-trip cost per share (dhan NSE intraday, Rs 2L notional).
    from app.services import transaction_costs as tc
    from decimal import Decimal
    cost = float(tc.per_unit_round_trip("long", Decimal("500"), Decimal("510"), tc.get_schedule(), Decimal("200000")))
    expected = round((10 - cost) / 5.1, 1)
    assert zb.realistic_reward_risk({"direction": 1, "lo": 495.0, "hi": 498.0, "atr": 1.0}, 500.0, 510.0, zb.CFG) == expected
    assert 0 < expected < 2.5    # sanity: nowhere near the old geometry-only 1:8.7-style reading


def test_realistic_reward_risk_is_none_when_costs_eat_the_whole_reward():
    # a target only just beyond entry: gross reward is smaller than the round-trip cost on Rs 2L notional.
    assert zb.realistic_reward_risk({"direction": 1, "lo": 495.0, "hi": 498.0, "atr": 1.0}, 500.0, 500.05, zb.CFG) is None


def test_realistic_reward_risk_is_none_with_no_next_level_or_no_atr():
    assert zb.realistic_reward_risk({"direction": 1, "lo": 495.0, "hi": 498.0, "atr": 1.0}, 500.0, None, zb.CFG) is None
    assert zb.realistic_reward_risk({"direction": 1, "lo": 495.0, "hi": 498.0, "atr": 0.0}, 500.0, 510.0, zb.CFG) is None


def test_mark_between_zones_keeps_the_nearer_zone_once_and_drops_the_farther_one():
    live = {"bullish": {"distance_atr": 0.5, "tradeable": True, "tradeable_reasons": []},
            "bearish": {"distance_atr": 0.8, "tradeable": True, "tradeable_reasons": []}}
    zb.mark_between_zones(live)
    assert "bearish" not in live       # the farther zone is dropped entirely - never shown in either column
    assert live["bullish"]["tradeable"] is False and live["bullish"]["tradeable_reasons"] == ["Between zones: skip"]


def test_mark_between_zones_leaves_a_clear_directional_pick_alone():
    live = {"bullish": {"distance_atr": 0.5, "tradeable": True, "tradeable_reasons": []},
            "bearish": {"distance_atr": 3.0, "tradeable": True, "tradeable_reasons": []}}   # bearish zone far away: not "between"
    zb.mark_between_zones(live)
    assert live["bullish"]["tradeable"] is True and live["bearish"]["tradeable"] is True


def test_mark_between_zones_is_a_noop_with_only_one_direction_live():
    live = {"bullish": {"distance_atr": 0.1, "tradeable": True, "tradeable_reasons": []}}
    zb.mark_between_zones(live)   # no bearish key at all - must not raise
    assert live["bullish"]["tradeable"] is True


def test_rank_hides_untradeable_zones_by_default_and_the_toggle_brings_them_back():
    board = {"stocks": {s["symbol"]: s for s in [_stock("A", 1.0, 2), _stock("B", 0.5, 4, tradeable=False)]}}
    assert [s["symbol"] for s in zb.rank(board, "bullish", "all", set())] == ["A"]
    # B2: tradeable is the top-level sort key, so even B's higher checks count doesn't move it ahead of A once shown.
    assert [s["symbol"] for s in zb.rank(board, "bullish", "all", set(), show_untradeable=True)] == ["A", "B"]
    assert zb.untradeable_count(board, "bullish", "all", set()) == 1


def test_rank_orders_by_checks_then_atr_closeness_then_liquidity_and_drops_zones_beyond_the_cap():
    # B2's rule: checks passed (desc) beats distance; distance in ATR (asc) only breaks ties within the same
    # checks count; turnover (desc) only breaks ties within the same checks AND distance.
    board = {"stocks": {s["symbol"]: s for s in [
        _stock("A", 1.0, 2, dist_atr=0.3, adtv=50),
        _stock("B", 0.0, 1, dist_atr=0.1, adtv=50),
        _stock("C", 0.0, 4, dist_atr=2.0, adtv=50),   # fewer checks than nothing beats more checks, even though farther
        _stock("D", 3.5, 5, dist_atr=0.1, adtv=50),   # beyond max_distance_pct: excluded regardless of everything else
        _stock("E", 2.9, 3, dist_atr=0.5, adtv=50, fno=True),
    ]}}
    assert [s["symbol"] for s in zb.rank(board, "bullish", "all", set())] == ["C", "E", "A", "B"]
    assert [s["symbol"] for s in zb.rank(board, "bullish", "fno", set())] == ["E"]
    assert [s["symbol"] for s in zb.rank(board, "bullish", "held", {"A", "D"})] == ["A"]
    assert zb.rank(board, "bearish", "all", set()) == []


def test_rank_checks_beat_distance_even_when_distance_alone_would_say_otherwise():
    # the exact regression from the 9 Dec review: a bearish list put KILITCH (1/5 checks) above OLECTRA (4/5)
    # because the old rule sorted by raw distance_pct first. Checks now dominate regardless of distance.
    board = {"stocks": {s["symbol"]: s for s in [
        _stock("KILITCH", 0.2, 1, direction="bearish", dist_atr=0.1, adtv=20),   # very close, but weak (1/5)
        _stock("OLECTRA", 1.8, 4, direction="bearish", dist_atr=1.2, adtv=20),   # farther, but strong (4/5)
    ]}}
    assert [s["symbol"] for s in zb.rank(board, "bearish", "all", set())] == ["OLECTRA", "KILITCH"]


def test_rank_turnover_only_breaks_a_tie_after_checks_and_distance_are_equal():
    board = {"stocks": {s["symbol"]: s for s in [
        _stock("THIN", 0.5, 3, dist_atr=0.5, adtv=5),
        _stock("LIQUID", 0.5, 3, dist_atr=0.5, adtv=80),
    ]}}
    assert [s["symbol"] for s in zb.rank(board, "bullish", "all", set())] == ["LIQUID", "THIN"]


def test_rank_treats_missing_distance_atr_or_turnover_as_last_never_as_best():
    board = {"stocks": {s["symbol"]: s for s in [
        _stock("KNOWN", 0.5, 3, dist_atr=2.0, adtv=5),
        _stock("UNKNOWN_DIST", 0.5, 3, dist_atr=None, adtv=5),
    ]}}
    assert [s["symbol"] for s in zb.rank(board, "bullish", "all", set())] == ["KNOWN", "UNKNOWN_DIST"]


def test_pulse_counts_stocks_from_the_open_and_names_unclassified_sectors_honestly():
    board = {"stocks": {s["symbol"]: s for s in [_stock("A", 0, 0, change=1.0, sector="Banks"), _stock("B", 0, 0, change=2.0, sector="Banks"), _stock("C", 0, 0, change=0.4, sector="Banks"),
                                                  _stock("D", 0, 0, change=-1.0, sector=None), _stock("E", 0, 0, change=-2.0, sector=None)]}}
    p = zb.pulse(board, "all", set())
    assert (p["up"], p["down"], p["total"]) == (3, 2, 5)
    assert any(x["sector"] == "Unclassified" for x in p["sectors"])
    assert p["leading"]["sector"] == "Banks" and p["lagging"]["sector"] == "Banks"      # "Unclassified" is never named a leader or laggard


# ---- the whole board from stored bars -------------------------------------------------------------

@pytest.fixture
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


def five(o, h, l, c, v):
    """One 5-minute candle as five valid 1-minute rows that aggregate back to exactly (o, h, l, c, v)."""
    return [(o, o, o, o, v / 5), (o, h, o, h, v / 5), (h, h, l, l, v / 5), (l, l, l, l, v / 5), (l, max(l, c), l, c, v / 5)]


def session_rows(day, candles, first_minute=555):
    rows = []
    for k, cdl in enumerate(candles):
        for m, r in enumerate(five(*cdl)):
            ts = datetime.combine(day, time(0, 0), IST) + timedelta(minutes=first_minute + 5 * k + m)
            rows.append((ts.astimezone(timezone.utc), *r))
    return rows


def add_instrument(db, symbol, kind="stock"):
    i = Instrument(id=uuid4(), symbol=symbol, display_name=f"{symbol} Ltd", asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata", is_synthetic=False,
                   relink_required=False, instrument_kind=kind, created_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    db.add(i)
    db.commit()
    return i


def add_bars(db, inst, rows):
    for ts, o, h, l, c, v in rows:
        db.add(MarketBar(id=uuid4(), instrument_id=inst.id, interval="1m", timestamp=ts, open=Decimal(str(o)), high=Decimal(str(h)), low=Decimal(str(l)), close=Decimal(str(c)), volume=Decimal(str(v)),
                         source="dhan", retrieved_at=datetime(2026, 11, 18, 11, tzinfo=timezone.utc), is_synthetic=False))
    db.commit()


def add_daily_bar(db, inst, day, close, volume):
    ts = datetime.combine(day, time(0, 0), IST).astimezone(timezone.utc)
    db.add(MarketBar(id=uuid4(), instrument_id=inst.id, interval="1d", timestamp=ts, open=Decimal(str(close)), high=Decimal(str(close)), low=Decimal(str(close)), close=Decimal(str(close)),
                     volume=Decimal(str(volume)), source="dhan", retrieved_at=datetime(2026, 11, 18, 11, tzinfo=timezone.utc), is_synthetic=False))
    db.commit()


def test_daily_stats_gives_turnover_and_the_previous_close_strictly_before_the_session(engine):
    with Session(engine) as db:
        inst = add_instrument(db, "GOODCO")
        for d, close in [(date(2026, 11, 10), 95.0), (date(2026, 11, 11), 96.0), (date(2026, 11, 12), 97.0), (date(2026, 11, 13), 98.0), (date(2026, 11, 16), 99.0),
                          (date(2026, 11, 17), 100.0), (date(2026, 11, 18), 103.0)]:    # includes WED itself, which must NOT count as "previous"
            add_daily_bar(db, inst, d, close, 200_000.0)
        adtv, prev_close = zb._daily_stats(db, [inst.id], WED)
    assert prev_close[inst.id] == 100.0        # TUE's close, not WED's own
    assert adtv[inst.id] is None                # only 6 bars strictly before WED exist; floor is 10


def today_candles():
    """75 candles: quiet, a red candle at 99-100, a big green impulse, then quiet candles above the zone (a fresh bullish zone)."""
    return quiet(30) + [(100.0, 100.2, 98.8, 99.0, 1000.0), (99.0, 103.2, 98.9, 103.0, 4000.0)] + quiet(43, 103.5)


NOW = datetime.combine(WED, time(16, 30), IST).astimezone(timezone.utc)          # after the close on a trading day


def test_the_board_finds_the_zone_and_hides_stocks_that_fail_the_data_checks_with_a_reason(engine):
    with Session(engine) as db:
        good, behind, thin, fund = (add_instrument(db, "GOODCO"), add_instrument(db, "BEHINDCO"), add_instrument(db, "THINCO"), add_instrument(db, "SOMEETF", kind="fund"))
        tail = session_rows(TUE, quiet(18), first_minute=14 * 60)                              # the previous session's last 18 candles, from 14:00
        add_bars(db, good, tail + session_rows(WED, today_candles()))
        add_bars(db, behind, session_rows(TUE, today_candles()))                                # newest bars are from the previous session
        add_bars(db, thin, tail + session_rows(WED, [(o, h, l, c, 0.0) for o, h, l, c, _ in today_candles()]))   # no volume at all
        add_bars(db, fund, tail + session_rows(WED, today_candles()))                           # a fund is not a stock: never loaded
        b = zb.build_board(db, NOW)
    assert b["state"]["feed"] == "closed" and b["state"]["session_date"] == str(WED)
    assert set(b["stocks"]) == {"GOODCO"}
    reasons = {h["symbol"]: h["reason"] for h in b["hidden"]}
    assert reasons == {"BEHINDCO": "behind", "THINCO": "thin_volume"}
    s = b["stocks"]["GOODCO"]
    assert s["instrument_id"]                                                                   # the page links each stock to its detail view by this id
    z = s["zones"]["bullish"]
    assert (z["lo"], z["hi"], z["status"]) == ("99.00", "100.00", "fresh")
    assert isinstance(s["last"], str) and s["last"] == s["last"].strip() and Decimal(s["last"]) > 0
    assert len(z["checks"]) == 5 and z["passed"] == sum(1 for c in z["checks"] if c["pass"])
    assert z["reward_risk"] is None or z["reward_risk"] > 0                                  # geometry only, never negative or invented
    assert z["next_level"] is None or Decimal(z["next_level"]["price"]) > Decimal(s["last"])
    assert len(s["path"]) == zb.SESSION_SLOTS and s["path"][0] is not None and s["path"][-1] is not None
    assert "bearish" not in s["zones"]
    d = s["_detail"]
    assert len(d["candles"]) == 75 and d["candles"][0]["t"].startswith(str(WED))                # only this session is charted; the previous tail is warm-up
    assert d["zones"][0]["zone_index"] == 30 and d["zones"][0]["impulse_index"] == 31


def test_a_stored_board_is_served_at_once_after_a_restart_and_rebuilt_in_the_background(engine, monkeypatch):
    import json
    import time as _t
    with Session(engine) as db:
        good = add_instrument(db, "GOODCO")
        add_bars(db, good, session_rows(TUE, quiet(18), first_minute=14 * 60) + session_rows(WED, today_candles()))
        built = zb.refresh_now(db, NOW)                                                       # a build is also stored
    zb.clear_cache()                                                                            # a restart / another worker: nothing in memory
    rebuilds = []
    monkeypatch.setattr(zb, "_rebuild", lambda now: rebuilds.append(now))
    monkeypatch.setattr(zb, "build_board", lambda *a, **k: pytest.fail("the request must not build the board"))
    try:
        with Session(engine) as db:
            b = zb.get_board(db)
        assert b == json.loads(json.dumps(built, default=zb._json_default))
        assert b["stocks"]["GOODCO"]["zones"]["bullish"]["lo"] == "99.00"
        _t.sleep(0.05)
        assert len(rebuilds) == 1                                                               # refreshed behind the stored copy
    finally:
        zb.clear_cache()
        zb._cache["building"] = False


def test_nothing_is_invented_when_no_bars_are_stored(engine):
    with Session(engine) as db:
        b = zb.build_board(db, NOW)
    assert b["stocks"] == {} and b["hidden"] == [] and b["state"]["feed"] == "none"


# ---- the API --------------------------------------------------------------------------------------

@pytest.fixture
def client(engine):
    def override():
        with Session(engine) as s:
            yield s
    app.dependency_overrides[get_db] = override
    zb.clear_cache()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    zb.clear_cache()


def login(client, engine, email="zone-owner@example.com"):
    creds = {"email": email, "password": "correct-horse-battery"}
    assert client.post("/api/v1/auth/register", json=creds).status_code == 202
    assert client.post("/api/v1/auth/login", json=creds).status_code == 200
    with Session(engine) as db:
        db.scalar(select(User).where(User.email == email)).email_verified = True
        db.commit()


def test_the_routes_need_a_verified_session_and_only_read(client, engine):
    assert client.get("/api/v1/zone-board").status_code in (401, 403)
    assert client.get("/api/v1/zone-board/stocks/GOODCO").status_code in (401, 403)
    assert client.get("/api/v1/zone-board/stocks/GOODCO/book").status_code in (401, 403)
    login(client, engine)
    assert client.post("/api/v1/zone-board").status_code == 405                       # no mutation on this resource
    r = client.get("/api/v1/zone-board")
    assert r.status_code == 200
    body = r.json()
    assert "Decision support, not investment advice" in body["label"]
    assert body["bullish"] == [] and body["bearish"] == [] and body["universe"]["counts"] == {"all": 0, "fno": 0, "held": 0}
    assert body["state"]["feed"] in ("none", "closed", "live", "behind")
    assert client.get("/api/v1/zone-board?universe=nope").status_code == 422
    missing = client.get("/api/v1/zone-board/stocks/NOPE")
    assert missing.status_code == 404 and "not on the zone board" in missing.json()["detail"]
    assert client.get("/api/v1/zone-board/stocks/NOPE/book").json() == {"label": zb.DISCLAIMER, "symbol": "NOPE", "depth": None, "live": None}   # nothing received: empty, never zero


def _full_stock(sym, passed, dist_atr=1.0):
    """A stock dict with every field _card() reads, for the paging test (no DB rows needed)."""
    return {"symbol": sym, "instrument_id": sym, "name": sym, "sector": None, "fno": False, "last": "100.00", "change_pct": 0.0, "vwap": "100.00", "path": [],
            "zones": {"bullish": {"distance_pct": 0.1, "passed": passed, "tradeable": True, "distance_atr": dist_atr, "adtv_crore": 50.0}}}


def test_b3_paging_top_20_of_n_and_show_next_20(monkeypatch, client, engine):
    # 25 stocks, strictly ordered 1..25 by checks passed so the rank order is unambiguous.
    board = {"built_at": "2026-12-10T10:00:00+00:00", "state": {"feed": "closed", "session_date": "2026-12-10", "market_open": False, "note": "x"},
             "params": zb._params(zb.CFG), "stocks": {f"S{i:02d}": _full_stock(f"S{i:02d}", passed=25 - i) for i in range(1, 26)}, "hidden": []}
    monkeypatch.setattr(zb, "get_board", lambda db, now=None: board)
    login(client, engine)
    page1 = client.get("/api/v1/zone-board").json()
    assert page1["bullish_total"] == 25 and len(page1["bullish"]) == zb.CFG.top_n == 20
    assert page1["bullish_offset"] == 0
    assert [c["symbol"] for c in page1["bullish"]] == [f"S{i:02d}" for i in range(1, 21)]      # strongest 20 first

    page2 = client.get(f"/api/v1/zone-board?bullish_offset={zb.CFG.top_n}").json()
    assert page2["bullish_total"] == 25            # total is the TRUE count, unaffected by offset
    assert len(page2["bullish"]) == 5               # only 5 remain beyond the first 20
    assert [c["symbol"] for c in page2["bullish"]] == [f"S{i:02d}" for i in range(21, 26)]
    assert page2["bullish_offset"] == 20


# ---- delivery % and futures open interest (test data only) ----
def _oi_rows(db, symbol, series):
    import uuid
    from app.models.derivatives import DerivativeContract, FuturesCandle1d
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    cid = uuid.uuid4()
    db.add(DerivativeContract(id=cid, exchange="NSE", segment="NSE_FNO", master_segment="D", instrument_type="FUTSTK", security_id=f"S{symbol}", underlying_symbol=symbol, trading_symbol=f"{symbol}-DEC",
                              expiry=date(2026, 12, 29), status="active", valid_from=now, first_seen_at=now, last_seen_at=now, spec_hash="x", master_version="t", ingested_at=now))
    for day, oi in series:
        db.add(FuturesCandle1d(exchange="NSE", segment="NSE_FNO", security_id=f"S{symbol}", series_kind="provider_rolled", expiry_code=0, day=day, open=1, high=1, low=1, close=1, volume=1,
                               open_interest=oi, retrieved_at=now))


def test_delivery_and_open_interest_are_current_only_for_the_board_session_and_never_invented(engine):
    from app.models.delivery import DeliveryPercentage
    from app.services import zone_context as zc
    s1, s0, s2 = date(2026, 12, 2), date(2026, 12, 1), date(2026, 11, 30)
    with Session(engine) as db:
        for i, p in enumerate(["40", "50", "60", "50"]):
            db.add(DeliveryPercentage(symbol="GOODCO", session_date=date(2026, 11, 26) + timedelta(days=i), series="EQ", deliv_per=Decimal(p)))
        db.add(DeliveryPercentage(symbol="GOODCO", session_date=s1, series="EQ", deliv_per=Decimal("72.34")))
        db.add(DeliveryPercentage(symbol="OLDCO", session_date=s0, series="EQ", deliv_per=Decimal("30")))
        _oi_rows(db, "GOODCO", [(s0, 1000), (s1, 1100)])
        _oi_rows(db, "ROLLCO", [(s0, 1000), (s1, 300)])
        _oi_rows(db, "STALECO", [(s2, 500)])
        db.commit()
        d = zc.delivery(db, ["GOODCO", "OLDCO", "NONE"], s1)
        assert d["GOODCO"] == {"pct": "72.3", "day": "2026-12-02", "current": True, "prior_avg": "50.0", "prior_n": 4}
        assert d["OLDCO"]["current"] is False and d["OLDCO"]["prior_avg"] is None                  # one stored session: no average claimed
        assert "NONE" not in d                                                                       # unknown is absent, never zero
        o = zc.open_interest(db, ["GOODCO", "ROLLCO", "STALECO", "NONE"], s1)
        assert o["GOODCO"]["change_pct"] == 10.0 and o["GOODCO"]["current"] is True
        assert o["ROLLCO"]["change_pct"] is None and "roll" in o["ROLLCO"]["note"]
        assert o["STALECO"]["current"] is False and o["STALECO"]["day"] == "2026-11-30"
        assert "NONE" not in o
        assert zc.delivery(db, ["GOODCO"], None) == {}


# ---- live refresh (test data only; no network) ----
def test_live_refresh_runs_only_in_session_and_asks_for_a_short_overlap():
    from app import zone_live_refresh as zl
    ist = zl.IST
    at = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=ist).astimezone(timezone.utc)   # noqa: E731
    assert zl.in_session(at(3, 9, 16)) and zl.in_session(at(3, 15, 36))                       # Thu 3 Dec
    assert not zl.in_session(at(3, 9, 14)) and not zl.in_session(at(3, 15, 37))
    assert not zl.in_session(at(5, 11, 0)) and not zl.in_session(at(6, 11, 0))                # Sat / Sun
    s, e = zl.window(at(3, 11, 0), first_of_day=False)
    assert e == at(3, 11, 0) and s == at(3, 10, 48)                                           # 12 minutes back
    s, _ = zl.window(at(3, 9, 20), first_of_day=False)
    assert s == at(3, 9, 15)                                                                  # never before the open
    s, _ = zl.window(at(3, 14, 0), first_of_day=True)
    assert s == at(3, 9, 15)                                                                  # the first pass of a day starts at the open
    parts = zl._chunk(list(range(10)), 4)
    assert sorted(x for p in parts for x in p) == list(range(10)) and len(parts) == 4


# ---- market strength board (order-block.com-style leaderboard, test data only) ----

def add_daily_ohlc(db, inst, day, high, low, close):
    ts = datetime.combine(day, time(0, 0), IST).astimezone(timezone.utc)
    db.add(MarketBar(id=uuid4(), instrument_id=inst.id, interval="1d", timestamp=ts, open=Decimal(str(close)), high=Decimal(str(high)), low=Decimal(str(low)), close=Decimal(str(close)),
                     volume=Decimal("200000"), source="dhan", retrieved_at=datetime(2026, 11, 18, 11, tzinfo=timezone.utc), is_synthetic=False))
    db.commit()


def test_daily_atr_pct_is_none_below_15_bars_and_a_known_ratio_above_it(engine):
    with Session(engine) as db:
        thin, full = add_instrument(db, "THINHIST"), add_instrument(db, "FULLHIST")
        for i in range(10):  # fewer than 15 - unknown, never treated as zero volatility
            add_daily_ohlc(db, thin, date(2026, 10, 1) + timedelta(days=i), 101.0, 99.0, 100.0)
        for i in range(16):  # true range is a constant 2.0 every day -> ATR(14) = 2.0 exactly
            add_daily_ohlc(db, full, date(2026, 10, 1) + timedelta(days=i), 101.0, 99.0, 100.0)
        out = zb._daily_atr_pct(db, [thin.id, full.id], now=datetime(2026, 10, 20, tzinfo=timezone.utc))
    assert out[thin.id] is None
    assert out[full.id] == pytest.approx(2.0, abs=0.01)   # 2.0 / 100.0 close * 100


def test_strength_board_splits_bullish_bearish_flags_live_zones_and_leaves_thin_history_unscored(engine):
    with Session(engine) as db:
        up, down, thin = add_instrument(db, "UPCO"), add_instrument(db, "DOWNCO"), add_instrument(db, "THINCO")
        for inst in (up, down, thin):
            for i in range(16):
                add_daily_ohlc(db, inst, date(2026, 10, 1) + timedelta(days=i), 102.0, 98.0, 100.0)  # ATR(14) = 4.0 -> 4% of close
        board = {"stocks": {
            "UPCO": {"symbol": "UPCO", "instrument_id": str(up.id), "sector": "Banks", "fno": False, "change_pct": 8.0, "zones": {"bullish": {}}},
            "DOWNCO": {"symbol": "DOWNCO", "instrument_id": str(down.id), "sector": "Banks", "fno": False, "change_pct": -4.0, "zones": {}},
            "THINCO": {"symbol": "THINCO", "instrument_id": str(thin.id), "sector": "IT", "fno": False, "change_pct": 1.0, "zones": {}},
        }}
        thin_bars = db.query(MarketBar).filter(MarketBar.instrument_id == thin.id).all()
        for row in thin_bars[5:]:   # cut THINCO down to under 15 daily bars -> ATR unknown -> unscored, not zero
            db.delete(row)
        db.commit()
        out = zb.strength_board(db, board, "all", set(), now=datetime(2026, 10, 20, tzinfo=timezone.utc))
    assert out["unscored"] == 1
    assert [r["symbol"] for r in out["bullish"]] == ["UPCO"]
    assert out["bullish"][0]["strength"] == pytest.approx(2.0, abs=0.01)   # 8% move / 4% ATR
    assert out["bullish"][0]["has_live_zone"] is True
    assert [r["symbol"] for r in out["bearish"]] == ["DOWNCO"]
    assert out["bearish"][0]["has_live_zone"] is False
    assert "not a return forecast" in out["methodology"]


def test_live_refresh_pass_takes_zoned_stocks_every_time_and_the_rest_in_turn(monkeypatch):
    from app import zone_live_refresh as zl
    monkeypatch.setattr(zl, "TOP_N", 2)
    monkeypatch.setattr(zl, "TAIL_PER_PASS", 2)
    z = {"distance_pct": 0.5, "tradeable": True, "passed": 4, "distance_atr": 0.2, "adtv_crore": 10.0}
    stocks = {s: {"symbol": s, "fno": False, "change_pct": 0.0, "zones": {"bullish": z} if s in ("A", "B", "C") else {}} for s in ("A", "B", "C", "D", "E")}
    board = {"stocks": stocks, "hidden": [{"symbol": "H", "reason": "stale", "detail": ""}]}
    top, tail, nxt = zl.plan_pass(board, False, 0)
    assert top == ["A", "B"] and tail == ["C", "D"] and nxt == 2                                # C has a zone but is past TOP_N: it waits its turn with the rest
    _, tail2, nxt2 = zl.plan_pass(board, False, nxt)
    _, tail3, _ = zl.plan_pass(board, False, nxt2)
    assert tail2 == ["E", "H"] and tail3 == ["C", "D"]                                          # hidden stocks are visited too; the turn wraps round
    top, tail, nxt = zl.plan_pass(board, True, 3)
    assert top == ["A", "B"] and tail == ["H", "C"] and nxt == 1                               # the first pass (also after a restart) keeps the usual slice: no sweep of every stock
    monkeypatch.setattr(zl, "TOP_N", 4)
    top, tail, nxt = zl.plan_pass(board, False, 0)
    assert top == ["A", "B", "C"] and tail == ["D", "E", "H"] and nxt == 0                     # one live zone fewer than TOP_N leaves room for one more of the rest


def test_one_row_per_stock_when_the_table_holds_duplicates(engine):
    from app.models import InstrumentProviderIdentifier
    with Session(engine) as db:
        real = add_instrument(db, "SBIN")
        extra = Instrument(id=uuid4(), symbol="SBIN", display_name="SBIN Ltd", asset_class="equity", venue="XNSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                           is_synthetic=False, relink_required=False, instrument_kind="stock", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        other = Instrument(id=uuid4(), symbol="BEL", display_name="BEL Ltd", asset_class="equity", venue="BSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                           is_synthetic=False, relink_required=False, instrument_kind="stock", created_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        db.add_all([extra, other])
        db.add(InstrumentProviderIdentifier(instrument_id=real.id, provider="dhan", provider_instrument_id="3045|NSE_EQ", provider_symbol="SBIN", is_verified=True,
                                            last_seen_at=datetime(2026, 12, 15, tzinfo=timezone.utc)))
        db.commit()
        got = zb.stock_ids(db, ["sbin", "BEL", "NONE"])
        assert got == {"SBIN": real.id, "BEL": other.id}                                        # the Dhan-mapped row wins over a duplicate; an unknown symbol is left out
        from app.services import zone_chart
        assert zone_chart._instrument_id(db, "SBIN") == real.id
        from app import zone_live_refresh as zl
        board = {"stocks": {"BEL": {"instrument_id": str(other.id)}}, "hidden": []}
        assert zl._ids(db, ["BEL", "SBIN", "SBIN"], board) == [other.id, real.id, real.id]


def test_bid_ask_context_reads_the_latest_quote_and_dates_an_old_one(engine):
    from app.models.quote_depth import QuoteDepth
    from app.services import zone_context as zc
    at = datetime(2026, 11, 18, 6, 0, tzinfo=timezone.utc)
    with Session(engine) as db:
        a, b = add_instrument(db, "BOOKCO"), add_instrument(db, "ONESIDE")
        db.add(QuoteDepth(instrument_id=a.id, captured_at=at, bid=Decimal("100.10"), bid_qty=50, ask=Decimal("100.30"), ask_qty=20, total_buy_qty=3000, total_sell_qty=1000))
        db.add(QuoteDepth(instrument_id=b.id, captured_at=at - timedelta(minutes=30), bid=None, bid_qty=None, ask=Decimal("50"), ask_qty=5, total_buy_qty=None, total_sell_qty=700))
        db.commit()
        d = zc.depth(db, ["BOOKCO", "ONESIDE", "NONE"], now=at + timedelta(minutes=2))
    assert d["BOOKCO"]["bid"] == "100.10" and d["BOOKCO"]["ask_qty"] == 20 and d["BOOKCO"]["buy_share"] == 0.75 and d["BOOKCO"]["current"] is True
    assert d["BOOKCO"]["spread_pct"] == pytest.approx(0.2, abs=0.001)
    assert d["ONESIDE"]["bid"] is None and d["ONESIDE"]["spread_pct"] is None and d["ONESIDE"]["buy_share"] is None and d["ONESIDE"]["current"] is False
    assert "NONE" not in d                                                                       # nothing captured: absent, never zero


def test_dhan_depth_batch_keeps_the_best_live_side_and_leaves_an_empty_side_unknown(monkeypatch):
    from app import broker_adapters as ba
    sent = {}

    def fake_request(method, url, **kw):
        sent.update(kw["json"])
        return {"status": "success", "data": {"NSE_EQ": {"11": {"buy_quantity": 900, "sell_quantity": 300, "last_trade_time": "18/11/2026 11:30:00",
                                                                "depth": {"buy": [{"price": 0, "quantity": 0}, {"price": 99.5, "quantity": 40}], "sell": [{"price": 99.7, "quantity": 15}]}},
                                                         "12": {"buy_quantity": 0, "sell_quantity": 0, "depth": {"buy": [], "sell": []}}}}}
    monkeypatch.setattr(ba, "_request", fake_request)
    monkeypatch.setattr(ba, "_wait_for_dhan_market_data", lambda: None)
    monkeypatch.setattr(ba.DhanAdapter, "_check_market_data_payload", lambda self, payload: None)
    got = ba.DhanAdapter().get_market_depth_batch("tok", {"client_id": "c"}, {"NSE_EQ": ["11", "12", "x"], "MCX_COMM": ["5"]})
    assert sent == {"NSE_EQ": [11, 12]}                                                          # equities only, digits only
    one = got[("NSE_EQ", "11")]
    assert (one["bid"], one["bid_qty"], one["ask"], one["ask_qty"]) == (Decimal("99.5"), 40, Decimal("99.7"), 15)   # a zero-price level is skipped, not read as a bid
    assert one["total_buy_qty"] == 900 and one["last_trade_at"] == datetime(2026, 11, 18, 6, 0, tzinfo=timezone.utc)
    two = got[("NSE_EQ", "12")]
    assert two["bid"] is None and two["ask"] is None and two["last_trade_at"] is None


def test_dhan_ticker_wins_over_another_security_whose_name_reads_the_same(monkeypatch):
    from app.broker_adapters import DhanAdapter
    monkeypatch.setattr(DhanAdapter, "_equity_index_cache", None)
    eq = {"EXCH_ID": "NSE", "SEGMENT": "E", "INSTRUMENT": "EQUITY", "SERIES": "EQ"}
    rows = [{**eq, "SECURITY_ID": "2885", "UNDERLYING_SYMBOL": "RELIANCE", "SYMBOL_NAME": "RELIANCE INDUSTRIES"},
            {**eq, "SECURITY_ID": "7777", "UNDERLYING_SYMBOL": "RELIANCEX", "SYMBOL_NAME": "RELIANCE"}]
    monkeypatch.setattr(DhanAdapter, "_scrip_master", classmethod(lambda _cls: rows))
    assert DhanAdapter().find_verified_equity_mapping("RELIANCE", "NSE") == ("2885", "NSE_EQ")
    assert DhanAdapter().find_verified_equity_mapping("RELIANCE INDUSTRIES", "NSE") == ("2885", "NSE_EQ")   # a name nobody else uses still resolves


def _full_packet(sid: int, ltp: float, *, seg: int = 1, ltt: int = 1_797_330_605, vol: int = 1_234_567, sell: int = 50_000, buy: int = 70_000,
                 ohlc=(100.0, 99.5, 103.5, 99.0), levels=((101, 102.30, 102.35, 202, 7, 9),)) -> bytes:
    """A Dhan v2 Full packet (code 8, 162 bytes). levels: (bid qty, bid, ask, ask qty, bid orders, ask orders), best first; missing levels are empty."""
    import struct
    pkt = bytearray(162)
    struct.pack_into("<BHBi", pkt, 0, 8, 162, seg, sid)
    struct.pack_into("<fhifiii", pkt, 8, ltp, 25, ltt, 101.2, vol, sell, buy)
    struct.pack_into("<ffff", pkt, 46, *ohlc)
    for i, (bq, bp, ap, aq, bo, ao) in enumerate(levels):
        struct.pack_into("<iihhff", pkt, 62 + 20 * i, bq, aq, bo, ao, bp, ap)
    return bytes(pkt)


def test_full_packet_decodes_price_volume_and_five_level_book(monkeypatch):
    from app.broker_adapters import BrokerAdapterError, BrokerFeedDisconnected, DhanAdapter
    monkeypatch.setattr(DhanAdapter, "price_tick_for", staticmethod(lambda seg, sid: Decimal("0.05")))
    owners = {("NSE_EQ", "11111"): "iid-1", ("BSE_EQ", "500"): "iid-2"}
    frame = (_full_packet(11111, 102.35, levels=((101, 102.30, 102.35, 202, 7, 9), (300, 102.25, 102.40, 150, 12, 4)))
             + _full_packet(500, 0.0, seg=4)                                         # not traded yet: no quote, never a zero
             + _full_packet(99999, 50.0))                                             # not subscribed: ignored
    bars, kept, unknown = DhanAdapter.decode_market_feed_frame(frame, owners)
    assert unknown == 0 and [i for i, _ in bars] == ["iid-1"]
    q = bars[0][1]
    assert q.close == Decimal("102.35") and q.volume == 1234567 and q.open == Decimal("100.00") and q.high == Decimal("103.50")
    assert q.timestamp.tzinfo is not None
    assert [(i, code) for i, code, _ in kept] == [("iid-1", 8)]
    d = kept[0][2]
    assert d["total_buy_qty"] == 70000 and d["total_sell_qty"] == 50000
    assert d["levels"][0] == {"bid": "102.30", "bid_qty": 101, "bid_orders": 7, "ask": "102.35", "ask_qty": 202, "ask_orders": 9}
    assert d["levels"][1]["bid"] == "102.25" and d["levels"][1]["ask_qty"] == 150
    assert d["levels"][4] == {"bid": None, "bid_qty": None, "bid_orders": None, "ask": None, "ask_qty": None, "ask_orders": None}   # empty level stays empty, not zero
    with pytest.raises(BrokerFeedDisconnected, match="805"):
        DhanAdapter.decode_market_feed_frame(bytes([50, 10, 0, 0, 0, 0, 0, 0]) + (805).to_bytes(2, "little"), owners)   # Dhan's reason code is kept for the log
    with pytest.raises(BrokerAdapterError):
        DhanAdapter.decode_market_feed_frame(bytes([8, 200, 0, 1]), owners)


class _FakeHub:
    """Stands in for DhanLiveFeedHub: records join/update/leave and hands back a queue already holding the messages the shared socket would publish."""

    def __init__(self, messages):
        self.messages, self.calls = messages, []

    async def join(self, feed, group_id, subs, token, tokens, **kw):
        import asyncio
        self.calls.append(("join", feed, group_id, dict(subs), kw))
        queue = asyncio.Queue()
        for m in self.messages:
            queue.put_nowait(m)
        return queue

    async def update(self, feed, group_id, subs):
        self.calls.append(("update", feed, group_id, dict(subs)))

    async def leave(self, feed, group_id, reason=""):
        self.calls.append(("leave", feed, group_id))


def test_live_feed_joins_the_shared_socket_and_stores_price_and_book_every_flush(engine, monkeypatch):
    import asyncio
    from app import db as app_db
    from app import zone_feed as zf
    from app.broker_adapters import DhanAdapter
    from app.services import zone_context as zc
    monkeypatch.setattr(DhanAdapter, "price_tick_for", staticmethod(lambda seg, sid: Decimal("0.05")))
    with Session(engine) as db:
        inst = add_instrument(db, "LIVECO")
        iid = str(inst.id)
    bars, kept, _ = DhanAdapter.decode_market_feed_frame(_full_packet(11111, 102.35), {("NSE_EQ", "11111"): iid})
    hub = _FakeHub([{"type": "tick", "instrument_id": iid, "bar": bars[0][1]}, {"type": "depth", "instrument_id": iid, "depth": kept[0][2]}])
    calls = {"n": 0}

    def in_session(now):
        calls["n"] += 1
        return calls["n"] < 4

    monkeypatch.setattr(app_db, "engine", engine)
    monkeypatch.setattr(zf, "_hub", lambda: hub)
    monkeypatch.setattr(zf, "_dhan", lambda db: (object(), "token", {"client_id": "c"}))
    monkeypatch.setattr(zf, "subscriptions", lambda db: {iid: ("NSE_EQ", "11111")})
    monkeypatch.setattr(zf, "FLUSH_SECONDS", 0.01)
    monkeypatch.setattr(zf, "END_CHECK_SECONDS", 0.05)
    monkeypatch.setattr("app.zone_live_refresh.in_session", in_session)
    stats = asyncio.run(zf.run_session())
    join = hub.calls[0]
    assert join[:4] == ("join", "ticker", zf.GROUP_ID, {iid: ("NSE_EQ", "11111")})          # Market watch's socket, not a second connection
    assert join[4]["full"] is True and join[4]["yielding"] is True
    assert hub.calls[-1] == ("leave", "ticker", zf.GROUP_ID)
    assert stats["ticks"] == 1 and stats["books"] == 1 and stats["stored"] == 1 and stats["crossed_books"] == 0
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        got = zc.live(db, ["liveco"], now=now)["LIVECO"]
        assert got["last_price"] == "102.35" and got["day_volume"] == 1234567 and got["day_high"] == "103.50" and got["current"] is True
        assert zc.live(db, ["LIVECO"], now=now + timedelta(minutes=5))["LIVECO"]["current"] is False      # an old packet is shown dated, never as live
        d = zc.depth(db, ["LIVECO"], now=now)["LIVECO"]
        assert d["bid"] == "102.30" and d["ask"] == "102.35" and d["bid_qty"] == 101 and d["total_buy_qty"] == 70000 and d["source"] == "live feed"
        assert len(d["levels"]) == 5 and d["levels"][0]["ask_orders"] == 9
        assert zc.attach(db, ["LIVECO"], None, set())["LIVECO"]["live"]["last_price"] == "102.35"
        assert zf.feed_current(db, now) is True and zf.feed_current(db, now + timedelta(minutes=2)) is False   # the 2-minute quote request is skipped only while the feed writes
        # a second flush replaces the row in place (upsert), it never adds one
        newer, _, _ = DhanAdapter.decode_market_feed_frame(_full_packet(11111, 102.40), {("NSE_EQ", "11111"): iid})
        zf.store(db, dict(newer), {}, now + timedelta(seconds=1))
        assert zc.live(db, ["LIVECO"], now=now)["LIVECO"]["last_price"] == "102.40"


def test_live_feed_ends_its_session_when_the_shared_socket_moves_to_another_login(engine, monkeypatch):
    import asyncio
    from app import db as app_db
    from app import zone_feed as zf
    hub = _FakeHub([{"type": "error", "message": "The shared Dhan feed moved to another login."}])
    monkeypatch.setattr(app_db, "engine", engine)
    monkeypatch.setattr(zf, "_hub", lambda: hub)
    monkeypatch.setattr(zf, "_dhan", lambda db: (object(), "token", {"client_id": "c"}))
    monkeypatch.setattr(zf, "subscriptions", lambda db: {"00000000-0000-0000-0000-000000000001": ("NSE_EQ", "1")})
    monkeypatch.setattr("app.zone_live_refresh.in_session", lambda now: True)
    with pytest.raises(zf.FeedStopped, match="another login"):
        asyncio.run(zf.run_session())                       # the loop logs it and retries a minute later
    assert hub.calls[-1] == ("leave", "ticker", zf.GROUP_ID)


def test_shared_hub_sends_book_only_to_full_groups_and_a_background_group_gives_way(monkeypatch):
    import asyncio
    from app.api.market_data import DhanLiveFeedHub
    from app.broker_adapters import BrokerAdapterError

    async def run():
        hub = DhanLiveFeedHub()
        started = []

        async def fake_run_feed(feed, token, tokens, initial, updates):
            started.append((token, dict(initial)))
            await asyncio.sleep(3600)

        monkeypatch.setattr(hub, "_run_feed", fake_run_feed)
        monkeypatch.setattr(hub, "_open_feed_gaps", lambda *a: None)
        zq = await hub.join("ticker", "zone", {"a": ("NSE_EQ", "1"), "b": ("NSE_EQ", "2")}, "t1", {"client_id": "c"}, full=True, yielding=True)
        mq = await hub.join("ticker", "browser", {"b": ("NSE_EQ", "2"), "c": ("NSE_EQ", "3")}, "t1", {"client_id": "c"})
        await asyncio.sleep(0)
        assert len(started) == 1                                                 # one upstream socket for both
        assert hub._full_ids("ticker") == {"a", "b"}                             # zone stocks in Full mode, Market watch's own stay in Quote mode
        hub._publish("ticker", {"type": "depth", "instrument_id": "b", "depth": {}}, "b", full_only=True)
        hub._publish("ticker", {"type": "tick", "instrument_id": "b"}, "b")
        assert [zq.get_nowait()["type"] for _ in range(zq.qsize())] == ["depth", "tick"]
        assert [mq.get_nowait()["type"] for _ in range(mq.qsize())] == ["tick"]
        with pytest.raises(BrokerAdapterError):                                   # a browser group with another login is still refused
            await hub.join("ticker", "other", {"d": ("NSE_EQ", "4")}, "t2", {"client_id": "x"})
        await hub.leave("ticker", "browser")
        # only the background group holds the socket now: a browser with another login takes it over and the zone board is told to stop
        nq = await hub.join("ticker", "browser2", {"d": ("NSE_EQ", "4")}, "t2", {"client_id": "x"})
        await asyncio.sleep(0)
        assert zq.get_nowait()["type"] == "error" and hub._full_ids("ticker") == set()
        assert started[-1] == ("t2", {"d": ("NSE_EQ", "4")})
        await hub.leave("ticker", "zone")                                        # already gone: no error
        await hub.leave("ticker", "browser2")

    asyncio.run(run())


def test_live_feed_subscribes_one_mapped_row_per_board_stock(engine, monkeypatch):
    from app.models import InstrumentProviderIdentifier
    from app import zone_feed as zf
    with Session(engine) as db:
        a, b = add_instrument(db, "AAA"), add_instrument(db, "BBB")
        db.add(InstrumentProviderIdentifier(instrument_id=a.id, provider="dhan", provider_instrument_id="101|NSE_EQ", provider_symbol="AAA", is_verified=True,
                                            last_seen_at=datetime(2026, 12, 15, tzinfo=timezone.utc)))
        db.add(InstrumentProviderIdentifier(instrument_id=b.id, provider="dhan", provider_instrument_id="bad", provider_symbol="BBB", is_verified=True,
                                            last_seen_at=datetime(2026, 12, 15, tzinfo=timezone.utc)))
        db.commit()
        monkeypatch.setattr(zb, "get_board", lambda db: {"stocks": {"AAA": {"instrument_id": str(a.id)}}, "hidden": [{"symbol": "BBB"}]})
        assert zf.subscriptions(db) == {str(a.id): ("NSE_EQ", "101")}                     # a mapping that is not "security id|segment" is skipped


def test_zone_feed_is_on_by_default_on_the_shared_socket():
    from app.config import Settings
    assert Settings.model_fields["zone_feed_enabled"].default is True       # safe on: it shares Market watch's socket instead of opening a second one
