"""Nightly ML screener output (filtration, not prediction - see docs/ml-screener-methodology.md).

Revision ID: 0088_ml_screener_ranks
Revises: 0087_ml_scanner_scores

Additive: one new table; nothing existing is changed. Deliberately distinct naming from
ml_scanner_daily_scores (no buy_probability-shaped column here, only composite_score/rank).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0088_ml_screener_ranks"
down_revision: Union[str, None] = "0087_ml_scanner_scores"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON_DOC = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "ml_screener_ranks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("instrument_id", sa.Uuid(), nullable=False),
        sa.Column("scan_date", sa.Date(), nullable=False),
        sa.Column("weighting_version", sa.String(32), nullable=False),
        sa.Column("data_variant", sa.String(32), nullable=False),
        sa.Column("model_version", sa.String(32), nullable=False),
        sa.Column("composite_score", sa.Numeric(8, 4), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("lens_breakdown", JSON_DOC, nullable=False),
        sa.Column("coverage", sa.Numeric(4, 3), nullable=False),
        sa.Column("archetype", sa.String(32), nullable=True),
        sa.Column("brief_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "instrument_id", "scan_date", "weighting_version", "data_variant", name="uq_ml_screener_rank"),
    )
    op.create_index("ix_ml_screener_scan_date", "ml_screener_ranks", ["user_id", "scan_date"])


def downgrade() -> None:
    op.drop_index("ix_ml_screener_scan_date", table_name="ml_screener_ranks")
    op.drop_table("ml_screener_ranks")
