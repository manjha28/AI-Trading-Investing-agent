"""GET /api/v1/ipos and /api/v1/ipos/{issue_id}: the IPO analyser page. Read only (no route here fetches from NSE or applies for anything); every answer carries the
disclaimer. Signed in and email verified. IPO data is shared market data, so it is not filtered per owner."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.research import require_verified_session
from app.db import get_db
from app.models import UserSession

router = APIRouter(prefix="/ipos", tags=["ipos"])


@router.get("")
def list_ipos(_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.research.ipo import service
    return service.page(db)


@router.get("/{issue_id}")
def get_ipo(issue_id: UUID, _session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.research.ipo import service
    out = service.detail(db, issue_id)
    if out is None:
        raise HTTPException(status_code=404, detail="IPO not found")
    return out
