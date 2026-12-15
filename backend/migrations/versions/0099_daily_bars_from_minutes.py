"""Daily candles built from 1-minute candles while Dhan has not published the day's daily candle yet; the marker lets a later run swap in Dhan's own candle.

Revision ID: 0099_daily_bars_from_minutes
Revises: 0098_ipo_verdict_track

Additive: one new table; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0099_daily_bars_from_minutes"
down_revision: Union[str, None] = "0098_ipo_verdict_track"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "daily_bars_from_minutes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("instrument_id", sa.Uuid(), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("minute_bars", sa.Integer(), nullable=False),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("replace_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instrument_id", "session_date", name="uq_daily_bars_from_minutes_inst_day"),
    )


def downgrade() -> None:
    op.drop_table("daily_bars_from_minutes")
