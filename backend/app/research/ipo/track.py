"""Our verdict's track record and the gain to the last close.

The verdict on each mainboard issue is kept as it stood the evening bidding closed (before listing), then scored once the listing day's prices are checked on NSE:
Apply and Apply small are right when the issue closed its listing day above the issue price, Skip is right when it did not (a withdrawn issue counts as no gain).
Issues that listed before records were kept get a 'rebuilt' record, worked out from their closing bids, their offer document and the market of their own dates,
without the model layer, so the record starts with history instead of empty. The points of the layers other than the model are stored with each record, and
the model takes them as one input (service.dataset), so retraining teaches it how far our layers held up.

The gain to the last close is the latest close as traded on NSE (its daily price file, one file a day for all stocks) against the issue price, for listings of
the last year. Runs in the IPO watch's evening pass; nothing here places an order or is advice."""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.models.ipo import IpoIssue, IpoOutcome, IpoSubscriptionSnapshot, IpoVerdictRecord
from app.research.ipo import listing_prices as LP, model as M, store, verdict as V
from app.services.nse_data import PoliteNse

logger = logging.getLogger(__name__)
SAYS_APPLY = ("apply", "apply_small")
LAST_CLOSE_DAYS = 400          # listings this recent get the gain to the last close (older ones are more likely to have split or issued bonus shares since)
LOOK_BACK_DAYS = 7             # the latest trading day's price file is looked for this many days back (weekends, holidays)


def _compact(layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"key": x["key"], "points": x["points"], "counted": x["counted"]} for x in layers]


def _record_from(issue: IpoIssue, v: dict[str, Any], *, source: str, now: datetime) -> IpoVerdictRecord | None:
    verdict = (v.get("decision") or {}).get("verdict")
    if verdict not in ("apply", "apply_small", "skip"):
        return None
    layers = v.get("layers") or []
    return IpoVerdictRecord(issue_id=issue.id, made_at=now, source=source, verdict=verdict, score=v.get("score"), layer_points=V.other_points(layers),
                            p_higher=v.get("p_higher") if source == "live" else None, model_state=v.get("model_state") if source == "live" else None,
                            layers=_compact(layers))


def record(db: Session, *, now: datetime | None = None, doc: dict[str, Any] | None | bool = False) -> int:
    """Keeps the verdict of every mainboard issue whose bidding has closed with final bids and which has not listed yet, once. Returns how many were written."""
    from app.research.ipo import service as SV
    now = now or datetime.now(timezone.utc)
    today = SV.now_ist(now).date()
    doc = M.load() if doc is False else doc
    done = select(IpoVerdictRecord.issue_id)
    issues = list(db.scalars(select(IpoIssue).options(defer(IpoIssue.raw))
                             .where(IpoIssue.board == "mainboard", IpoIssue.status.in_(("open", "closed")), IpoIssue.close_date.is_not(None),
                                    IpoIssue.close_date <= today, IpoIssue.id.not_in(done))))
    issues = [i for i in issues if i.listing_date is None or i.listing_date > today]
    finals = SV.latest_snapshots(db, [i.id for i in issues], final_only=True)
    written = 0
    for issue in issues:
        snap = finals.get(issue.id)
        if snap is None:
            continue
        rec = _record_from(issue, SV.verdict_for(db, issue, doc if isinstance(doc, dict) else None, now=now, snap=snap), source="live", now=now)
        if rec is not None:
            db.add(rec)
            written += 1
    db.commit()
    return written


def rebuild(db: Session, *, now: datetime | None = None, log: Callable[[str], None] | None = None, limit: int | None = None) -> int:
    """A record for every listed (or withdrawn) mainboard issue with final bids that has none: the verdict as it would have stood the evening its bidding closed,
    from the layers other than the model (a model trained later would know the answer). Market mood and the Nifty's month are taken as of the issue's own dates."""
    from app.research.ipo import service as SV
    now = now or datetime.now(timezone.utc)
    done = select(IpoVerdictRecord.issue_id)
    with_final = select(IpoSubscriptionSnapshot.issue_id).where(IpoSubscriptionSnapshot.is_final.is_(True))
    issues = list(db.scalars(select(IpoIssue).options(defer(IpoIssue.raw))
                             .where(IpoIssue.board == "mainboard", IpoIssue.status.in_(("listed", "withdrawn")), IpoIssue.close_date.is_not(None),
                                    IpoIssue.id.not_in(done), IpoIssue.id.in_(with_final)).order_by(IpoIssue.close_date.desc()).limit(limit)))
    finals = SV.latest_snapshots(db, [i.id for i in issues], final_only=True)
    written = 0
    nifty: dict[Any, float | None] = {}
    for issue in issues:
        snap = finals.get(issue.id)
        if snap is None or issue.close_date is None:
            continue
        then = datetime.combine(issue.close_date, time(20, 30), tzinfo=store.IST).astimezone(timezone.utc)
        try:
            v = SV.verdict_for(db, issue, None, now=then, snap=snap, nifty=nifty)
        except Exception as exc:  # noqa: BLE001 - one issue's missing data never stops the others
            db.rollback()
            logger.info("ipo_verdict_rebuild_failed symbol=%s error_class=%s", issue.symbol, type(exc).__name__)
            continue
        rec = _record_from(issue, v, source="rebuilt", now=now)
        if rec is not None:
            db.add(rec)
            written += 1
            if written % 50 == 0:
                db.commit()
                if log:
                    log(f"   {written} verdicts rebuilt")
    db.commit()
    return written


