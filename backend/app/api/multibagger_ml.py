"""GET /research/multibagger-ml: the ML multibagger scanner's state, its walk-forward test and (once a model exists) today's top scores in the owner's universe.
Read-only, learning mode: nothing else in the app uses these scores. Decision support, not investment advice."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.research import require_verified_session
from app.db import get_db
from app.models import UserSession

router = APIRouter(prefix="/research", tags=["research"])
DISCLAIMER = "Hypothetical research in learning mode. Decision support, not investment advice."


@router.get("/multibagger-ml")
def get_multibagger_ml(limit: int = Query(default=30, ge=1, le=200), _session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.research.multibagger_ml import scanner
    return {**scanner.today(db, _session.user_id, limit=limit), "disclaimer": DISCLAIMER}
