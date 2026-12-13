"""Bids by bidding day: which day of the bidding a reading was taken on, and what past issues that stood the same way at the same point ended at.

Big institutions (QIB) and large non-institutional bidders mostly bid on the last day, so a weak reading on day 1 says little about the final figure. A reading
is therefore judged in full only in the closing window (the last bidding day from 3 PM IST, or the closing numbers). Before that it is compared with past issues
at the same number of bidding days left: the past issues whose readings at that point were nearest (on QIB, NII, retail and total, in log terms) give the
projected final figure as their median, with the 20th to 80th percentile as its range. The past readings are the app's own NSE readings and the day-wise figures
read from Chittorgarh's subscription articles (see chittorgarh.py), each kept only for issues whose closing bids are stored. Pure functions on stored numbers;
nothing here fetches anything. Bidding days are the weekdays from opening to closing (an exchange holiday inside the window is not known here)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.models.ipo import IpoIssue, IpoSubscriptionSnapshot
from app.research.ipo.config import DEFAULT, IpoConfig

IST = ZoneInfo("Asia/Kolkata")
PROJECT_CATS = ("qib", "nii", "retail", "total")
DAYWISE_SOURCES = ("nse_live", "nse_detail", "chittorgarh_news")    # readings taken during the bidding (allotment notices hold only the closing numbers)


def bidding_days(open_date: date | None, close_date: date | None) -> list[date]:
    if open_date is None or close_date is None or close_date < open_date:
        return []
    out, d = [], open_date
    while d <= close_date:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def phase(open_date: date | None, close_date: date | None, taken_at: datetime, *, is_final: bool, cfg: IpoConfig = DEFAULT) -> dict[str, Any] | None:
    """{"day", "days", "days_left", "closing", "label"} for a reading, or None when the bidding dates are not known."""
    days = bidding_days(open_date, close_date)
    if not days:
        return None
    t = (taken_at if taken_at.tzinfo else taken_at.replace(tzinfo=timezone.utc)).astimezone(IST)
    n = len(days)
    passed = [d for d in days if d <= t.date()]
    day = max(1, len(passed))
    after_close = t.date() > days[-1]
    closing = bool(is_final or after_close or (t.date() == days[-1] and t.time() >= time(cfg.decision.verdict_hour_ist, 0)))
    label = "Closing numbers" if (is_final or after_close) else f"Day {day} of {n}"
    return {"day": day, "days": n, "days_left": max(0, n - day), "closing": closing, "label": label}


def _times(cats: dict[str, Any] | None, cat: str) -> float | None:
    v = ((cats or {}).get(cat) or {}).get("times")
    return float(v) if isinstance(v, (int, float)) and math.isfinite(float(v)) and float(v) >= 0 else None


@dataclass
class PastPoint:
    issue_id: Any
    days_left: int
    at: dict[str, float]          # category -> times at that point
    final: dict[str, float]       # category -> closing times
    source: str


def history(db: Session, *, exclude: Any = None, cfg: IpoConfig = DEFAULT) -> list[PastPoint]:
    """Every past mainboard issue's end-of-day readings before the closing window, each paired with that issue's closing numbers. One point per issue per
    bidding day: the latest reading taken that day before 5 PM (on the last day, before the closing window opens)."""
    issues = {i.id: i for i in db.scalars(select(IpoIssue).options(defer(IpoIssue.raw)).where(IpoIssue.board == "mainboard", IpoIssue.status.in_(("closed", "listed")),
                                                                                             IpoIssue.open_date.is_not(None), IpoIssue.close_date.is_not(None)))}
    if exclude is not None:
        issues.pop(exclude, None)
    if not issues:
        return []
    finals: dict[Any, IpoSubscriptionSnapshot] = {}
    during: dict[tuple[Any, date], IpoSubscriptionSnapshot] = {}
    q = (select(IpoSubscriptionSnapshot).options(defer(IpoSubscriptionSnapshot.raw)).where(IpoSubscriptionSnapshot.issue_id.in_(list(issues))))
    for s in db.scalars(q):
        t = (s.taken_at if s.taken_at.tzinfo else s.taken_at.replace(tzinfo=timezone.utc)).astimezone(IST)
        if s.is_final:
            have = finals.get(s.issue_id)
            if have is None or s.source.startswith("nse"):          # NSE's closing numbers first
                finals[s.issue_id] = s
            continue
        if s.source not in DAYWISE_SOURCES:
            continue
        issue = issues[s.issue_id]
        ph = phase(issue.open_date, issue.close_date, s.taken_at, is_final=False, cfg=cfg)
        if ph is None or ph["closing"] or t.date() not in bidding_days(issue.open_date, issue.close_date) or t.time() > time(17, 0):
            continue
        key = (s.issue_id, t.date())
        have = during.get(key)
        if have is None or s.taken_at > have.taken_at:
            during[key] = s
    out: list[PastPoint] = []
    for (iid, _d), s in during.items():
        f = finals.get(iid)
        if f is None:
            continue
        issue = issues[iid]
        ph = phase(issue.open_date, issue.close_date, s.taken_at, is_final=False, cfg=cfg)
        at = {c: v for c in PROJECT_CATS if (v := _times(s.categories, c)) is not None}
        fin = {c: v for c in PROJECT_CATS if (v := _times(f.categories, c)) is not None}
        if ph is None or not at or "total" not in fin:
            continue
        out.append(PastPoint(iid, ph["days_left"], at, fin, s.source))
    return out


def _pct(vals: list[float], q: float) -> float:
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _distance(a: dict[str, float], b: dict[str, float]) -> float | None:
    common = [c for c in PROJECT_CATS if c in a and c in b]
    if not common or not ({"total", "qib"} & set(common)):
        return None
    return sum(abs(math.log1p(a[c]) - math.log1p(b[c])) for c in common) / len(common)


def project(cats: dict[str, Any] | None, days_left: int, pool: list[PastPoint], cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    """The projected closing numbers for a reading with ``days_left`` bidding days to go. {"available": False, "reason"} when too few past issues are stored at
    that point; otherwise {"available": True, "days_left", "pool", "neighbours", "final": {cat: {"median", "low", "high"}}, "sources": {...}}."""
    W = cfg.daywise
    now = {c: v for c in PROJECT_CATS if (v := _times(cats, c)) is not None}
    same = [p for p in pool if p.days_left == days_left]
    if len(same) < W.min_history:
        return {"available": False, "days_left": days_left, "pool": len(same),
                "reason": f"{len(same)} past issues have a stored reading with {days_left} bidding day{'s' if days_left != 1 else ''} left; "
                          f"the projection needs {W.min_history}."}
    scored = sorted(((d, p) for p in same if (d := _distance(now, p.at)) is not None), key=lambda x: x[0])
    near = [p for _d, p in scored[:W.neighbours]]
    if len(near) < W.min_neighbours:
        return {"available": False, "days_left": days_left, "pool": len(same), "reason": "The reading has too few categories to compare with past issues."}
    final: dict[str, dict[str, float]] = {}
    for c in PROJECT_CATS:
        vals = [p.final[c] for p in near if c in p.final]
        if len(vals) >= W.min_neighbours:
            final[c] = {"median": round(_pct(vals, 0.5), 2), "low": round(_pct(vals, 0.2), 2), "high": round(_pct(vals, 0.8), 2)}
    sources: dict[str, int] = {}
    for p in near:
        sources[p.source] = sources.get(p.source, 0) + 1
    return {"available": bool(final), "days_left": days_left, "pool": len(same), "neighbours": len(near), "final": final, "sources": sources,
            **({} if final else {"reason": "The nearest past issues lack closing numbers for these categories."})}
