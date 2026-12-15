"""Zone board: the latest live price per stock from Dhan's live market feed socket.

Revision ID: 0096_live_quote_latest
Revises: 0095_quote_depth_latest

Additive: one new table; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0096_live_quote_latest"
down_revision: Union[str, None] = "0095_quote_depth_latest"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "live_quote_latest",
        sa.Column("instrument_id", sa.Uuid(), nullable=False),
        sa.Column("last_price", sa.Numeric(24, 4), nullable=False),
        sa.Column("last_trade_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("day_open", sa.Numeric(24, 4), nullable=True),
        sa.Column("day_high", sa.Numeric(24, 4), nullable=True),
        sa.Column("day_low", sa.Numeric(24, 4), nullable=True),
        sa.Column("day_volume", sa.BigInteger(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("instrument_id"),
    )


def downgrade() -> None:
    op.drop_table("live_quote_latest")
