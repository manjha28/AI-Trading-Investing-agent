"""Shared Dhan request slots across the web and worker processes.

Revision ID: 0101_dhan_rate_slots
Revises: 0100_stock_calls

Additive: one small table with a row per request class ("data", "quote") holding the next free start time (epoch seconds,
database clock). A request reserves its start time in one short UPDATE, then waits and calls Dhan without holding any
lock or database connection.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0101_dhan_rate_slots"
down_revision: Union[str, None] = "0100_stock_calls"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    table = op.create_table(
        "dhan_rate_slots",
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("next_at", sa.Float(), nullable=False, server_default="0"),
    )
    op.bulk_insert(table, [{"kind": "data", "next_at": 0.0}, {"kind": "quote", "next_at": 0.0}])


def downgrade() -> None:
    op.drop_table("dhan_rate_slots")
