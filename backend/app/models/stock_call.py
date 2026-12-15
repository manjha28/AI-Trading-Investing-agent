"""Locked buy calls (owner ask, 15 Dec 2026): the first time a stock is shown as a buy on a horizon, its entry band, stop and targets are frozen in one call row and the
call is followed to its end (target, stop, entry window passed, time up or an early exit on a hard reason). A later nightly verdict never rewrites an open call: a changed
view is added as a dated note. Closed calls stay as the permanent record. The settings row holds each horizon's lifecycle settings, measured on the server.
Additive (migration 0100)."""
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import Date, DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import JSON_DOCUMENT


class StockCall(Base):
    __tablename__ = "stock_calls"
    __table_args__ = (UniqueConstraint("user_id", "instrument_id", "horizon", "called_on", name="uq_stock_calls_user_inst_h_day"),
                      Index("ix_stock_calls_user_status", "user_id", "status"), Index("ix_stock_calls_user_inst", "user_id", "instrument_id"))

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False)
    horizon: Mapped[str] = mapped_column(String(12), nullable=False)
    called_on: Mapped[date] = mapped_column(Date, nullable=False)                 # the session whose close the call was made on
    called_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)              # buy_now / buy_on_trigger when called
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="report")   # report (shown on the page) or history (rebuilt from stored verdicts)
    levels: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)           # the levels exactly as shown when called (frozen)
    planned_entry: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    zone_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    zone_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    stop: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    target1: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    target2: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    entry_by: Mapped[date | None] = mapped_column(Date)                           # the last session the entry may fill on
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="waiting")
    filled_on: Mapped[date | None] = mapped_column(Date)
    entry_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    booked_on: Mapped[date | None] = mapped_column(Date)                          # first target reached with a second target still ahead (part booked, stop to entry)
    exit_on: Mapped[date | None] = mapped_column(Date)
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    return_pct: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    result: Mapped[str | None] = mapped_column(String(12))                         # right / wrong / no_trade once closed
    cool_until: Mapped[date | None] = mapped_column(Date)                         # no new call on this stock and horizon before this day
    notes: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False, default=list)   # dated review / warning / add / reduce notes
    last_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    last_price_on: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CallBookSettings(Base):
    __tablename__ = "call_book_settings"
    __table_args__ = (UniqueConstraint("horizon", name="uq_call_book_settings_horizon"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    horizon: Mapped[str] = mapped_column(String(12), nullable=False)
    settings: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)
    measured: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)         # what the choice rests on (server-side only; never sent to the page)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
