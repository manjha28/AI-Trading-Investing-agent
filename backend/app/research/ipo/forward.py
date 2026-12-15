"""The ML GMP forward test. For each mainboard issue whose final bids are in and which has not listed yet, the model's call is written once: the chance of
listing higher, the expected listing-day gain and the 'ML GMP' (that gain times the issue price, in rupees a share). After listing it is scored against the
listing-day prices checked on NSE. Nothing here changes a verdict: the record shows whether the model's number can be trusted before it is ever shown as one.

Runs in the IPO watch's evening pass (after the closing bids and the listing outcomes), so it is all background work."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.models.ipo import IpoIssue, IpoMlForecast, IpoOutcome, IpoVerdictRecord
from app.research.ipo import model as M

MIN_SCORED_TO_TRUST = 30      # listings scored before the ML GMP is worth showing beside an issue; until then only the record is shown


def gmp(expected_gain_pct: float | None, price: Decimal | None) -> Decimal | None:
    if expected_gain_pct is None or price is None:
        return None
    return (Decimal(str(expected_gain_pct)) / Decimal(100) * price).quantize(Decimal("0.01"))


def record(db: Session, *, now: datetime | None = None, doc: dict[str, Any] | None | bool = False) -> int:
    """Writes the call for every mainboard issue with final bids, a price, no listing yet and no call yet. Returns how many were written."""
    from app.research.ipo import service as SV
    now = now or datetime.now(timezone.utc)
    today = SV.now_ist(now).date()
    doc = M.load() if doc is False else doc
    if not doc:
        return 0
    done = select(IpoMlForecast.issue_id)
    issues = list(db.scalars(select(IpoIssue).options(defer(IpoIssue.raw))
                             .where(IpoIssue.board == "mainboard", IpoIssue.status.in_(("open", "closed")), IpoIssue.close_date.is_not(None),
                                    IpoIssue.close_date <= today, IpoIssue.id.not_in(done))))
    issues = [i for i in issues if i.listing_date is None or i.listing_date > today]
    finals = SV.latest_snapshots(db, [i.id for i in issues], final_only=True)
    written = 0
    nifty: dict[Any, float | None] = {}
    for issue in issues:
        snap = finals.get(issue.id)
        price = issue.issue_price or issue.price_high
        if snap is None or price is None:
            continue
        feats = SV.issue_features(db, issue, snap, nifty=nifty)
        pts = db.scalar(select(IpoVerdictRecord.layer_points).where(IpoVerdictRecord.issue_id == issue.id))
        if pts is not None:
            feats["layer_points"] = float(pts)            # our other layers' points, as the model is trained on them
        sc = M.score(doc, feats)
        if sc is None or sc.get("expected_gain_pct") is None:
            continue
        db.add(IpoMlForecast(issue_id=issue.id, made_at=now, bids_taken_at=snap.taken_at, model_version=doc.get("version"), model_state=doc.get("state") or "learning",
                             p_higher=float(sc["p_higher"]), expected_gain_pct=float(sc["expected_gain_pct"]), issue_price=price,
                             gmp_rs=gmp(sc["expected_gain_pct"], price)))
        written += 1
    db.commit()
    return written


def score(db: Session, *, now: datetime | None = None) -> int:
    """Fills the listing-day result of calls whose issue has listed, from outcomes checked on NSE's prices. A withdrawn issue is scored as no gain."""
    from app.research.ipo import service as SV
    now = now or datetime.now(timezone.utc)
    n = 0
    rows = db.execute(select(IpoMlForecast, IpoOutcome, IpoIssue).join(IpoOutcome, IpoOutcome.issue_id == IpoMlForecast.issue_id)
                      .join(IpoIssue, IpoIssue.id == IpoMlForecast.issue_id).where(IpoMlForecast.scored_at.is_(None))).all()
    for f, out, issue in rows:
        if not SV.outcome_ok(out, issue):
            continue
        if out.withdrawn:
            f.actual_gain_open_pct, f.actual_gain_close_pct = 0.0, 0.0
        elif out.gain_close_pct is None:
            continue
        else:
            f.actual_gain_open_pct, f.actual_gain_close_pct = out.gain_open_pct, out.gain_close_pct
        f.scored_at = now
        n += 1
    db.commit()
    return n


def summary(db: Session, *, recent: int = 12) -> dict[str, Any]:
    """The record so far: calls made and scored, how often the direction was right, the average miss in percentage points and in rupees a share, and the latest
    calls with their results."""
    rows = db.execute(select(IpoMlForecast, IpoIssue.symbol, IpoIssue.company_name).join(IpoIssue, IpoIssue.id == IpoMlForecast.issue_id)
                      .order_by(IpoMlForecast.made_at.desc())).all()
    scored = [f for f, _, _ in rows if f.scored_at is not None and f.actual_gain_close_pct is not None]
    misses = [abs(f.expected_gain_pct - f.actual_gain_close_pct) for f in scored]                          # type: ignore[operator]
    rs = [abs(float(f.gmp_rs) - f.actual_gain_close_pct / 100 * float(f.issue_price)) for f in scored]    # type: ignore[operator]
    right = [((f.expected_gain_pct > 0) == (f.actual_gain_close_pct > 0)) for f in scored]                 # type: ignore[operator]
    out: dict[str, Any] = {
        "made": len(rows), "scored": len(scored), "min_to_trust": MIN_SCORED_TO_TRUST,
        "direction_right_pct": round(100 * sum(right) / len(right), 1) if right else None,
        "avg_miss_pct": round(sum(misses) / len(misses), 1) if misses else None,
        "avg_miss_rs": round(sum(rs) / len(rs), 2) if rs else None,
        "recent": [],
    }
    for f, symbol, name in rows[:recent]:
        actual_rs = (round(f.actual_gain_close_pct / 100 * float(f.issue_price), 2) if f.actual_gain_close_pct is not None else None)
        out["recent"].append({"symbol": symbol, "company_name": name, "made_at": f.made_at.isoformat(), "model_state": f.model_state,
                              "issue_price": float(f.issue_price), "gmp_rs": float(f.gmp_rs), "expected_gain_pct": f.expected_gain_pct,
                              "p_higher": f.p_higher, "actual_gain_close_pct": f.actual_gain_close_pct, "actual_gain_open_pct": f.actual_gain_open_pct,
                              "actual_rs": actual_rs})
    return out
