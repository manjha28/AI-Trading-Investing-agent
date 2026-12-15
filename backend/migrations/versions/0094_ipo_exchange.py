"""IPO issues: which exchange the row came from (nse by default; bse for BSE-only SME issues), so the page can label them.

Revision ID: 0094_ipo_exchange
Revises: 0093_ipo_ml_forecasts

Additive: one new column with a default; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0094_ipo_exchange"
down_revision: Union[str, None] = "0093_ipo_ml_forecasts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("ipo_issues", sa.Column("exchange", sa.String(8), nullable=False, server_default="nse"))
    op.alter_column("ipo_issues", "exchange", server_default=None)


def downgrade() -> None:
    op.drop_column("ipo_issues", "exchange")
