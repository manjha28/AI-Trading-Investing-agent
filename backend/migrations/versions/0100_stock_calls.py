"""Locked buy calls and their lifecycle settings.

Revision ID: 0100_stock_calls
Revises: 0099_daily_bars_from_minutes

Additive: two new tables; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0100_stock_calls"
down_revision: Union[str, None] = "0099_daily_bars_from_minutes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "stock_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("instrument_id", sa.Uuid(), nullable=False),
        sa.Column("horizon", sa.String(12), nullable=False),
        sa.Column("called_on", sa.Date(), nullable=False),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="report"),
        sa.Column("levels", JSON, nullable=False),
        sa.Column("planned_entry", sa.Numeric(24, 4), nullable=False),
        sa.Column("zone_low", sa.Numeric(24, 4)),
        sa.Column("zone_high", sa.Numeric(24, 4)),
        sa.Column("stop", sa.Numeric(24, 4), nullable=False),
        sa.Column("target1", sa.Numeric(24, 4), nullable=False),
        sa.Column("target2", sa.Numeric(24, 4)),
        sa.Column("entry_by", sa.Date()),
        sa.Column("status", sa.String(16), nullable=False, server_default="waiting"),
        sa.Column("filled_on", sa.Date()),
        sa.Column("entry_price", sa.Numeric(24, 4)),
        sa.Column("booked_on", sa.Date()),
        sa.Column("exit_on", sa.Date()),
        sa.Column("exit_price", sa.Numeric(24, 4)),
        sa.Column("return_pct", sa.Numeric(12, 4)),
        sa.Column("result", sa.String(12)),
        sa.Column("cool_until", sa.Date()),
        sa.Column("notes", JSON, nullable=False),
        sa.Column("last_price", sa.Numeric(24, 4)),
        sa.Column("last_price_on", sa.Date()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["instrument_id"], ["instruments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "instrument_id", "horizon", "called_on", name="uq_stock_calls_user_inst_h_day"),
    )
    op.create_index("ix_stock_calls_user_status", "stock_calls", ["user_id", "status"])
    op.create_index("ix_stock_calls_user_inst", "stock_calls", ["user_id", "instrument_id"])
    op.create_table(
        "call_book_settings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("horizon", sa.String(12), nullable=False),
        sa.Column("settings", JSON, nullable=False),
        sa.Column("measured", JSON, nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("horizon", name="uq_call_book_settings_horizon"),
    )


def downgrade() -> None:
    op.drop_table("call_book_settings")
    op.drop_index("ix_stock_calls_user_inst", table_name="stock_calls")
    op.drop_index("ix_stock_calls_user_status", table_name="stock_calls")
    op.drop_table("stock_calls")
