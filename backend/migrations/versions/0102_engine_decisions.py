"""Decision log: every engine's decision per stock, horizon and session, written once.

Revision ID: 0102_engine_decisions
Revises: 0101_dhan_rate_slots

Additive: one new table. V1, V2, V3, V4 and V5 decisions are separate rows, so each engine can be measured on what it said at the time.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0102_engine_decisions"
down_revision: Union[str, None] = "0101_dhan_rate_slots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "engine_decisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("instrument_id", sa.Uuid(), sa.ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("horizon", sa.String(12), nullable=False),
        sa.Column("engine", sa.String(8), nullable=False),
        sa.Column("version", sa.String(40)),
        sa.Column("decision", sa.String(20)),
        sa.Column("score", sa.Float()),
        sa.Column("detail", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "instrument_id", "as_of", "horizon", "engine", name="uq_engine_decisions_key"),
    )
    op.create_index("ix_engine_decisions_user_day", "engine_decisions", ["user_id", "as_of"])
    op.create_index("ix_engine_decisions_engine_day", "engine_decisions", ["engine", "as_of"])


def downgrade() -> None:
    op.drop_index("ix_engine_decisions_engine_day", table_name="engine_decisions")
    op.drop_index("ix_engine_decisions_user_day", table_name="engine_decisions")
    op.drop_table("engine_decisions")
