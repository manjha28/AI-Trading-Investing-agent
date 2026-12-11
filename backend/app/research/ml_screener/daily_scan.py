"""Nightly: compute the ML screener ranking for a user, across all weighting/data variants, and
persist to ml_screener_ranks (migration 0088). Called from app/research_daily.py's
_blue_sky_review_once_a_day hook, same place as multibagger_loader.log_nightly and
stock_verdict.log_nightly - runs regardless of any UI flag, since this feature ships visible by
default (no gating decision was needed, unlike the shadow-mode features it sits alongside).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models.ml_screener import MlScreenerRank
from app.research.ml_screener.data_variants import DATA_VARIANTS
from app.research.ml_screener.screen import MODEL_VERSION, run_screen
from app.research.ml_screener.weights import WEIGHTING_VARIANTS

logger = logging.getLogger(__name__)


def run_and_store(db: Session, user_id: UUID, *, now: datetime | None = None) -> int:
    """Computes every (weighting, data_variant) combination and replaces today's rows for this
    user (idempotent - safe to call more than once a day, e.g. the live-request fallback in the
    API racing the nightly job). Commits after each combination rather than batching all nine into
    one transaction: a delete-then-insert of the SAME combination's rows must be visible to the
    unique constraint before the next combination's own delete/insert runs, and a long-lived
    transaction here would also hold a lock across the whole scan needlessly. Returns the number
    of rows written."""
    now = now or datetime.now(timezone.utc)
    today = now.date()
    written = 0
    for weighting in WEIGHTING_VARIANTS:
        for data_variant in DATA_VARIANTS:
            result = run_screen(db, user_id, weighting=weighting, data_variant=data_variant, now=now)
            db.execute(delete(MlScreenerRank).where(
                MlScreenerRank.user_id == user_id,
                MlScreenerRank.scan_date == today,
                MlScreenerRank.weighting_version == result["weighting_version"],
                MlScreenerRank.data_variant == data_variant,
            ))
            for item in result["items"]:
                db.add(MlScreenerRank(
                    id=uuid4(), user_id=user_id, instrument_id=item["instrument_id"], scan_date=today,
                    weighting_version=result["weighting_version"], data_variant=data_variant,
                    model_version=MODEL_VERSION, composite_score=item["composite_score"], rank=item["rank"],
                    lens_breakdown=item["lens_breakdown"], coverage=item["coverage"], archetype=None,
                    brief_created_at=item["brief_created_at"], created_at=now,
                ))
                written += 1
            db.commit()
    return written


def log_nightly(db: Session, user_id: UUID) -> None:
    try:
        written = run_and_store(db, user_id)
        logger.info("ml_screener_nightly user_id=%s rows=%d", user_id, written)
    except Exception as exc:  # noqa: BLE001 - one user's failure must not stop the nightly loop
        db.rollback()
        logger.warning("ml_screener_nightly_failed user_id=%s error_class=%s", user_id, type(exc).__name__)
