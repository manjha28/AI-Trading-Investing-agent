"""Signals of the frozen 5 EMA short paper test (additive: one new table).

Revision ID: 0083_five_ema_frozen
Revises: 0082_daily_bars_cover
"""
from alembic import op
import sqlalchemy as sa

revision = "0083_five_ema_frozen"
down_revision = "0082_daily_bars_cover"
branch_labels = None
depends_on = None

PRICE, BPS = sa.Numeric(28, 10), sa.Numeric(18, 6)


def upgrade() -> None:
    op.create_table(
        "five_ema_frozen_signals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("variant", sa.String(4), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("signal_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("entry_level", PRICE, nullable=False),
        sa.Column("fill_price", PRICE),
        sa.Column("stop_price", PRICE, nullable=False),
        sa.Column("target_price", PRICE),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("exit_reason", sa.String(12)),
        sa.Column("entry_time", sa.DateTime(timezone=True)),
        sa.Column("exit_time", sa.DateTime(timezone=True)),
        sa.Column("exit_price", PRICE),
        sa.Column("gross_bps", BPS),
        sa.Column("net_bps_1", BPS),
        sa.Column("net_bps_2", BPS),
        sa.Column("r_multiple", BPS),
        sa.UniqueConstraint("user_id", "variant", "signal_time", name="uq_five_ema_frozen_signal"),
    )
    op.create_index("ix_five_ema_frozen_user", "five_ema_frozen_signals", ["user_id", "variant", "signal_time"])


def downgrade() -> None:
    op.drop_index("ix_five_ema_frozen_user", table_name="five_ema_frozen_signals")
    op.drop_table("five_ema_frozen_signals")
