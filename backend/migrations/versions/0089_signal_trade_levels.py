"""Live intraday signals carry their deterministic trade plan (entry, initial stop, target, size rule).

Revision ID: 0089_signal_trade_levels
Revises: 0088_ml_screener_ranks

Additive: one nullable JSON column. Signals recorded before this migration have no plan (shown as unknown, never zero).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0089_signal_trade_levels"
down_revision: Union[str, None] = "0088_ml_screener_ranks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON_DOC = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column("intraday_signals", sa.Column("trade_levels", JSON_DOC, nullable=True))


def downgrade() -> None:
    op.drop_column("intraday_signals", "trade_levels")
