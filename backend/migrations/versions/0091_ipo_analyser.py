"""IPO analyser: public issues, category-wise bids over time, offer documents and their reading, and the listing outcome.

Revision ID: 0091_ipo_analyser
Revises: 0090_computed_boards

Additive: five new tables; nothing existing is changed.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0091_ipo_analyser"
down_revision: Union[str, None] = "0090_computed_boards"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSON_DOC = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
MONEY = sa.Numeric(24, 4)


def upgrade() -> None:
    op.create_table(
        "ipo_issues",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("issue_key", sa.String(96), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=True),
        sa.Column("company_name", sa.String(255), nullable=False),
        sa.Column("series", sa.String(8), nullable=True),
        sa.Column("isin", sa.String(16), nullable=True),
        sa.Column("board", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("open_date", sa.Date(), nullable=True),
        sa.Column("close_date", sa.Date(), nullable=True),
        sa.Column("listing_date", sa.Date(), nullable=True),
        sa.Column("price_low", MONEY, nullable=True),
        sa.Column("price_high", MONEY, nullable=True),
        sa.Column("issue_price", MONEY, nullable=True),
        sa.Column("lot_size", sa.Integer(), nullable=True),
        sa.Column("issue_size_cr", MONEY, nullable=True),
        sa.Column("fresh_cr", MONEY, nullable=True),
        sa.Column("ofs_cr", MONEY, nullable=True),
        sa.Column("shares_offered", sa.BigInteger(), nullable=True),
        sa.Column("anchor_cr", MONEY, nullable=True),
        sa.Column("sources", JSON_DOC, nullable=False),
        sa.Column("raw", JSON_DOC, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("issue_key", name="uq_ipo_issues_key"),
    )
    op.create_index("ix_ipo_issues_status_open", "ipo_issues", ["status", "open_date"])
    op.create_table(
        "ipo_subscription_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("issue_id", sa.Uuid(), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("is_final", sa.Boolean(), nullable=False),
        sa.Column("categories", JSON_DOC, nullable=False),
        sa.Column("raw", JSON_DOC, nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["issue_id"], ["ipo_issues.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("issue_id", "source", "taken_at", name="uq_ipo_subscription_issue_source_time"),
    )
    op.create_index("ix_ipo_subscription_issue_time", "ipo_subscription_snapshots", ["issue_id", "taken_at"])
    op.create_table(
        "ipo_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("issue_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("filed_on", sa.Date(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("pages", sa.Integer(), nullable=True),
        sa.Column("local_path", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["issue_id"], ["ipo_issues.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("issue_id", "kind", "url", name="uq_ipo_documents_issue_kind_url"),
    )
    op.create_table(
        "ipo_document_analyses",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("reader_version", sa.String(32), nullable=False),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sections", JSON_DOC, nullable=False),
        sa.Column("facts", JSON_DOC, nullable=False),
        sa.Column("answers", JSON_DOC, nullable=False),
        sa.Column("flags", JSON_DOC, nullable=False),
        sa.Column("ai_model", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(["document_id"], ["ipo_documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "reader_version", name="uq_ipo_analysis_document_version"),
    )
    op.create_table(
        "ipo_outcomes",
        sa.Column("issue_id", sa.Uuid(), nullable=False),
        sa.Column("listing_date", sa.Date(), nullable=True),
        sa.Column("issue_price", MONEY, nullable=True),
        sa.Column("listing_open", MONEY, nullable=True),
        sa.Column("listing_close", MONEY, nullable=True),
        sa.Column("day30_close", MONEY, nullable=True),
        sa.Column("gain_open_pct", sa.Float(), nullable=True),
        sa.Column("gain_close_pct", sa.Float(), nullable=True),
        sa.Column("withdrawn", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["issue_id"], ["ipo_issues.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("issue_id"),
    )


def downgrade() -> None:
    op.drop_table("ipo_outcomes")
    op.drop_table("ipo_document_analyses")
    op.drop_table("ipo_documents")
    op.drop_index("ix_ipo_subscription_issue_time", table_name="ipo_subscription_snapshots")
    op.drop_table("ipo_subscription_snapshots")
    op.drop_index("ix_ipo_issues_status_open", table_name="ipo_issues")
    op.drop_table("ipo_issues")
