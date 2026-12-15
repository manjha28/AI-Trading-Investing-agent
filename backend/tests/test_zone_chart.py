"""Zone chart data, option walls and the eight-signal radar. TEST DATA ONLY: hand-made bars and chain rows in an in-memory database; nothing here flows into a runtime path."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import numpy as np
import pytest
from sqlalchemy.orm import Session

from app.models import OptionContract, OptionQuote
from app.models.derivatives import OptionChainSnapshot
from app.services import zone_board as zb
from app.services import zone_chart as zch
from tests.test_zone_board import IST, NOW, TUE, WED, add_bars, add_instrument, client, engine, login, quiet, session_rows, today_candles  # noqa: F401  (fixtures)


def test_session_vwap_restarts_each_day_and_anchored_vwap_starts_at_its_anchor():
    days = [TUE, TUE, WED, WED]
    h = np.array([11.0, 13.0, 21.0, 23.0]); l = np.array([9.0, 11.0, 19.0, 21.0]); c = np.array([10.0, 12.0, 20.0, 22.0]); v = np.array([1.0, 1.0, 1.0, 3.0])
    vw = zch.session_vwap(days, h, l, c, v)
    assert vw[0] == pytest.approx(10.0) and vw[1] == pytest.approx(11.0)
    assert vw[2] == pytest.approx(20.0) and vw[3] == pytest.approx((20 + 22 * 3) / 4)        # restarted on WED
    av = zch.anchored_vwap(h, l, c, v, 2)
    assert av[:2] == [None, None] and av[2] == pytest.approx(20.0)


def test_build_up_uses_price_and_oi_change_and_stays_unknown_without_oi_or_on_a_roll_jump():
    close = np.array([100.0, 101.0, 100.0, 99.0, 100.0, 101.0, 102.0])
    oi = [1000.0, 1100.0, 1050.0, 1200.0, 1100.0, None, 3000.0]
    assert zch.build_up(close, oi) == [None, "LB", "LU", "SB", "SC", None, None]


def test_max_pain_is_the_strike_where_option_buyers_are_paid_least():
    strikes = [90.0, 100.0, 110.0]
    assert zch.max_pain(strikes, [100, 50, 0], [0, 50, 100]) == 1                               # pain 2500 / 2000 / 2500
    assert zch.max_pain([], [], []) is None


def test_rsi_is_none_until_fifteen_closes_and_high_on_a_steady_rise():
    assert zch.rsi_wilder(np.arange(10, dtype=float)) is None
    assert zch.rsi_wilder(np.arange(30, dtype=float)) == 100.0


def test_chart_aggregates_completed_candles_by_size_with_vwap_and_an_anchor_on_the_zone_candle(engine):
    with Session(engine) as db:
        good = add_instrument(db, "GOODCO")
        add_bars(db, good, session_rows(TUE, quiet(75)) + session_rows(WED, today_candles()))
        b = zb.build_board(db, NOW)
        zt = b["stocks"]["GOODCO"]["zones"]["bullish"]["zone_time"]
        five = zch.chart(db, "GOODCO", "5m", "bullish", zt, NOW)
        fifteen = zch.chart(db, "GOODCO", "15m", "bullish", zt, NOW)
        hour = zch.chart(db, "GOODCO", "1h", "bullish", zt, NOW)
        none = zch.chart(db, "NOPE", "5m", "bullish", None, NOW)
    assert len(five["candles"]) == 150 and five["candles"][-1]["t"].startswith(str(WED))
    assert len(fifteen["candles"]) == 50 and len(hour["candles"]) == 14                       # 7 hourly candles a session, the last one truncated at 15:30
    assert five["anchor"] == {"index": 75 + 30, "rule": "From the order block candle"}
    assert five["anchored_vwap"][104] is None and five["anchored_vwap"][105] is not None
    assert all(isinstance(x["c"], str) for x in five["candles"]) and five["vwap"][75] is not None
    assert five["build_up"] == [None] * 150 and "No near-month stock future" in five["build_up_note"]   # nothing stored, nothing invented
    assert none["candles"] == [] and none["note"]


def _chain(db, captured, spot="103.00"):
    snap = OptionChainSnapshot(id=uuid4(), exchange="NSE", underlying_symbol="GOODCO", underlying_security_id="1", underlying_segment="NSE_EQ", expiry=date(2026, 11, 26),
                               underlying_price=Decimal(spot), captured_at=captured, strikes=5, quotes_stored=10)
    db.add(snap)
    db.flush()
    oi = {95: (100, 900), 100: (300, 2500), 105: (1800, 400), 110: (2600, 100), 115: (700, 50)}
    for k, (call, put) in oi.items():
        for t, val in (("CE", call), ("PE", put)):
            c = OptionContract(id=uuid4(), underlying="GOODCO", trading_symbol=f"GOODCO{k}{t}", expiry=datetime(2026, 11, 26, 10, tzinfo=timezone.utc), strike=Decimal(k), option_type=t,
                               valid_from=datetime(2026, 11, 1, tzinfo=timezone.utc), source="test", master_version="t", ingested_at=captured, security_id=f"{k}{t}")
            db.add(c)
            db.flush()
            db.add(OptionQuote(id=uuid4(), contract_id=c.id, quote_time=captured, ingested_at=captured, open_interest=val, previous_open_interest=val - 50, source="dhan_optionchain",
                               snapshot_id=snap.id))
    db.commit()


def test_option_walls_pick_the_biggest_oi_each_side_and_mark_an_old_chain_stale(engine):
    with Session(engine) as db:
        _chain(db, NOW - timedelta(minutes=5))
        fresh = zch.option_walls(db, "GOODCO", 103.0, market_open=True, now=NOW)
        stale = zch.option_walls(db, "GOODCO", 103.0, market_open=True, now=NOW + timedelta(minutes=30))
        none = zch.option_walls(db, "OTHER", 50.0, market_open=True, now=NOW)
    assert fresh["available"] and not fresh["stale"]
    assert (fresh["call_wall"], fresh["put_wall"]) == ("110", "100")
    assert (fresh["call_wall_2"], fresh["put_wall_2"]) == (None, None)                         # second walls must sit two strikes away
    assert fresh["strikes"][0]["call_prev_oi"] == 50 and fresh["pcr"] == pytest.approx(3950 / 5500, abs=0.01)
    assert fresh["max_pain"] in {"100", "105"}
    assert stale["stale"] is True
    assert none["available"] is False and none["note"]


def test_signals_leave_unknown_spokes_out_and_scale_the_score_to_ten(engine):
    with Session(engine) as db:
        good = add_instrument(db, "GOODCO")
        add_bars(db, good, session_rows(TUE, quiet(18), first_minute=14 * 60) + session_rows(WED, today_candles()))
        b = zb.build_board(db, NOW)
        s = b["stocks"]["GOODCO"]
        out = zch.signals(db, s, None, {"available": False}, WED)
    keys = {x["key"]: x for x in out["spokes"]}
    assert len(keys) == 8 and keys["oi"]["value"] is None and keys["options"]["value"] is None and keys["oi"]["reason"] == "Not in F&O"
    known = [x for x in out["spokes"] if x["value"] is not None]
    assert all(0 <= x["value"] <= 100 and x["reason"] for x in known)
    assert out["score_known"] == 4 and -10 <= out["score"] <= 10
    assert out["range"] is None                                                                  # no daily bars stored: no ATR, no range


def test_chart_and_signal_routes_need_a_verified_session_and_return_unknowns_not_zeros(client, engine, monkeypatch):
    assert client.get("/api/v1/zone-board/stocks/GOODCO/chart").status_code in (401, 403)
    assert client.get("/api/v1/zone-board/stocks/GOODCO/signals").status_code in (401, 403)
    with Session(engine) as db:
        good = add_instrument(db, "GOODCO")
        add_bars(db, good, session_rows(TUE, quiet(75)) + session_rows(WED, today_candles()))
        board = zb.build_board(db, NOW)
    monkeypatch.setattr(zb, "get_board", lambda db, now=None: board)
    login(client, engine)
    assert client.get("/api/v1/zone-board/stocks/NOPE/chart").status_code == 404
    assert client.get("/api/v1/zone-board/stocks/NOPE/signals").status_code == 404
    assert client.get("/api/v1/zone-board/stocks/GOODCO/chart?tf=2m").status_code == 422
    assert client.post("/api/v1/zone-board/stocks/GOODCO/chart").status_code == 405
    r = client.get("/api/v1/zone-board/stocks/GOODCO/chart?tf=15m")
    assert r.status_code == 200 and r.json()["tf"] == "15m" and len(r.json()["candles"]) == 50
    sig = client.get("/api/v1/zone-board/stocks/GOODCO/signals").json()
    assert "Decision support, not investment advice" in sig["label"]
    assert sig["options"]["available"] is False and sig["options"]["note"]


def test_buy_share_splits_each_minute_by_where_it_closed_and_skips_minutes_with_no_range():
    h = np.array([11.0, 11.0, 10.0]); l = np.array([10.0, 10.0, 10.0]); c = np.array([11.0, 10.0, 10.0]); v = np.array([300.0, 100.0, 900.0])
    assert zb.buy_share_estimate(h, l, c, v) == 75.0                       # 300 at the high, 100 at the low; the flat minute is left out
    assert zb.buy_share_estimate(np.array([1.0]), np.array([1.0]), np.array([1.0]), np.array([5.0])) is None


def test_flow_strength_ranks_within_the_side_and_leaves_a_stock_with_no_data_unknown():
    rows = [{"symbol": "A", "change_pct": 2.0, "buy_share": 70.0, "vwap_gap_pct": 1.0},
            {"symbol": "B", "change_pct": 0.5, "buy_share": 55.0, "vwap_gap_pct": 0.2},
            {"symbol": "C", "change_pct": None, "buy_share": None, "vwap_gap_pct": None}]
    bull = zb.flow_strength(rows, "bullish", {"A": 2.0, "B": 2.0})
    bear = zb.flow_strength(rows, "bearish", {"A": 2.0, "B": 2.0})
    assert bull == {"A": 75, "B": 25, "C": None} and bear == {"A": 25, "B": 75, "C": None}


def test_pulse_adds_sector_medians_the_flat_count_and_a_capped_histogram():
    stocks = {k: {"symbol": k, "sector": "Banks", "change_pct": p, "fno": False} for k, p in (("A", 0.2), ("B", 1.4), ("C", -7.0), ("D", 9.0))}
    p = zb.pulse({"stocks": stocks}, "all", set())
    assert p["flat"] == 1 and p["sectors"][0]["median_pct"] == 0.8
    hist = {x["pct"]: x["n"] for x in p["histogram"]}
    assert hist[-5] == 1 and hist[5] == 1 and hist[0] == 1 and hist[1] == 1 and sum(hist.values()) == 4


def test_volume_nodes_find_peaks_and_the_quiet_bin_between_them():
    total = np.array([1, 2, 10, 2, 0, 0, 2, 9, 2, 1], dtype=float)
    hvn, lvn = zb.volume_nodes(total)
    assert hvn == [2, 7] and lvn == [4]
    assert zb.volume_nodes(np.array([5.0, 5.0])) == ([], [])
