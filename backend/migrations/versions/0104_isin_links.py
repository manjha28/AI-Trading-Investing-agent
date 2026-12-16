"""ISINs on instruments and on exchange filings, so filings stay matched to a company after its symbol changes.

Revision ID: 0104_isin_links
Revises: 0103_nse_feed_windows

Additive: two nullable columns and two indexes. Existing NSE filings get their ISIN from the stored exchange payload (sm_isin); instruments get theirs
from the Dhan master at the next master sync (nothing is guessed here).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0104_isin_links"
down_revision: Union[str, None] = "0103_nse_feed_windows"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("instruments", sa.Column("isin", sa.String(12)))
    op.create_index("ix_instruments_isin", "instruments", ["isin"])
    op.add_column("news_items", sa.Column("isin", sa.String(12)))
    op.create_index("ix_news_items_source_isin", "news_items", ["source", "isin"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "UPDATE news_items SET isin = upper(raw_payload->>'sm_isin') "
            "WHERE source = 'nse' AND upper(raw_payload->>'sm_isin') ~ '^IN[A-Z0-9]{9}[0-9]$'"
        )


def downgrade() -> None:
    op.drop_index("ix_news_items_source_isin", table_name="news_items")
    op.drop_column("news_items", "isin")
    op.drop_index("ix_instruments_isin", table_name="instruments")
    op.drop_column("instruments", "isin")
