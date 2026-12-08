"""Partial index for the venue-session freshness read: latest stored daily bar for a source, across all instruments of a country, with no instrument_id filter. Without
this the planner has no index that starts with interval/source, so it sequentially scans the whole bar table (confirmed on the production host: ~8M rows read per call).

Revision ID: 0085_bars_source_time_cover
Revises: 0084_crypto_paper_signals
"""
from alembic import op
import sqlalchemy as sa

revision = "0085_bars_source_time_cover"
down_revision = "0084_crypto_paper_signals"
branch_labels = None
depends_on = None

NAME = "ix_market_bars_1d_source_time"


def upgrade() -> None:
    # CONCURRENTLY: price writes keep running while it builds (cannot run inside a transaction)
    with op.get_context().autocommit_block():
        op.create_index(NAME, "market_bars", ["source", "timestamp"], postgresql_where=sa.text("interval = '1d'"),
                        postgresql_include=["instrument_id"], postgresql_concurrently=True, if_not_exists=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(NAME, table_name="market_bars", postgresql_concurrently=True, if_exists=True)
