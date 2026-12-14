"""IPO model forward test: the model's listing call (the 'ML GMP') for each mainboard issue, written before it lists and scored after.

Revision ID: 0093_ipo_ml_forecasts
Revises: 0092_buy_band_alerts

Additive: one new table; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0093_ipo_ml_forecasts"
down_revision: Union[str, None] = "0092_buy_band_alerts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MONEY = sa.Numeric(24, 4)


def upgrade() -> None:
    op.create_table(
        "ipo_ml_forecasts",
        sa.Column("issue_id", sa.Uuid(), nullable=False),
        sa.Column("made_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bids_taken_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("model_version", sa.String(32), nullable=True),
        sa.Column("model_state", sa.String(16), nullable=False),
        sa.Column("p_higher", sa.Float(), nullable=False),
        sa.Column("expected_gain_pct", sa.Float(), nullable=False),
        sa.Column("issue_price", MONEY, nullable=False),
        sa.Column("gmp_rs", MONEY, nullable=False),
        sa.Column("actual_gain_open_pct", sa.Float(), nullable=True),
        sa.Column("actual_gain_close_pct", sa.Float(), nullable=True),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["issue_id"], ["ipo_issues.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("issue_id"),
    )


def downgrade() -> None:
    op.drop_table("ipo_ml_forecasts")
