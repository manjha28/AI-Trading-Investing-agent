"""Latest live price per stock from Dhan's live market feed socket (Quote mode): last traded price and time, the day's open, high, low and cumulative volume.
One row per instrument, replaced every few seconds during the session by the zone feed. Additive (migration 0096). Nothing is stored for a stock with no trade yet."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Numeric, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class LiveQuote(Base):
    __tablename__ = "live_quote_latest"

    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    last_price: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    last_trade_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    day_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    day_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    day_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    day_volume: Mapped[int | None] = mapped_column(BigInteger)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
