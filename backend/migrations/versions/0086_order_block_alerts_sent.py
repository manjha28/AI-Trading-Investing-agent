"""Order-block Telegram alert dedup, in the database instead of a file (additive: one new table).

The watcher's dedup previously lived in a JSON file on a volume that turned out to be
mounted read-only into the api container, so it never actually persisted across a restart -
every redeploy re-alerted on every zone still open. A database row survives container
recreation correctly.

Revision ID: 0086_order_block_alerts_sent
Revises: 0085_bars_source_time_cover
"""
from alembic import op
import sqlalchemy as sa

revision = "0086_order_block_alerts_sent"
down_revision = "0085_bars_source_time_cover"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "order_block_alerts_sent",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("direction", sa.Integer(), nullable=False),
        sa.Column("impulse_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("symbol", "direction", "impulse_time", name="uq_order_block_alert_sent"),
    )


def downgrade() -> None:
    op.drop_table("order_block_alerts_sent")
