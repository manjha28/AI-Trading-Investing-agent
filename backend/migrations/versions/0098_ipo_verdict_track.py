"""IPO verdict track record and the gain to the last close: each mainboard verdict kept as it stood before listing and scored after it lists, and the latest close of
each recent listing against its issue price.

Revision ID: 0098_ipo_verdict_track
Revises: 0097_quote_depth_levels

Additive: one new table and three nullable columns on ipo_outcomes; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0098_ipo_verdict_track"
down_revision: Union[str, None] = "0097_quote_depth_levels"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MONEY = sa.Numeric(24, 4)
JSON_DOC = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.add_column("ipo_outcomes", sa.Column("last_close", MONEY, nullable=True))
    op.add_column("ipo_outcomes", sa.Column("last_close_date", sa.Date(), nullable=True))
    op.add_column("ipo_outcomes", sa.Column("gain_last_pct", sa.Float(), nullable=True))
    op.create_table(
        "ipo_verdict_records",
        sa.Column("issue_id", sa.Uuid(), nullable=False),
        sa.Column("made_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("layer_points", sa.Float(), nullable=True),
        sa.Column("p_higher", sa.Float(), nullable=True),
        sa.Column("model_state", sa.String(16), nullable=True),
        sa.Column("layers", JSON_DOC, nullable=False),
        sa.Column("actual_gain_open_pct", sa.Float(), nullable=True),
        sa.Column("actual_gain_close_pct", sa.Float(), nullable=True),
        sa.Column("right", sa.Boolean(), nullable=True),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["issue_id"], ["ipo_issues.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("issue_id"),
    )


def downgrade() -> None:
    op.drop_table("ipo_verdict_records")
    op.drop_column("ipo_outcomes", "gain_last_pct")
    op.drop_column("ipo_outcomes", "last_close_date")
    op.drop_column("ipo_outcomes", "last_close")
