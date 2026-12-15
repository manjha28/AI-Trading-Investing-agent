"""Zone board: the latest best bid and ask per stock from Dhan's market quote.

Revision ID: 0095_quote_depth_latest
Revises: 0094_ipo_exchange

Additive: one new table; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0095_quote_depth_latest"
down_revision: Union[str, None] = "0094_ipo_exchange"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "quote_depth_latest",
        sa.Column("instrument_id", sa.Uuid(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_trade_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("bid", sa.Numeric(24, 4), nullable=True),
        sa.Column("bid_qty", sa.BigInteger(), nullable=True),
        sa.Column("ask", sa.Numeric(24, 4), nullable=True),
        sa.Column("ask_qty", sa.BigInteger(), nullable=True),
        sa.Column("total_buy_qty", sa.BigInteger(), nullable=True),
        sa.Column("total_sell_qty", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("instrument_id"),
    )


def downgrade() -> None:
    op.drop_table("quote_depth_latest")
