"""GET /api/v1/ipos and /api/v1/ipos/{issue_id}: the IPO analyser page. Read only (no route here fetches from NSE or applies for anything); every answer carries the
disclaimer. Signed in and email verified. IPO data is shared market data, so it is not filtered per owner."""
from __future__ import annotations

import threading
import time
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.research import require_verified_session
from app.db import get_db
from app.models import UserSession

router = APIRouter(prefix="/ipos", tags=["ipos"])
PAGE_TTL_SECONDS = 60.0         # the IPO data changes at most every 30 minutes (bid readings) or once in the evening; one build serves every visit for a minute
_cache: dict[Any, tuple[float, Any]] = {}
_cache_lock = threading.Lock()
_build_locks: dict[Any, threading.Lock] = {}


def _cached(key: Any, build: Any) -> Any:
    """One build per key per minute: visits in between get the same answer, and visits that arrive while it is being built wait for that build instead of starting
    their own (the page reads many tables and scores every open issue)."""
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < PAGE_TTL_SECONDS:
            return hit[1]
        lock = _build_locks.setdefault(key, threading.Lock())
    with lock:
        with _cache_lock:
            hit = _cache.get(key)
            if hit and time.monotonic() - hit[0] < PAGE_TTL_SECONDS:
                return hit[1]
        value = build()
        with _cache_lock:
            if len(_cache) > 200:
                _cache.clear()
            _cache[key] = (time.monotonic(), value)
        return value


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


@router.get("")
def list_ipos(_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.research.ipo import service
    return _cached("page", lambda: service.page(db))


@router.get("/{issue_id}")
def get_ipo(issue_id: UUID, _session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.research.ipo import service
    out = _cached(("detail", issue_id), lambda: service.detail(db, issue_id))
    if out is None:
        raise HTTPException(status_code=404, detail="IPO not found")
    return out


@router.get("/{issue_id}/document-text")
def get_document_text(issue_id: UUID, kind: str = Query("rhp", pattern="^(rhp|prospectus|drhp|allotment_notice)$"), start: int = Query(1, ge=1),
                      end: int | None = Query(None, ge=1), find: str | None = Query(None, min_length=2, max_length=80),
                      _session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The page text of an issue's kept offer document (up to 15 pages a call, and the pages that hold ``find``), to check a reading against the document."""
    from app.research.ipo import service
    out = service.document_text(db, issue_id, kind, start=start, end=end, find=find)
    if out is None:
        raise HTTPException(status_code=404, detail="No such document for this IPO")
    return out
