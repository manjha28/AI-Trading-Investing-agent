"""Shared precomputed boards (market data, not per user), stored so a restart or a second web worker serves the last built copy at once instead of
rebuilding it inside a request. One row per board kind, replaced on each build. Additive (migration 0090)."""
from datetime import datetime

from sqlalchemy import DateTime, Float, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import JSON_DOCUMENT


class ComputedBoard(Base):
    __tablename__ = "computed_boards"

    kind: Mapped[str] = mapped_column(String(32), primary_key=True)        # e.g. "zone_board"
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    build_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    payload: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)
