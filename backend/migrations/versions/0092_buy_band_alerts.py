"""Buy band price alerts: one row per stock and session when its price first trades inside the buy band, and one per session for the 3:15 PM summary.

Revision ID: 0092_buy_band_alerts
Revises: 0091_ipo_analyser

Additive: one new table; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0092_buy_band_alerts"
down_revision: Union[str, None] = "0091_ipo_analyser"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MONEY = sa.Numeric(24, 4)


def upgrade() -> None:
    op.create_table(
        "buy_band_alerts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("dedupe_key", sa.String(96), nullable=False),
        sa.Column("instrument_id", sa.Uuid(), nullable=True),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("horizon", sa.String(12), nullable=True),
        sa.Column("price", MONEY, nullable=True),
        sa.Column("band_low", MONEY, nullable=True),
        sa.Column("band_high", MONEY, nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("telegram_sent", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "dedupe_key", name="uq_buy_band_alerts_user_key"),
    )
    op.create_index("ix_buy_band_alerts_user_day", "buy_band_alerts", ["user_id", "session_date"])


def downgrade() -> None:
    op.drop_index("ix_buy_band_alerts_user_day", table_name="buy_band_alerts")
    op.drop_table("buy_band_alerts")
