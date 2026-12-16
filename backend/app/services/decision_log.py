"""Decision log writer (owner, 17 Dec 2026): what every engine said for a researched stock on the session its research used, written once and never changed.

Built from what the Daily report already reads (the research brief and the nightly stock verdict); nothing is recomputed. A stock researched on an old close is not
logged (its decision is not today's). Never raises: the report is built either way."""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select

logger = logging.getLogger(__name__)

HORIZONS = ("swing", "positional", "long_term")
_SEEN: set[tuple[str, str, str, str, str]] = set()          # keys already written in this process (the report is built many times a day)


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def items_for(instrument_id: Any, as_of: date, sections: dict[str, Any], v3: dict[str, dict[str, Any]], v4: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One stock's rows: V1 horizon scoring, V2 factor rank, V3 nightly verdict, V4 combined engine and V5, each per horizon."""
    from app.services import engine_v5
    out: list[dict[str, Any]] = []

    def add(h: str, engine: str, version: str | None, decision: Any, score: Any, detail: dict[str, Any] | None = None) -> None:
        if decision is None and score is None:
            return
        out.append({"instrument_id": instrument_id, "as_of": as_of, "horizon": h, "engine": engine, "version": version, "decision": None if decision is None else str(decision)[:20],
                    "score": _num(score), "detail": detail or {}})
    v1 = (sections.get("assessment") or {}).get("horizons") or {}
    v2 = (sections.get("factor_rank") or {}).get("horizons") or {}
    v5 = engine_v5.public(sections.get("engine_v5")) or {}
    for h in HORIZONS:
        a = v1.get(h) or {}
        add(h, "v1", (sections.get("assessment") or {}).get("version"), a.get("recommendation"), a.get("score"), {"confidence": a.get("confidence")})
        f = v2.get(h) or {}
        if f.get("status") == "available":
            add(h, "v2", (sections.get("factor_rank") or {}).get("version"), "rank", f.get("percentile"))
        s = v3.get(h) or {}
        add(h, "v3", s.get("model_version"), s.get("verdict"), ((s.get("evidence") or {}).get("score")), {"veto": s.get("veto"), "grade": s.get("grade")})
        e = ((v4 or {}).get("horizons") or {}).get(h) or {}
        add(h, "v4", (v4 or {}).get("version"), e.get("decision"), e.get("confidence"))
        n = (v5.get("horizons") or {}).get(h) or {}
        add(h, "v5", n.get("version"), n.get("decision"), n.get("confidence"),
            {k: n.get(k) for k in ("levels", "why", "flags", "warnings", "notes", "sell_triggers", "quality", "fair_value") if n.get(k)})
    return out


def record(db: Any, user_id: Any, items: list[dict[str, Any]], now: datetime | None = None) -> int:
    """Insert the rows not written yet (first write wins; an existing row is never changed). Returns how many were added."""
    from app.models.engine_decision import EngineDecision
    now = now or datetime.now(timezone.utc)
    key = lambda it: (str(user_id), str(it["instrument_id"]), it["as_of"].isoformat(), it["horizon"], it["engine"])  # noqa: E731
    todo = [it for it in items if key(it) not in _SEEN]
    if not todo:
        return 0
    try:
        days = {it["as_of"] for it in todo}
        have = {(str(user_id), str(i), d.isoformat(), h, e) for i, d, h, e in db.execute(
            select(EngineDecision.instrument_id, EngineDecision.as_of, EngineDecision.horizon, EngineDecision.engine).where(
                EngineDecision.user_id == user_id, EngineDecision.as_of.in_(list(days)))).all()}
        _SEEN.update(have)
        new = [it for it in todo if key(it) not in have]
        if new:
            db.add_all([EngineDecision(user_id=user_id, instrument_id=it["instrument_id"], as_of=it["as_of"], horizon=it["horizon"], engine=it["engine"],
                                       version=it["version"], decision=it["decision"], score=it["score"], detail=it["detail"], recorded_at=now) for it in new])
            db.commit()
        _SEEN.update(key(it) for it in new)
        if len(_SEEN) > 200_000:
            _SEEN.clear()
        return len(new)
    except Exception as exc:  # noqa: BLE001 - not migrated yet, or a race with another process: the report goes on
        db.rollback()
        logger.warning("decision_log_failed error_class=%s", type(exc).__name__)
        return 0
