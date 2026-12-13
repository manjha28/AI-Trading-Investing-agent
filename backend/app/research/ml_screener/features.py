"""Pull the already-computed, per-instrument lens scores (research_scoring.COMPONENTS) for a
user's universe. No new data is fetched here - every score already exists in the latest
InstrumentResearchBrief for each instrument, written by the ordinary research pipeline.

This module reads scores, nothing else. It never looks at a forward bar, a future return, or a
label - see docs/ml-screener-methodology.md for why (ML for filtration, not prediction).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.services import lab
from app.services.research_pipeline import latest_brief
from app.services.research_scoring import COMPONENTS

LENS_COLUMNS = COMPONENTS  # ("fundamental", "technical", "financial_trends", "news_sentiment", "valuation")


@dataclass(frozen=True)
class LensRow:
    instrument_id: UUID
    symbol: str
    scores: dict[str, float | None]   # one entry per LENS_COLUMNS, None if that lens wasn't scored
    coverage: float                   # fraction of LENS_COLUMNS that are not None
    brief_created_at: datetime
    stale: bool


def collect_lens_scores(db: Session, user_id: UUID, *, now: datetime | None = None) -> tuple[list[LensRow], int]:
    """Returns (rows, universe_count). ``rows`` has one entry per instrument in the user's master
    universe that has ANY completed research brief yet (stale or not - staleness is flagged, never
    silently dropped, same discipline as the rest of this codebase). ``universe_count`` is the full
    master-universe size, so a caller can report researched_count/universe_count honestly rather
    than hiding how much of the universe is actually rankable on a given day.
    """
    now = now or datetime.now(timezone.utc)
    from app.services.research_report import STALE_GRACE, session_cutoff
    cutoff = session_cutoff(now, STALE_GRACE)
    universe = lab.master_instruments(db, user_id)
    rows: list[LensRow] = []
    for inst in universe:
        found = latest_brief(db, user_id, inst.id)
        if found is None:
            continue
        _run, brief = found
        assessment = (brief.sections or {}).get("assessment") or {}
        components = assessment.get("components") or {}
        scores: dict[str, float | None] = {}
        for lens in LENS_COLUMNS:
            comp = components.get(lens) or {}
            scores[lens] = float(comp["score"]) if comp.get("status") == "scored" and comp.get("score") is not None else None
        scored_count = sum(1 for v in scores.values() if v is not None)
        created = brief.created_at if brief.created_at.tzinfo else brief.created_at.replace(tzinfo=timezone.utc)
        rows.append(LensRow(
            instrument_id=inst.id, symbol=inst.symbol, scores=scores,
            coverage=scored_count / len(LENS_COLUMNS), brief_created_at=brief.created_at,
            stale=created < cutoff,                     # counted in trading sessions, so a weekend does not make Friday's research stale
        ))
    return rows, len(universe)
