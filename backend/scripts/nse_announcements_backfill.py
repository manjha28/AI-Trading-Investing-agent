"""Backfill NSE corporate announcements into news_items (source "nse"), the same rows the live news cycle stores for its last 30 days, so V5's governance
check (auditor resignations, regulator orders) covers two full years per stock and the ranking experiment can learn from older announcements.
Every window is recorded as fetched or failed (nse_feed_windows); V5 counts only the unbroken run of fetched windows up to today, so a failed window
is a gap, never silently skipped. Resumable: windows already fetched are skipped, failed ones are fetched again. Stops if NSE keeps refusing.
Run from backend/:  python scripts/nse_announcements_backfill.py [--since 2020-01-01] [--days 7] [--pause 2.5]
Reads NSE's public announcements list only; places no orders, calls no broker."""
import argparse
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, ".")
from sqlalchemy.orm import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.news_ingestion import _external_id, _link_nse_news, _stamp, _store  # noqa: E402
from app.services.nse_coverage import ANNOUNCEMENTS, covered_runs, covered_since, is_covered, open_gaps, record_window  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--since", default="2020-01-01")
ap.add_argument("--days", type=int, default=7)
ap.add_argument("--pause", type=float, default=2.5)
a = ap.parse_args()

from nse import NSE, MemoryCookieStore  # noqa: E402

nse = NSE(download_folder=tempfile.gettempdir() + "/nexus-nse-announcements", cookie_store=MemoryCookieStore())
start, today = date.fromisoformat(a.since), date.today()
added = seen = refused = skipped = failed = 0
t0 = time.time()
with Session(engine) as db:
    runs = covered_runs(db, ANNOUNCEMENTS)
    day = start
    while day <= today:
        end = min(day + timedelta(days=a.days - 1), today)
        if is_covered(runs, day, end):
            skipped += 1
            day = end + timedelta(days=1)
            continue
        error = None
        for attempt in range(3):
            try:
                records = nse.announcements(from_date=day, to_date=end) or []
                error = None
                break
            except Exception as exc:                       # NSE throttles: wait longer each time
                error = f"{type(exc).__name__}: {exc}"
                print(f"{day}..{end}: {type(exc).__name__}; retrying", flush=True)
                time.sleep(a.pause * 6 * (attempt + 1))
        if error is not None:
            record_window(db, ANNOUNCEMENTS, day, end, False, error=error)
            failed += 1
            refused += 1
            print(f"{day}..{end}: FAILED (recorded as a gap)", flush=True)
            if refused >= 3:
                print("STOPPED: NSE refused three windows in a row. Run the same command again later; fetched windows are skipped.", flush=True)
                break
            day = end + timedelta(days=1)
            continue
        refused = 0
        n = 0
        for row in records:
            data = dict(row)
            stamp = _stamp(data.get("exchdisstime"), ist=True)
            headline = data.get("attchmntText") or data.get("desc")
            if stamp is None or not headline:
                continue
            n += _store(db, source="nse", external_id=_external_id("nse:announcements", data.get("seq_id"), data), payload=data, published=stamp,
                        headline=str(headline), symbol=data.get("symbol"), url=data.get("attchmntFile"), category=str(data.get("desc") or "announcements"))
        db.commit()
        record_window(db, ANNOUNCEMENTS, day, end, True, records=len(records))
        added += n
        seen += len(records)
        print(f"{day}..{end}: {len(records)} announcements, {n} new", flush=True)
        day = end + timedelta(days=1)
        time.sleep(a.pause)
    _link_nse_news(db)
    since = covered_since(db, ANNOUNCEMENTS, today)
    gaps = open_gaps(db, ANNOUNCEMENTS, start, today)
print(f"done: {seen} read, {added} new, {skipped} windows already fetched, {failed} failed this run, {time.time() - t0:.0f}s, "
      f"at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", flush=True)
print(f"coverage: unbroken from {since.isoformat() if since else 'none'} to today; open gaps: {len(gaps)}"
      + (" (first " + ", ".join(f"{s}..{e}" for s, e in gaps[:5]) + ")" if gaps else ""), flush=True)