def score(db: Session, *, now: datetime | None = None) -> int:
    """Scores records whose issue has listed, from outcomes checked on NSE's prices. A withdrawn issue is scored as no gain."""
    from app.research.ipo import service as SV
    now = now or datetime.now(timezone.utc)
    n = 0
    rows = db.execute(select(IpoVerdictRecord, IpoOutcome, IpoIssue).join(IpoOutcome, IpoOutcome.issue_id == IpoVerdictRecord.issue_id)
                      .join(IpoIssue, IpoIssue.id == IpoVerdictRecord.issue_id).where(IpoVerdictRecord.scored_at.is_(None))).all()
    for r, out, issue in rows:
        if not SV.outcome_ok(out, issue):
            continue
        if out.withdrawn:
            r.actual_gain_open_pct, r.actual_gain_close_pct = 0.0, 0.0
        elif out.gain_close_pct is None:
            continue
        else:
            r.actual_gain_open_pct, r.actual_gain_close_pct = out.gain_open_pct, out.gain_close_pct
        r.right = (r.verdict in SAYS_APPLY) == (r.actual_gain_close_pct > 0)
        r.scored_at = now
        n += 1
    db.commit()
    return n


def view(r: IpoVerdictRecord | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {"verdict": r.verdict, "source": r.source, "score": r.score, "right": r.right, "made_at": store.utc(r.made_at).isoformat(timespec="minutes"),
            "actual_gain_close_pct": r.actual_gain_close_pct}


def summary(db: Session, every: list[IpoVerdictRecord] | None = None) -> dict[str, Any]:
    """How often each verdict was right, and the average listing-day gain of the issues behind it. Live records are counted apart from rebuilt ones, because
    only live ones were written before the listing was known."""
    every = list(db.scalars(select(IpoVerdictRecord))) if every is None else every
    rows = [r for r in every if r.scored_at is not None and r.actual_gain_close_pct is not None]

    def block(rs: list[IpoVerdictRecord]) -> dict[str, Any]:
        out: dict[str, Any] = {"scored": len(rs), "right_pct": round(100 * sum(bool(r.right) for r in rs) / len(rs), 1) if rs else None, "by_verdict": {}}
        for v in ("apply", "apply_small", "skip"):
            mine = [r for r in rs if r.verdict == v]
            gains = [float(r.actual_gain_close_pct) for r in mine if r.actual_gain_close_pct is not None]
            out["by_verdict"][v] = {"n": len(mine), "right": sum(bool(r.right) for r in mine),
                                    "avg_gain_pct": round(sum(gains) / len(gains), 1) if gains else None}
        return out
    pending = sum(1 for r in every if r.scored_at is None)
    return {"all": block(rows), "live": block([r for r in rows if r.source == "live"]), "rebuilt": block([r for r in rows if r.source == "rebuilt"]),
            "waiting": pending}


def refresh_last_close(db: Session, nse: PoliteNse, *, now: datetime | None = None) -> int:
    """The latest close as traded on NSE for mainboard listings of the last LAST_CLOSE_DAYS days whose listing day was checked on NSE, from the newest trading
    day's price file (one file for all stocks). Returns how many were updated."""
    from app.research.ipo import service as SV
    now = now or datetime.now(timezone.utc)
    today = SV.now_ist(now).date()
    prices, day = None, None
    for back in range(LOOK_BACK_DAYS + 1):
        d = today - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        prices = LP.day_prices(nse, d)
        if back == 0 and prices is None:
            _forget_missing(nse, d)                 # today's file may simply not be published yet: ask again tomorrow
        if prices:
            day = d
            break
    if not prices or day is None:
        return 0
    rows = db.execute(select(IpoOutcome, IpoIssue).join(IpoIssue, IpoIssue.id == IpoOutcome.issue_id)
                      .where(IpoIssue.board == "mainboard", IpoIssue.symbol.is_not(None), IpoOutcome.withdrawn.is_(False),
                             IpoIssue.listing_date.is_not(None), IpoIssue.listing_date >= today - timedelta(days=LAST_CLOSE_DAYS),
                             IpoIssue.listing_date <= day)).all()
    n = 0
    for out, issue in rows:
        if not SV.outcome_ok(out, issue):
            continue
        got = prices.get((issue.symbol or "").upper())
        price = out.issue_price or issue.issue_price
        if got is None or price is None or price <= 0:
            continue
        close = got[1]
        out.last_close, out.last_close_date = close, day
        out.gain_last_pct = round(float((close - price) / price * Decimal(100)), 1)
        n += 1
    db.commit()
    return n


def _forget_missing(nse: PoliteNse, day: date) -> None:
    try:
        (LP._cache(nse) / f"{day:%Y%m%d}.none").unlink(missing_ok=True)
    except OSError:
        pass
