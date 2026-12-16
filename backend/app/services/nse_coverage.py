"""Coverage of NSE's market-wide feeds by date window (17 Dec 2026). Every fetch of a window is recorded as ok or failed; the covered period is the
union of ok windows, so a failed window stays a gap until a later fetch of those dates succeeds. Recording never breaks the fetch that called it."""
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)

ANNOUNCEMENTS = "announcements"
CURRENT_SLACK_DAYS = 7          # the unbroken run must reach within this many days of today to count as current (the live feed refreshes it every cycle)


def record_window(db: Any, feed: str, start: date, end: date, ok: bool, records: int | None = None, error: str | None = None) -> None:
    from app.models import NseFeedWindow
    try:
        db.add(NseFeedWindow(feed=feed, window_start=start, window_end=end, status="ok" if ok else "failed", records=records,
                             error=(error or "")[:200] or None, checked_at=datetime.now(timezone.utc)))
        db.commit()
    except Exception as exc:  # noqa: BLE001 - coverage bookkeeping must never fail the feed itself
        db.rollback()
        logger.warning("nse_feed_window_record_failed feed=%s error_class=%s", feed, type(exc).__name__)


def covered_runs(db: Any, feed: str) -> list[tuple[date, date]]:
    """The ok windows merged into unbroken runs (inclusive dates), oldest first."""
    from sqlalchemy import select

    from app.models import NseFeedWindow
    rows = sorted(db.execute(select(NseFeedWindow.window_start, NseFeedWindow.window_end).where(NseFeedWindow.feed == feed, NseFeedWindow.status == "ok")).all())
    runs: list[list[date]] = []
    for s, e in rows:
        if runs and s <= runs[-1][1] + timedelta(days=1):
            runs[-1][1] = max(runs[-1][1], e)
        else:
            runs.append([s, e])
    return [(s, e) for s, e in runs]


def is_covered(runs: list[tuple[date, date]], start: date, end: date) -> bool:
    return any(s <= start and end <= e for s, e in runs)


def covered_since(db: Any, feed: str, today: date, slack_days: int = CURRENT_SLACK_DAYS) -> date | None:
    """Start of the unbroken run of fetched windows that reaches today (within the slack); None when the feed is not currently covered."""
    for s, e in reversed(covered_runs(db, feed)):
        if e >= today - timedelta(days=slack_days):
            return s
    return None


def open_gaps(db: Any, feed: str, since: date, today: date) -> list[tuple[date, date]]:
    """Failed windows since a date that no ok window has covered yet."""
    from sqlalchemy import select

    from app.models import NseFeedWindow
    runs = covered_runs(db, feed)
    failed = db.execute(select(NseFeedWindow.window_start, NseFeedWindow.window_end).where(
        NseFeedWindow.feed == feed, NseFeedWindow.status == "failed", NseFeedWindow.window_end >= since, NseFeedWindow.window_start <= today)).all()
    return sorted({(s, e) for s, e in failed if not is_covered(runs, s, e)})
