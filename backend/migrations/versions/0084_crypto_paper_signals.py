"""Signals of frozen multi-coin paper tests (additive: one new table).

Revision ID: 0084_crypto_paper_signals
Revises: 0083_five_ema_frozen
"""
from alembic import op
import sqlalchemy as sa

revision = "0084_crypto_paper_signals"
down_revision = "0083_five_ema_frozen"
branch_labels = None
depends_on = None

PRICE, BPS = sa.Numeric(28, 10), sa.Numeric(18, 6)


def upgrade() -> None:
    op.create_table(
        "crypto_paper_signals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("strategy", sa.String(32), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("signal_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("entry_level", PRICE, nullable=False),
        sa.Column("stop_price", PRICE, nullable=False),
        sa.Column("fill_price", PRICE),
        sa.Column("target_price", PRICE),
        sa.Column("slippage_bps", BPS),
        sa.Column("entry_time", sa.DateTime(timezone=True)),
        sa.Column("exit_time", sa.DateTime(timezone=True)),
        sa.Column("exit_price", PRICE),
        sa.Column("exit_reason", sa.String(12)),
        sa.Column("gross_bps", BPS),
        sa.Column("net_bps", BPS),
        sa.UniqueConstraint("user_id", "strategy", "symbol", "signal_time", name="uq_crypto_paper_signal"),
    )
    op.create_index("ix_crypto_paper_user", "crypto_paper_signals", ["user_id", "strategy", "signal_time"])


def downgrade() -> None:
    op.drop_index("ix_crypto_paper_user", table_name="crypto_paper_signals")
    op.drop_table("crypto_paper_signals")
