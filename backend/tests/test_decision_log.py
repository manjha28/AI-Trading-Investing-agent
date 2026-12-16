"""Decision log: every engine's decision per stock, horizon and session, written once (owner, 17 Dec 2026). TEST DATA only."""
from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Instrument, User
from app.models.engine_decision import EngineDecision
from app.services import decision_log

NOW = datetime(2026, 12, 17, 14, 0, tzinfo=timezone.utc)
DAY = date(2026, 12, 16)
SECTIONS = {"assessment": {"version": "v1-test", "horizons": {"swing": {"recommendation": "BUY", "score": 71}, "positional": {"recommendation": "HOLD", "score": 50}}},
            "factor_rank": {"version": "fr-test", "horizons": {"swing": {"status": "available", "percentile": 82.0}}},
            "engine_v5": {"horizons": {"swing": {"version": "engine-v5-test", "decision": "watch", "confidence": 48.0, "why": ["x"], "_internal": {"q": 1},
                                                 "levels": {"planned_entry": 10, "timing": {"target": {"sessions": 5, "chance_pct": 60}, "stop": {"sessions": 3}, "chance_pct": 60}}}}}}


def _world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = Session(engine)
    user = User(id=uuid4(), email=f"{uuid4()}@example.invalid", password_hash="x", email_verified=True, created_at=NOW)
    inst = Instrument(id=uuid4(), symbol="TESTCO", display_name="Test Co", asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                      is_synthetic=False, relink_required=False, created_at=NOW)
    db.add_all([user, inst])
    db.commit()
    return db, user, inst


def test_every_engine_is_its_own_row_and_internal_parts_stay_out():
    items = decision_log.items_for("i", DAY, SECTIONS, {"swing": {"verdict": "buy_on_trigger", "evidence": {"score": 64}, "model_version": "stock-verdict-test"}},
                                   {"version": "engine-v4-test", "horizons": {"swing": {"decision": "buy_on_trigger", "confidence": 61}}})
    swing = {it["engine"]: it for it in items if it["horizon"] == "swing"}
    assert set(swing) == {"v1", "v2", "v3", "v4", "v5"}
    assert (swing["v1"]["decision"], swing["v2"]["score"], swing["v3"]["decision"], swing["v4"]["score"]) == ("BUY", 82.0, "buy_on_trigger", 61.0)
    assert "_internal" not in str(swing["v5"]["detail"]) and "chance_pct" not in str(swing["v5"]["detail"])
    assert swing["v3"]["version"] == "stock-verdict-test"


def test_a_decision_is_written_once_and_never_changed():
    db, user, inst = _world()
    decision_log._SEEN.clear()
    items = decision_log.items_for(inst.id, DAY, SECTIONS, {}, None)
    assert decision_log.record(db, user.id, items, NOW) == len(items) > 0
    later = decision_log.items_for(inst.id, DAY, {**SECTIONS, "assessment": {"horizons": {"swing": {"recommendation": "AVOID", "score": 10}}}}, {}, None)
    decision_log._SEEN.clear()                                                # a new process: the database itself refuses a second write
    assert decision_log.record(db, user.id, later, NOW) == 0
    v1 = db.scalar(select(EngineDecision).where(EngineDecision.engine == "v1", EngineDecision.horizon == "swing"))
    assert v1.decision == "BUY"
