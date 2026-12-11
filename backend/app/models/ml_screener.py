"""Nightly ML screener output (filtration, not prediction - see docs/ml-screener-methodology.md),
one row per owner, instrument, day, weighting variant and data variant. Deliberately distinct
naming from app/models stock_verdict.py's StockVerdict and the ml_scanner_daily_scores table: no
buy_probability-shaped column exists here, only composite_score/rank, since this feature ranks
today's universe against itself and makes no forward claim. Additive (migration 0088)."""
from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import JSON_DOCUMENT


class MlScreenerRank(Base):
    __tablename__ = "ml_screener_ranks"
    __table_args__ = (
        UniqueConstraint("user_id", "instrument_id", "scan_date", "weighting_version", "data_variant", name="uq_ml_screener_rank"),
        Index("ix_ml_screener_scan_date", "user_id", "scan_date"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False)
    scan_date: Mapped[date] = mapped_column(Date, nullable=False)
    weighting_version: Mapped[str] = mapped_column(String(32), nullable=False)   # e.g. "equal-v1", "pc1-v1", "inverse_variance-v1"
    data_variant: Mapped[str] = mapped_column(String(32), nullable=False)       # "full" | "technical_fundamental" | "coverage_adjusted"
    model_version: Mapped[str] = mapped_column(String(32), nullable=False)
    composite_score: Mapped[float | None] = mapped_column(Numeric(8, 4))        # a weighted sum of z-scores, NOT 0-100-bounded
    rank: Mapped[int | None] = mapped_column(Integer)                           # 1 = highest composite_score that day/weighting/variant
    lens_breakdown: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)  # {lens: {raw_score, zscore, weight_used}}
    coverage: Mapped[float] = mapped_column(Numeric(4, 3), nullable=False)      # fraction of active lenses scored for this instrument
    archetype: Mapped[str | None] = mapped_column(String(32))                   # reserved for phase-2 k-means labeling; NULL until that ships
    brief_created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
