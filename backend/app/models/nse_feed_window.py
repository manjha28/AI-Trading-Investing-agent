"""Which date windows of an NSE market-wide feed were fetched, and how each fetch ended (17 Dec 2026). The announcements feed lists every company,
so a window fetched in full covers every stock for those dates; a failed window is a gap until a later fetch of the same dates succeeds.
V5 reads the unbroken run of fetched windows up to today as the period its governance check covers. Additive (migration 0103)."""
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import Date, DateTime, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class NseFeedWindow(Base):
    __tablename__ = "nse_feed_windows"
    __table_args__ = (Index("ix_nse_feed_windows_feed_status", "feed", "status", "window_start"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    feed: Mapped[str] = mapped_column(String(32), nullable=False)                 # announcements
    window_start: Mapped[date] = mapped_column(Date, nullable=False)
    window_end: Mapped[date] = mapped_column(Date, nullable=False)                # inclusive
    status: Mapped[str] = mapped_column(String(12), nullable=False)               # ok | failed
    records: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(200))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
