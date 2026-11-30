"""Signals of frozen multi-coin paper tests. Paper only: nothing here can switch anything live."""
from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CryptoPaperSignal(Base):
    __tablename__ = "crypto_paper_signals"
    __table_args__ = (UniqueConstraint("user_id", "strategy", "symbol", "signal_time", name="uq_crypto_paper_signal"), Index("ix_crypto_paper_user", "user_id", "strategy", "signal_time"))

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    signal_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)           # closed | open | not_triggered | position_open
    entry_level: Mapped[Decimal] = mapped_column(Numeric(28, 10), nullable=False)
    stop_price: Mapped[Decimal] = mapped_column(Numeric(28, 10), nullable=False)
    fill_price: Mapped[Decimal | None] = mapped_column(Numeric(28, 10))
    target_price: Mapped[Decimal | None] = mapped_column(Numeric(28, 10))
    slippage_bps: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))      # the modelled slippage a side, fixed at the signal
    entry_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(28, 10))
    exit_reason: Mapped[str | None] = mapped_column(String(12))
    gross_bps: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    net_bps: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
