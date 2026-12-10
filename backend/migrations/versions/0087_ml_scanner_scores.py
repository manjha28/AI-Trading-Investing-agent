"""Daily ML scanner output, shadow mode (additive: one new table).

Revision ID: 0087_ml_scanner_scores
Revises: 0086_order_block_alerts_sent
"""
from alembic import op
import sqlalchemy as sa

revision = "0087_ml_scanner_scores"
down_revision = "0086_order_block_alerts_sent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ml_scanner_daily_scores",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("instrument_id", sa.Uuid(), sa.ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scan_date", sa.Date(), nullable=False),
        sa.Column("model_version", sa.String(32), nullable=False),
        sa.Column("buy_probability", sa.Numeric(6, 5)),
        sa.Column("multibagger_probability", sa.Numeric(6, 5)),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("feature_coverage", sa.String(16), nullable=False),  # "full" or "partial" (NaN features present)
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("instrument_id", "scan_date", "model_version", name="uq_ml_scanner_score"),
    )
    op.create_index("ix_ml_scanner_scan_date", "ml_scanner_daily_scores", ["scan_date"])


def downgrade() -> None:
    op.drop_index("ix_ml_scanner_scan_date", table_name="ml_scanner_daily_scores")
    op.drop_table("ml_scanner_daily_scores")
