"""A daily candle built from the session's 1-minute candles because Dhan had not published the daily candle yet (owner ask, 15 Dec 2026). The marker lets a later run
replace the built candle with Dhan's own daily candle (the official close) once it is published. Additive (migration 0099)."""
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import Date, DateTime, ForeignKey, Integer, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DailyBarFromMinutes(Base):
    __tablename__ = "daily_bars_from_minutes"
    __table_args__ = (UniqueConstraint("instrument_id", "session_date", name="uq_daily_bars_from_minutes_inst_day"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False)
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    minute_bars: Mapped[int] = mapped_column(Integer, nullable=False)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    replace_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
