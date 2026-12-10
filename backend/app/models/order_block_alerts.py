from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class OrderBlockAlertSent(Base):
    """One row per order-block Telegram alert actually sent. Dedup lives here, not in a file, because the
    only volume mounted into the api container is read-only - a file there never persists across a restart."""
    __tablename__ = "order_block_alerts_sent"
    __table_args__ = (UniqueConstraint("symbol", "direction", "impulse_time", name="uq_order_block_alert_sent"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    direction: Mapped[int] = mapped_column(Integer, nullable=False)
    impulse_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
