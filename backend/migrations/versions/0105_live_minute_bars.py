"""Zone board: 1-minute candles built from Dhan's live market feed socket.

Revision ID: 0105_live_minute_bars
Revises: 0104_isin_links

Additive: one new table; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0105_live_minute_bars"
down_revision: Union[str, None] = "0104_isin_links"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "live_minute_bars",
        sa.Column("instrument_id", sa.Uuid(), nullable=False),
        sa.Column("minute", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(24, 4), nullable=False),
        sa.Column("high", sa.Numeric(24, 4), nullable=False),
        sa.Column("low", sa.Numeric(24, 4), nullable=False),
        sa.Column("close", sa.Numeric(24, 4), nullable=False),
        sa.Column("volume", sa.BigInteger(), nullable=True),
        sa.Column("complete", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("instrument_id", "minute"),
    )
    op.create_index("ix_live_minute_bars_minute", "live_minute_bars", ["minute"])


def downgrade() -> None:
    op.drop_index("ix_live_minute_bars_minute", table_name="live_minute_bars")
    op.drop_table("live_minute_bars")
