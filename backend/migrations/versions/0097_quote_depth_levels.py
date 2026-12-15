"""Zone board: the five best bid and ask levels per stock from the live feed socket.

Revision ID: 0097_quote_depth_levels
Revises: 0096_live_quote_latest

Additive: one nullable column; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0097_quote_depth_levels"
down_revision: Union[str, None] = "0096_live_quote_latest"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("quote_depth_latest", sa.Column("levels", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("quote_depth_latest", "levels")
