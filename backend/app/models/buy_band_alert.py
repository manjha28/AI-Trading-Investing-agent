"""Buy band price alerts sent by Telegram (owner ask, 14 Dec 2026): one row the first time a stock trades inside its buy band on a session, and one row for the
3:15 PM summary. The rows stop a repeat after a restart. Additive (migration 0092)."""
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class BuyBandAlert(Base):
    __tablename__ = "buy_band_alerts"
    __table_args__ = (UniqueConstraint("user_id", "dedupe_key", name="uq_buy_band_alerts_user_key"), Index("ix_buy_band_alerts_user_day", "user_id", "session_date"))

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)                 # "band" (a stock entered its buy band) or "summary" (the 3:15 PM table)
    dedupe_key: Mapped[str] = mapped_column(String(96), nullable=False)
    instrument_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"))
    symbol: Mapped[str | None] = mapped_column(String(32))
    horizon: Mapped[str | None] = mapped_column(String(12))
    price: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))                 # the traded price that was inside the band
    band_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    band_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    telegram_sent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
