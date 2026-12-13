"""Research counts as current by trading session, not by hours: a weekend or holiday never makes Friday evening's research stale."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.services import research_report as rr

IST = ZoneInfo("Asia/Kolkata")
FRIDAY_RUN = datetime(2026, 12, 11, 16, 33, tzinfo=IST)


def at(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=IST).astimezone(timezone.utc)


def test_friday_evening_research_stays_current_over_the_weekend_and_monday_day():
    for now in (at(2026, 12, 12, 10), at(2026, 12, 13, 14), at(2026, 12, 14, 9, 30), at(2026, 12, 14, 20)):
        assert FRIDAY_RUN >= rr.session_cutoff(now, rr.STALE_GRACE), now


def test_monday_research_is_due_after_the_close_and_stale_by_the_next_morning():
    assert rr.session_cutoff(at(2026, 12, 14, 16, 30)) == datetime(2026, 12, 14, 15, 45, tzinfo=IST)     # the nightly run redoes every stock on Monday evening
    assert FRIDAY_RUN < rr.session_cutoff(at(2026, 12, 15, 1), rr.STALE_GRACE)                         # Monday's run never happened: not current by Tuesday 1 AM


def test_a_run_from_before_the_close_misses_that_days_candle():
    assert datetime(2026, 12, 11, 11, 0, tzinfo=IST) < rr.session_cutoff(at(2026, 12, 13, 14), rr.STALE_GRACE)
