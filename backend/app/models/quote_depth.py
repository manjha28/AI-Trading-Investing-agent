"""Latest best bid and ask per stock, from Dhan's market quote (market data, not per user). One row per instrument, replaced on each capture during the session.
Additive (migration 0095; levels 0097). Written every second from the live feed socket (Full mode) during the session; the 2-minute quote request is the fallback. A missing side stays NULL: unknown is never stored as zero."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Numeric, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class QuoteDepth(Base):
    __tablename__ = "quote_depth_latest"

    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_trade_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bid: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    bid_qty: Mapped[int | None] = mapped_column(BigInteger)
    ask: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    ask_qty: Mapped[int | None] = mapped_column(BigInteger)
    total_buy_qty: Mapped[int | None] = mapped_column(BigInteger)          # all pending buy orders in the book, as Dhan reports it
    total_sell_qty: Mapped[int | None] = mapped_column(BigInteger)
    levels: Mapped[list | None] = mapped_column(JSON)                      # migration 0097: the five best bid and ask levels from the live feed (price, quantity, orders), best first
