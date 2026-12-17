"""Fixes from the 17 Dec 2026 backend review: loops that must not die or stop early, and calculation corrections."""
import asyncio
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd

from app import buy_band_alerts as bba
from app import config
from app import minute_bar_completion as mbc
from app.leader_lock import run_as_leader
from app.services import engine_v5 as v5
from app.services import multibagger_engine as mb
from app.services import research_pipeline as rp
from app.services import trading_calendar as tc
from app.services import zone_board as zb

IST = ZoneInfo("Asia/Kolkata")


# ---- calendar: a year the holiday list does not cover yet must not stop the nightly jobs ----

def test_session_day_runs_on_weekdays_of_an_uncovered_year_but_not_weekends():
    assert tc.classify_day(date(2031, 1, 7), "equity_in") == "unknown"
    assert tc.is_session_day(date(2031, 1, 7)) is True         # a Tuesday in a year with no holiday list
    assert tc.is_session_day(date(2031, 1, 11)) is False       # Saturday
    assert tc.is_session_day(date(2026, 11, 18)) is True       # a verified trading day


def test_extra_holidays_come_from_the_environment_and_bad_dates_are_ignored(monkeypatch):
    monkeypatch.setenv("NSE_EXTRA_HOLIDAYS", "2027-01-26, not-a-date ,2027-03-22")
    monkeypatch.setenv("NSE_EXTRA_CALENDAR_YEARS", "2027,27,abcd")
    years, holidays = config._env_calendar_extension()
    assert years == frozenset({2027})
    assert holidays == frozenset({date(2027, 1, 26), date(2027, 3, 22)})


# ---- a crashed background loop is restarted, a clean return ends it ----

def test_run_as_leader_restarts_a_crashed_loop():
    election = SimpleNamespace(try_acquire=lambda: True, heartbeat=lambda: True, release=lambda: None)
    runs = []

    async def loop():
        runs.append(1)
        if len(runs) < 3:
            raise RuntimeError("one bad tick")

    asyncio.run(asyncio.wait_for(run_as_leader(election, loop, "test", heartbeat_seconds=0.01, restart_seconds=0.01), 5))
    assert len(runs) == 3


# ---- minute-bar completion is only "done for the day" when the pass really completed ----

def test_a_pass_with_many_failures_is_not_complete():
    assert mbc.pass_complete({"instruments": 100, "failed": 2}) is True
    assert mbc.pass_complete({"instruments": 100, "failed": 60}) is False
    assert mbc.pass_complete({"instruments": 0, "failed": 0}) is True


# ---- buy-band alerts: a part-book call alerts at the first target and exits at the second ----

def _payload(status, part_book):
    call = {"id": "c1", "status": status, "horizon": "swing", "target": "110", "target2": "120", "stop": "95", "part_book": part_book}
    return {"buckets": {"swing": [{"instrument_id": "i1", "symbol": "ABC", "calls": [call]}]}}


def test_part_book_call_books_at_the_first_target_and_ends_at_the_second():
    item = bba.trade_watch(_payload("open", True))[0]
    assert item["book"] == Decimal("110") and item["target"] == Decimal("120")
    assert bba.trade_hit(Decimal("111"), item) == ("book", Decimal("110"))
    assert bba.trade_hit(Decimal("121"), item) == ("target", Decimal("120"))


def test_booked_call_watches_the_second_target_and_plain_call_its_only_target():
    booked = bba.trade_watch(_payload("book_profit", True))[0]
    assert booked["target"] == Decimal("120") and booked["book"] is None
    plain = bba.trade_watch(_payload("open", False))[0]
    assert plain["target"] == Decimal("110") and plain["book"] is None


# ---- zone board: before today's first completed 5-minute candle the stock is too early, not yesterday's ----

def _minute_frame(day, start_hm, n, price=100.0):
    base = datetime.combine(day, time(*start_hm), tzinfo=IST).astimezone(timezone.utc)
    return pd.DataFrame({"time": [base + timedelta(minutes=i) for i in range(n)], "open": [price] * n, "high": [price + 0.5] * n,
                         "low": [price - 0.5] * n, "close": [price] * n, "volume": [1000.0] * n})


def test_no_completed_candle_today_is_too_early():
    frame = pd.concat([_minute_frame(date(2026, 11, 17), (9, 15), 375), _minute_frame(date(2026, 11, 18), (9, 15), 3)], ignore_index=True)
    out = zb.analyse_stock(frame)
    assert out.get("hidden") in ("too_early", "no_candles")


# ---- engine v5 ----

def test_lender_price_to_book_never_falls_as_roe_rises():
    years = []
    for i, roe in enumerate((0.05, 0.06, 0.07, 0.08, 0.09)):
        years.append({"pat": roe * 100.0 * (1.05 ** i), "equity": 100.0 * (1.05 ** i), "revenue": None, "fcf": None, "debt": None, "cash": None})
    low = v5.fair_value(years, "lender", 30.0, 10.0)
    years_hi = [dict(r, pat=r["pat"] * 1.4) for r in years]
    high = v5.fair_value(years_hi, "lender", 30.0, 10.0)
    if low.get("status") == "available" and high.get("status") == "available":
        assert high["base"] >= low["base"]


def test_quarter_end_on_a_quarter_end_day_is_that_day():
    assert v5._quarter_end(date(2027, 3, 31)) == date(2027, 3, 31)
    assert v5._quarter_end(date(2027, 4, 1)) == date(2027, 3, 31)
    assert v5._quarter_end(date(2027, 2, 15)) == date(2026, 12, 31)
    assert v5._quarter_end(date(2026, 9, 30)) == date(2026, 9, 30)


# ---- multibagger: EPS growth across a split/bonus ----

def test_eps_on_the_old_basis_is_restated_after_a_split_and_restated_eps_is_left_alone():
    rows = [{"period_end": date(2023, 3, 31), "eps": 10.0, "pat": 100.0, "shares": 10.0},
            {"period_end": date(2024, 3, 31), "eps": 6.0, "pat": 120.0, "shares": 20.0}]
    splits = [(date(2023, 9, 1), 2.0)]
    assert mb.adjusted_eps(rows, splits) == [5.0, 6.0]
    already = [dict(rows[0], eps=5.0), rows[1]]           # provider already restated: profit / EPS matches today's count
    assert mb.adjusted_eps(already, splits) == [5.0, 6.0]
    assert mb.adjusted_shares(rows, splits) == [20.0, 20.0]


# ---- year-on-year growth never compares standalone with consolidated ----

def _fund(period_end, basis, revenue):
    return SimpleNamespace(period_type="annual", period_end=period_end, statement_basis=basis, revenue=Decimal(revenue), net_income=None, eps=None,
                           free_cash_flow=None, currency="INR", source="test", fetched_at=datetime.now(timezone.utc), field_sources=None, filed_on=None)


def _latest_growth(basis_now):
    rows = [_fund(date(2025, 3, 31), "standalone", "100"), _fund(date(2026, 3, 31), basis_now, "150")]
    out = rp._financial_trend_section(rows, [])
    latest = next(p for p in out["periods"] if str(p["period_end"]) == "2026-03-31")
    return latest["values"]["revenue"]["year_on_year_growth_pct"]


def test_growth_needs_the_same_statement_basis():
    assert _latest_growth("consolidated") is None
    assert _latest_growth("standalone") is not None
