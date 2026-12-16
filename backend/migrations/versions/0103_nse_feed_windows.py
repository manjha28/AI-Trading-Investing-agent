"""NSE feed windows: which date windows of the market-wide announcements feed were fetched, and whether each fetch succeeded.

Revision ID: 0103_nse_feed_windows
Revises: 0102_engine_decisions

Additive: one new table. V5's governance check covers only the unbroken run of fetched windows up to today.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0103_nse_feed_windows"
down_revision: Union[str, None] = "0102_engine_decisions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "nse_feed_windows",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("feed", sa.String(32), nullable=False),
        sa.Column("window_start", sa.Date(), nullable=False),
        sa.Column("window_end", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("records", sa.Integer()),
        sa.Column("error", sa.String(200)),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_nse_feed_windows_feed_status", "nse_feed_windows", ["feed", "status", "window_start"])


def downgrade() -> None:
    op.drop_index("ix_nse_feed_windows_feed_status", table_name="nse_feed_windows")
    op.drop_table("nse_feed_windows")
