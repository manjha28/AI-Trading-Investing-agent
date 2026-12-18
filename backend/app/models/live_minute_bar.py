"""1-minute candles built from Dhan's live market feed socket for the zone board's stocks, so the board and its chart need not wait for Dhan's candle API.
One row per instrument and minute (minute = the candle's start, UTC). ``complete`` is true once the minute has ended and the feed saw the stock trade before it
began, so its open and volume are known; only complete rows are used by the board, and an official Dhan candle for the same minute always replaces it.
Rows older than a few days are deleted at the start of each session. Additive (migration 0105)."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Numeric, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class LiveMinuteBar(Base):
    __tablename__ = "live_minute_bars"

    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    minute: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
