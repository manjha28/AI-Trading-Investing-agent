"""Decision log (owner, 17 Dec 2026): every engine's decision for every researched stock, horizon and session, written once and never changed, so the engines can be
compared on what they said at the time. V1 (horizon scoring), V2 (factor rank), V3 (nightly stock verdict), V4 (the combined engine) and V5 are each their own rows.
Separate from the call book, which records only the buys that were shown and followed. Additive (migration 0102)."""
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import Date, DateTime, Float, ForeignKey, Index, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import JSON_DOCUMENT


class EngineDecision(Base):
    __tablename__ = "engine_decisions"
    __table_args__ = (UniqueConstraint("user_id", "instrument_id", "as_of", "horizon", "engine", name="uq_engine_decisions_key"),
                      Index("ix_engine_decisions_user_day", "user_id", "as_of"), Index("ix_engine_decisions_engine_day", "engine", "as_of"))

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)                     # the session whose close the research used
    horizon: Mapped[str] = mapped_column(String(12), nullable=False)
    engine: Mapped[str] = mapped_column(String(8), nullable=False)                # v1 / v2 / v3 / v4 / v5
    version: Mapped[str | None] = mapped_column(String(40))
    decision: Mapped[str | None] = mapped_column(String(20))                      # the engine's own word (BUY / buy_now / watch ...); None when it gave none
    score: Mapped[float | None] = mapped_column(Float)                            # its own score or confidence (0-100), when it has one
    detail: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False, default=dict)   # levels and reasons as the engine gave them (no odds)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
