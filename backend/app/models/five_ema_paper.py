"""Signals of the frozen 5 EMA short paper test. Paper only: no column here can switch anything live. Kept apart from every real and live table."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class FiveEmaFrozenSignal(Base):
    """One signal of one variant (5R or 6R), filled or not. Prices are public Delta prices; bps figures are hypothetical."""
    __tablename__ = "five_ema_frozen_signals"
    __table_args__ = (UniqueConstraint("user_id", "variant", "signal_time", name="uq_five_ema_frozen_signal"), Index("ix_five_ema_frozen_user", "user_id", "variant", "signal_time"))

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    variant: Mapped[str] = mapped_column(String(4), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    signal_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)       # open of the signal candle
    entry_level: Mapped[Decimal] = mapped_column(Numeric(28, 10), nullable=False)                 # the signal candle's low
    fill_price: Mapped[Decimal | None] = mapped_column(Numeric(28, 10))
    stop_price: Mapped[Decimal] = mapped_column(Numeric(28, 10), nullable=False)
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(28, 10))
    status: Mapped[str] = mapped_column(String(24), nullable=False)       # closed | open | not_triggered | position_open
    exit_reason: Mapped[str | None] = mapped_column(String(12))
    entry_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(28, 10))
    gross_bps: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    net_bps_1: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))     # taker fee both ways (with GST) and 1 bp entry slippage
    net_bps_2: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))     # the same with 2 bp
    r_multiple: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))    # gross, on the actual entry-to-stop distance
