"""Backfill NSE corporate announcements into news_items (source "nse"), the same rows the live news cycle stores for its last 30 days, so V5's governance
check (auditor resignations, regulator orders) covers two full years per stock and the ranking experiment can learn from older announcements.
One request per week of announcements, politely spaced; resumable (rows already stored are skipped by their NSE id). Stops if NSE keeps refusing.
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

ap = argparse.ArgumentParser()
ap.add_argument("--since", default="2020-01-01")
ap.add_argument("--days", type=int, default=7)
ap.add_argument("--pause", type=float, default=2.5)
a = ap.parse_args()

from nse import NSE, MemoryCookieStore  # noqa: E402

nse = NSE(download_folder=tempfile.gettempdir() + "/nexus-nse-announcements", cookie_store=MemoryCookieStore())
start, today = date.fromisoformat(a.since), date.today()
added = seen = refused = 0
t0 = time.time()
with Session(engine) as db:
    day = start
    while day <= today:
        end = min(day + timedelta(days=a.days - 1), today)
        for attempt in range(3):
            try:
                records = nse.announcements(from_date=day, to_date=end) or []
                break
            except Exception as exc:                       # NSE throttles: wait longer each time, then give up on this run
                print(f"{day}..{end}: {type(exc).__name__}: {exc}; retrying", flush=True)
                time.sleep(a.pause * 6 * (attempt + 1))
        else:
            refused += 1
            if refused >= 3:
                print("NSE refused three windows in a row; stopping. Run again later with --since", day.isoformat(), flush=True)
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
        added += n
        seen += len(records)
        print(f"{day}..{end}: {len(records)} announcements, {n} new", flush=True)
        day = end + timedelta(days=1)
        time.sleep(a.pause)
    _link_nse_news(db)
print(f"done: {seen} read, {added} new, {time.time() - t0:.0f}s, at {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", flush=True)
