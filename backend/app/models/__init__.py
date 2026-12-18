from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    BigInteger,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (Index("ix_users_email", "email", unique=True),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    email_verified: Mapped[bool] = mapped_column(default=False, nullable=False)
    two_factor_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    two_factor_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    two_factor_last_counter: Mapped[int | None] = mapped_column(BigInteger)
    two_factor_failed_attempts: Mapped[int] = mapped_column(default=0, nullable=False)
    two_factor_locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sessions: Mapped[list["UserSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    csrf_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    two_factor_verified: Mapped[bool] = mapped_column(default=False, nullable=False)
    user: Mapped[User] = relationship(back_populates="sessions")


class EmailVerificationToken(Base):
    __tablename__ = "email_verification_tokens"
    __table_args__ = (
        Index("ix_email_verification_tokens_user_created", "user_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Portfolio(Base):
    __tablename__ = "portfolios"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_portfolios_user_name"),
        Index("ix_portfolios_user_id", "user_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PortfolioTransaction(Base):
    __tablename__ = "portfolio_transactions"
    __table_args__ = (
        Index("ix_portfolio_transactions_portfolio_time", "portfolio_id", "occurred_at"),
        CheckConstraint(
            "transaction_type IN ('deposit', 'withdrawal', 'buy', 'sell', 'dividend')",
            name="ck_portfolio_transactions_type",
        ),
        CheckConstraint("amount >= 0 AND fee >= 0", name="ck_portfolio_transactions_amounts"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    portfolio_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False
    )
    instrument_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="SET NULL"), index=True
    )
    transaction_type: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str | None] = mapped_column(String(32))
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    amount: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    fee: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JournalTrade(Base):
    __tablename__ = "journal_trades"
    __table_args__ = (
        Index("ix_journal_trades_user_exit_time", "user_id", "exit_time"),
        CheckConstraint("asset_class IN ('equity', 'future', 'option', 'crypto')", name="ck_journal_asset_class"),
        CheckConstraint("side IN ('long', 'short')", name="ck_journal_side"),
        CheckConstraint("currency IN ('USD', 'INR')", name="ck_journal_currency"),
        CheckConstraint("quantity > 0 AND multiplier > 0 AND entry_price > 0", name="ck_journal_trade_positive_values"),
        CheckConstraint("fees >= 0", name="ck_journal_trade_fees"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    asset_class: Mapped[str] = mapped_column(String(12), nullable=False)
    instrument: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    multiplier: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    exit_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    entry_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fees: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    planned_risk: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    strategy: Mapped[str | None] = mapped_column(String(100))
    setup: Mapped[str | None] = mapped_column(String(100))
    notes: Mapped[str | None] = mapped_column(String(4000))
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    option_type: Mapped[str | None] = mapped_column(String(4))
    strike: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    expiry: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (
        CheckConstraint(
            "asset_class IN ('equity', 'etf', 'index', 'future', 'option', 'crypto')",
            name="ck_instruments_asset_class",
        ),
        CheckConstraint("length(currency) IN (3, 4)", name="ck_instruments_currency_length"),
        CheckConstraint(
            "(asset_class = 'option' AND expiry IS NOT NULL AND strike IS NOT NULL "
            "AND option_type IN ('call', 'put')) OR "
            "(asset_class != 'option' AND strike IS NULL AND option_type IS NULL)",
            name="ck_instruments_option_metadata",
        ),
        CheckConstraint(
            "(asset_class IN ('future', 'option') AND multiplier IS NOT NULL AND multiplier > 0) "
            "OR (asset_class NOT IN ('future', 'option') AND multiplier IS NULL)",
            name="ck_instruments_derivative_multiplier",
        ),
        CheckConstraint(
            "asset_class != 'future' OR expiry IS NOT NULL",
            name="ck_instruments_future_expiry",
        ),
        Index("ix_instruments_symbol_venue", "symbol", "venue"),
        # NULLS NOT DISTINCT so equity rows (NULL expiry/strike/option_type) still collide.
        Index(
            "uq_instruments_identity",
            "venue", "symbol", "asset_class", "expiry", "option_type", "strike",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_instruments_name", "display_name"),
        Index("ix_instruments_isin", "isin"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    asset_class: Mapped[str] = mapped_column(String(12), nullable=False)
    venue: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(String(4), nullable=False)
    country: Mapped[str] = mapped_column(String(2), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    multiplier: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    expiry: Mapped[date | None] = mapped_column(Date)
    strike: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    option_type: Mapped[str | None] = mapped_column(String(4))
    is_synthetic: Mapped[bool] = mapped_column(default=False, nullable=False)
    relink_required: Mapped[bool] = mapped_column(default=False, nullable=False)
    instrument_kind: Mapped[str | None] = mapped_column(String(8))  # 'stock' | 'fund' from the Dhan master ISIN at sync; NULL = not classified yet
    isin: Mapped[str | None] = mapped_column(String(12))  # from the Dhan master through the Dhan security id; NULL = not known yet
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_identifiers: Mapped[list["InstrumentProviderIdentifier"]] = relationship(
        back_populates="instrument", cascade="all, delete-orphan"
    )
    watchlist_entries: Mapped[list["WatchlistInstrument"]] = relationship(
        back_populates="instrument", cascade="all, delete-orphan"
    )


class InstrumentFundamental(Base):
    __tablename__ = "instrument_fundamentals"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id", "period_type", "period_end",
            name="uq_instrument_fundamentals_period",
        ),
        CheckConstraint("period_type IN ('annual', 'quarterly')", name="ck_instrument_fundamentals_period_type"),
        Index("ix_instrument_fundamentals_instrument_period", "instrument_id", "period_type", "period_end"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    period_type: Mapped[str] = mapped_column(String(12), nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    currency: Mapped[str] = mapped_column(String(4), nullable=False)
    revenue: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    net_income: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    eps: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    operating_margin: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    total_assets: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    total_liabilities: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    total_equity: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    operating_cash_flow: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    free_cash_flow: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    total_debt: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    shares_outstanding: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Gap-fill support (additive). `source`/`fetched_at` describe the row's primary provider; a field filled by
    # another provider is recorded per field in `field_sources`. `extra_metrics` holds sourced values with no
    # canonical column yet (interest, ROCE, working-capital days, shareholding) plus recorded conflicts.
    statement_basis: Mapped[str | None] = mapped_column(String(16))
    field_sources: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    extra_metrics: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    filed_on: Mapped[date | None] = mapped_column(Date)           # NSE-filed rows: the filing (broadcast) date = the point-in-time "known from" date; NULL for Yahoo-only rows (no filing date known)


class InstrumentSnapshot(Base):
    __tablename__ = "instrument_snapshots"
    __table_args__ = (
        UniqueConstraint("instrument_id", name="uq_instrument_snapshots_instrument"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    market_cap: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    pe: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    pb: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    dividend_yield: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    sector: Mapped[str | None] = mapped_column(String(200))
    industry: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ValuationProviderInput(Base):
    """One provider-reported valuation input per (instrument, provider, metric): the stored side of the Dhan -> Yahoo -> Screener chain.

    Values are canonical (INR amounts, ratios as x, percentages as percent numbers); ``text_value`` holds sector/industry classifications.
    """
    __tablename__ = "valuation_provider_inputs"
    __table_args__ = (
        UniqueConstraint("instrument_id", "provider", "metric", name="uq_valuation_inputs_instrument_provider_metric"),
        Index("ix_valuation_inputs_group", "provider", "metric", "text_value"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    metric: Mapped[str] = mapped_column(String(48), nullable=False)
    value: Mapped[Decimal | None] = mapped_column(Numeric(30, 10))
    text_value: Mapped[str | None] = mapped_column(String(200))
    unit: Mapped[str | None] = mapped_column(String(40))
    unit_assumed: Mapped[bool] = mapped_column(default=False, nullable=False)
    reporting_period: Mapped[str | None] = mapped_column(String(40))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WatchlistInstrument(Base):
    __tablename__ = "watchlist_instruments"
    __table_args__ = (
        UniqueConstraint("watchlist_id", "instrument_id", name="uq_watchlist_instrument"),
        Index("ix_watchlist_instruments_instrument", "instrument_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    watchlist_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("watchlists.id", ondelete="CASCADE"), nullable=False
    )
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    instrument: Mapped[Instrument] = relationship(back_populates="watchlist_entries")
    watchlist: Mapped["Watchlist"] = relationship(back_populates="entries")


class Watchlist(Base):
    __tablename__ = "watchlists"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_watchlists_user_name"),
        Index("ix_watchlists_user_created", "user_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    entries: Mapped[list[WatchlistInstrument]] = relationship(
        back_populates="watchlist", cascade="all, delete-orphan"
    )


class CorporateAction(Base):
    __tablename__ = "corporate_actions"
    __table_args__ = (
        CheckConstraint(
            "action_type IN ('split', 'bonus', 'dividend', 'rights')",
            name="ck_corporate_actions_type",
        ),
        CheckConstraint(
            "(action_type IN ('split', 'bonus') AND ratio IS NOT NULL AND ratio > 0 AND amount IS NULL) "
            "OR (action_type = 'dividend' AND ratio IS NULL AND amount IS NOT NULL AND amount > 0) "
            "OR (action_type = 'rights' AND ratio IS NOT NULL AND ratio > 0 AND amount IS NOT NULL AND amount > 0)",
            name="ck_corporate_actions_values",
        ),
        Index("ix_corporate_actions_user_instrument_date", "user_id", "instrument_id", "ex_date"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    action_type: Mapped[str] = mapped_column(String(12), nullable=False)
    ex_date: Mapped[date] = mapped_column(Date, nullable=False)
    ratio: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    source_reference: Mapped[str | None] = mapped_column(String(512))
    announcement_date: Mapped[date | None] = mapped_column(Date)
    record_date: Mapped[date | None] = mapped_column(Date)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL", name="fk_corporate_actions_verified_by_users"),
    )
    is_discrepant: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    discrepancy_note: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CorporateActionCoverage(Base):
    __tablename__ = "corporate_action_coverage"
    __table_args__ = (
        UniqueConstraint("user_id", "instrument_id", "source", name="uq_corporate_action_coverage_owner_instrument_source"),
        CheckConstraint("status IN ('verified', 'unverified')", name="ck_corporate_action_coverage_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    instrument_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_reference: Mapped[str | None] = mapped_column(String(512))
    detail: Mapped[str | None] = mapped_column(String(500))


class CorporateActionApplication(Base):
    __tablename__ = "corporate_action_applications"
    __table_args__ = (
        Index(
            "uq_corporate_action_applications_active",
            "portfolio_id",
            "corporate_action_id",
            unique=True,
            postgresql_where=text("reversed_at IS NULL"),
            sqlite_where=text("reversed_at IS NULL"),
        ),
        Index(
            "ix_corporate_action_applications_user_portfolio",
            "user_id",
            "portfolio_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    portfolio_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False
    )
    corporate_action_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("corporate_actions.id", ondelete="CASCADE"), nullable=False
    )
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    affected_quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    quantity_adjustment: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    cash_adjustment: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)


class InstrumentProviderIdentifier(Base):
    __tablename__ = "instrument_provider_identifiers"
    __table_args__ = (
        UniqueConstraint(
            "provider", "provider_instrument_id", name="uq_provider_instrument_identifier"
        ),
        Index("ix_instrument_provider_identifiers_instrument", "instrument_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_instrument_id: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_symbol: Mapped[str] = mapped_column(String(96), nullable=False)
    is_verified: Mapped[bool] = mapped_column(default=False, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    instrument: Mapped[Instrument] = relationship(back_populates="provider_identifiers")


class NewsItem(Base):
    __tablename__ = "news_items"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_news_items_source_external_id"),
                      Index("ix_news_items_published", "published_at"),
                      Index("ix_news_items_instrument_published", "instrument_id", "published_at"),
                      Index("ix_news_items_source_isin", "source", "isin"))
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    external_id: Mapped[str] = mapped_column(String(256), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(2048))
    instrument_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="SET NULL"))
    symbol_raw: Mapped[str | None] = mapped_column(String(96))
    isin: Mapped[str | None] = mapped_column(String(12))  # the filing company's ISIN as the exchange sent it (NSE: sm_isin), for matching after a symbol change
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    publisher: Mapped[str | None] = mapped_column(String(200))
    category: Mapped[str | None] = mapped_column(String(160))
    headline: Mapped[str] = mapped_column(String(1000), nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    raw_payload: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)


class NewsIngestionFailure(Base):
    __tablename__ = "news_ingestion_failures"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol_raw: Mapped[str | None] = mapped_column(String(96))
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    detail: Mapped[str] = mapped_column(String(1000), nullable=False)


class NewsSourcePoll(Base):
    __tablename__ = "news_source_polls"
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_successful_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_article_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    articles_discovered: Mapped[int] = mapped_column(default=0, nullable=False)
    articles_inserted: Mapped[int] = mapped_column(default=0, nullable=False)
    duplicates: Mapped[int] = mapped_column(default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(default=0, nullable=False)
    last_error_category: Mapped[str | None] = mapped_column(String(64))
    rate_limited: Mapped[bool] = mapped_column(default=False, nullable=False)


class NewsSentimentAnalysis(Base):
    __tablename__ = "news_sentiment_analyses"
    __table_args__ = (
        UniqueConstraint("news_item_id", "classifier_version", name="uq_news_sentiment_item_version"),
        CheckConstraint("sentiment IN ('positive', 'negative', 'neutral', 'mixed')", name="ck_news_sentiment_label"),
        CheckConstraint("sentiment_score >= -1 AND sentiment_score <= 1", name="ck_news_sentiment_score"),
        CheckConstraint("strength >= 0 AND strength <= 1", name="ck_news_sentiment_strength"),
        CheckConstraint("confidence_score >= 0 AND confidence_score <= 100", name="ck_news_sentiment_confidence"),
        CheckConstraint("impact IN ('low', 'medium', 'high')", name="ck_news_sentiment_impact"),
        Index("ix_news_sentiment_event", "event_key"),
        Index("ix_news_sentiment_analyzed", "analyzed_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    news_item_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("news_items.id", ondelete="CASCADE"), nullable=False
    )
    classifier_version: Mapped[str] = mapped_column(String(32), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    analyzed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sentiment: Mapped[str] = mapped_column(String(16), nullable=False)
    sentiment_score: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False)
    strength: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    impact: Mapped[str] = mapped_column(String(8), nullable=False)
    confidence_score: Mapped[int] = mapped_column(Integer, nullable=False)
    event_category: Mapped[str] = mapped_column(String(64), nullable=False)
    relevance_scope: Mapped[str] = mapped_column(String(16), nullable=False)
    interpretation: Mapped[str] = mapped_column(String(16), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False)
    event_key: Mapped[str] = mapped_column(String(64), nullable=False)


class NewsSentimentFailure(Base):
    __tablename__ = "news_sentiment_failures"
    __table_args__ = (UniqueConstraint("news_item_id", "classifier_version", name="uq_news_sentiment_failure_item_version"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    news_item_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("news_items.id", ondelete="CASCADE"), nullable=False
    )
    classifier_version: Mapped[str] = mapped_column(String(32), nullable=False)
    failed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    retry_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    error_category: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class MarketBar(Base):
    __tablename__ = "market_bars"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id",
            "interval",
            "timestamp",
            "source",
            name="uq_market_bars_instrument_interval_time_source",
        ),
        CheckConstraint("interval IN ('1d', '1h', '15m', '5m', '1m')", name="ck_market_bars_interval"),
        CheckConstraint(
            "low <= high AND low <= open AND low <= close "
            "AND high >= open AND high >= close",
            name="ck_market_bars_ohlc_relationship",
        ),
        CheckConstraint(
            "open > 0 AND high > 0 AND low > 0 AND close > 0",
            name="ck_market_bars_positive_prices",
        ),
        CheckConstraint("volume >= 0", name="ck_market_bars_nonnegative_volume"),
        CheckConstraint("is_synthetic = false", name="ck_market_bars_real_only"),
        Index("ix_market_bars_instrument_interval_time", "instrument_id", "interval", "timestamp"),
        Index("ix_market_bars_daily_cover", "instrument_id", "timestamp", postgresql_where=text("interval = '1d'"),
              postgresql_include=["source", "high", "low", "close", "volume", "is_synthetic"]),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    interval: Mapped[str] = mapped_column(String(8), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(30, 8), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(default=False, nullable=False)


class MarketQuote(Base):
    __tablename__ = "market_quotes"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id",
            "source",
            name="uq_market_quotes_instrument_source",
        ),
        CheckConstraint(
            "low <= high AND low <= open AND low <= close "
            "AND high >= open AND high >= close",
            name="ck_market_quotes_ohlc_relationship",
        ),
        CheckConstraint(
            "open > 0 AND high > 0 AND low > 0 AND close > 0",
            name="ck_market_quotes_positive_prices",
        ),
        CheckConstraint("volume >= 0", name="ck_market_quotes_nonnegative_volume"),
        CheckConstraint("is_synthetic = false", name="ck_market_quotes_real_only"),
        Index("ix_market_quotes_instrument_retrieved", "instrument_id", "retrieved_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(30, 8), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(default=False, nullable=False)


class DhanMarketTick(Base):
    __tablename__ = "dhan_market_ticks"
    __table_args__ = (
        Index("ix_dhan_market_ticks_instrument_timestamp", "instrument_id", "timestamp"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    open: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    high: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    low: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    close: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    volume: Mapped[Decimal] = mapped_column(Numeric(30, 8), nullable=False)


class MarketDataGap(Base):
    __tablename__ = "market_data_gaps"
    __table_args__ = (
        Index("ix_market_data_gaps_instrument_window", "instrument_id", "started_at", "ended_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    backfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MarketDataSync(Base):
    __tablename__ = "market_data_syncs"
    __table_args__ = (
        UniqueConstraint("instrument_id", "interval", "source", name="uq_market_sync_instrument"),
        CheckConstraint("interval IN ('1d', '1h', '15m', '5m', '1m')", name="ck_market_sync_interval"),
        CheckConstraint("status IN ('success', 'unavailable')", name="ck_market_sync_status"),
        Index("ix_market_sync_instrument_interval", "instrument_id", "interval"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    interval: Mapped[str] = mapped_column(String(8), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    rows_received: Mapped[int] = mapped_column(default=0, nullable=False)
    safe_error_code: Mapped[str | None] = mapped_column(String(48))
    requested_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_limit: Mapped[int | None] = mapped_column(Integer)
    rows_written: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer)
    safe_reason: Mapped[str | None] = mapped_column(String(200))


class MarketDataSyncAttempt(Base):
    __tablename__ = "market_data_sync_attempts"
    __table_args__ = (
        CheckConstraint("interval IN ('1d', '1h', '15m', '5m', '1m')", name="ck_market_sync_attempt_interval"),
        CheckConstraint("outcome IN ('success', 'unavailable', 'partial', 'unchanged')", name="ck_market_sync_attempt_outcome"),
        Index("ix_market_sync_attempt_instrument_attempted", "instrument_id", "attempted_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    interval: Mapped[str] = mapped_column(String(8), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    requested_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    requested_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    requested_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    response_status: Mapped[int | None] = mapped_column(Integer)
    rows_returned: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200))
    reason_category: Mapped[str | None] = mapped_column(String(64))
    http_diagnostics: Mapped[list[dict]] = mapped_column(JSON, nullable=False, default=list)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UserMarketDataSettings(Base):
    __tablename__ = "user_market_data_settings"

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    selected_provider: Mapped[str | None] = mapped_column(String(32))
    disabled_providers: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )
    encrypted_angel_tokens: Mapped[str | None] = mapped_column(Text)
    angel_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    angel_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BrokerCredential(Base):
    __tablename__ = "broker_credentials"
    __table_args__ = (
        UniqueConstraint("user_id", "broker", name="uq_broker_credentials_user_broker"),
        Index("ix_broker_credentials_user_id", "user_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    encrypted_tokens: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrokerOAuthState(Base):
    __tablename__ = "broker_oauth_states"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    state_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    metadata_json: Mapped[dict[str, str] | None] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class BrokerMirror(Base):
    __tablename__ = "broker_mirror"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "broker",
            "kind",
            "symbol",
            "exchange",
            "product",
            name="uq_broker_mirror_position",
        ),
        CheckConstraint("kind IN ('holding', 'position')", name="ck_broker_mirror_kind"),
        Index("ix_broker_mirror_user_broker", "user_id", "broker"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    product: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    security_id: Mapped[str | None] = mapped_column(String(64))
    isin: Mapped[str | None] = mapped_column(String(16))
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    average_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    position_type: Mapped[str | None] = mapped_column(String(16))
    realized_profit: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    unrealized_profit: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BrokerAccountMirror(Base):
    __tablename__ = "broker_account_mirror"
    __table_args__ = (
        UniqueConstraint("user_id", "broker", name="uq_broker_account_mirror_user_broker"),
        Index("ix_broker_account_mirror_user_broker", "user_id", "broker"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    broker: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    available_balance: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    sod_limit: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    collateral_amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    receivable_amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    utilized_amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    blocked_payout_amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    withdrawable_balance: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DhanTradeMirror(Base):
    __tablename__ = "dhan_trade_mirror"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "source", "trade_id",
            name="uq_dhan_trade_mirror_user_source_trade",
        ),
        Index("ix_dhan_trade_mirror_user_time", "user_id", "trade_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="dhan", server_default="dhan"
    )
    trade_id: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_trade_id: Mapped[str | None] = mapped_column(String(64))
    order_id: Mapped[str | None] = mapped_column(String(64))
    exchange_order_id: Mapped[str | None] = mapped_column(String(64))
    symbol: Mapped[str | None] = mapped_column(String(64))
    security_id: Mapped[str | None] = mapped_column(String(64))
    exchange_segment: Mapped[str | None] = mapped_column(String(32))
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    charges: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    notes: Mapped[str | None] = mapped_column(String(4000))
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    strategy: Mapped[str | None] = mapped_column(String(100))
    setup: Mapped[str | None] = mapped_column(String(100))
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="INR", server_default="INR"
    )
    trade_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DhanLedgerMirror(Base):
    __tablename__ = "dhan_ledger_mirror"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "source", "entry_id",
            name="uq_dhan_ledger_mirror_user_source_entry",
        ),
        Index("ix_dhan_ledger_mirror_user_date", "user_id", "entry_date"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="dhan", server_default="dhan"
    )
    entry_id: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_entry_id: Mapped[str | None] = mapped_column(String(64))
    entry_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    debit: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    credit: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    running_balance: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="INR", server_default="INR"
    )
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DhanLedgerDataQualityException(Base):
    __tablename__ = "dhan_ledger_data_quality_exceptions"
    __table_args__ = (
        UniqueConstraint("user_id", "fingerprint", name="uq_dhan_ledger_quality_user_fingerprint"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_date: Mapped[str | None] = mapped_column(String(40))
    description: Mapped[str | None] = mapped_column(String(1000))
    debit: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    credit: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


class AiStockAnalysis(Base):
    """User-triggered AI (Gemini) assessment, stored apart from (and never merged into) the algorithmic score."""

    __tablename__ = "ai_stock_analyses"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "brief_id", "horizon", "model", "prompt_version",
            name="uq_ai_stock_analyses_cache_key",
        ),
        Index("ix_ai_stock_analyses_instrument_created", "instrument_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    brief_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("instrument_research_briefs.id", ondelete="CASCADE"),
        nullable=False,
    )
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    horizon: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)  # "gemini" or "local_gate"
    result: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)
    usage: Mapped[dict | None] = mapped_column(JSON_DOCUMENT)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ResearchSource(Base):
    __tablename__ = "research_sources"
    __table_args__ = (
        UniqueConstraint("user_id", "content_hash", name="uq_research_sources_user_hash"),
        Index("ix_research_sources_user_instrument", "user_id", "instrument_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    instrument_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="SET NULL")
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    publisher: Mapped[str | None] = mapped_column(String(200))
    title: Mapped[str | None] = mapped_column(String(500))
    author: Mapped[str | None] = mapped_column(String(200))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    excerpt: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ResearchNote(Base):
    __tablename__ = "research_notes"
    __table_args__ = (
        CheckConstraint(
            "confidence IN ('low', 'medium', 'high')", name="ck_research_notes_confidence"
        ),
        Index("ix_research_notes_user_instrument", "user_id", "instrument_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    key_facts: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False)
    source_ids: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False)
    confidence: Mapped[str] = mapped_column(String(8), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InstrumentResearchRun(Base):
    __tablename__ = "instrument_research_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'complete', 'partial', 'failed', 'cancelled')",
            name="ck_instrument_research_runs_status",
        ),
        CheckConstraint(
            "sources_attempted >= 0 AND sources_succeeded >= 0 "
            "AND sources_succeeded <= sources_attempted",
            name="ck_instrument_research_runs_source_counts",
        ),
        Index(
            "ix_instrument_research_runs_user_instrument_started",
            "user_id",
            "instrument_id",
            "started_at",
        ),
        Index(
            "uq_instrument_research_run_active",
            "user_id",
            "instrument_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
            sqlite_where=text("status = 'running'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    sources_attempted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sources_succeeded: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failures: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False, default=list)
    progress: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False, default=list)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class InstrumentResearchBrief(Base):
    __tablename__ = "instrument_research_briefs"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_instrument_research_briefs_run"),
        CheckConstraint("renderer IN ('template', 'ai')", name="ck_instrument_research_briefs_renderer"),
        Index(
            "ix_instrument_research_briefs_instrument_created",
            "instrument_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("instrument_research_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    sections: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)
    renderer: Mapped[str] = mapped_column(String(12), nullable=False)
    data_quality: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InstrumentSourceLink(Base):
    __tablename__ = "instrument_source_links"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "instrument_id",
            "url",
            name="uq_instrument_source_links_user_instrument_url",
        ),
        Index(
            "ix_instrument_source_links_user_instrument",
            "user_id",
            "instrument_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PositionThesis(Base):
    __tablename__ = "position_theses"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'invalidated', 'closed')", name="ck_position_theses_status"
        ),
        CheckConstraint("conviction BETWEEN 1 AND 5", name="ck_position_theses_conviction"),
        Index(
            "uq_position_theses_active",
            "user_id",
            "portfolio_id",
            "instrument_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        Index("ix_position_theses_user_portfolio", "user_id", "portfolio_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    portfolio_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False
    )
    instrument_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False
    )
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="active")
    entry_reason: Mapped[str] = mapped_column(Text, nullable=False)
    horizon_days: Mapped[int] = mapped_column(nullable=False)
    conviction: Mapped[int] = mapped_column(nullable=False)
    target_levels: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False)
    stop_level: Mapped[Decimal | None] = mapped_column(Numeric(24, 8))
    invalidation_conditions: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False)
    invalidation_notes: Mapped[str | None] = mapped_column(Text)
    max_loss_pct: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PositionThesisRevision(Base):
    __tablename__ = "position_thesis_revisions"
    __table_args__ = (
        UniqueConstraint("thesis_id", "revision_number", name="uq_position_thesis_revisions_number"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    thesis_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("position_theses.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    revision_number: Mapped[int] = mapped_column(nullable=False)
    changed_fields: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PortfolioValuationSnapshot(Base):
    __tablename__ = "portfolio_valuation_snapshots"
    __table_args__ = (
        CheckConstraint("scope IN ('owner', 'portfolio')", name="ck_portfolio_valuation_snapshots_scope"),
        UniqueConstraint(
            "owner_id",
            "portfolio_id",
            "timestamp",
            name="uq_portfolio_valuation_snapshots_owner_portfolio_time",
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "ix_portfolio_valuation_snapshots_owner_scope_time",
            "owner_id",
            "scope",
            "timestamp",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    portfolio_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("portfolios.id", ondelete="CASCADE")
    )
    scope: Mapped[str] = mapped_column(String(12), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    market_value: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    unrealized_pnl: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    day_change: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    invested: Mapped[Decimal | None] = mapped_column(Numeric(24, 2))
    valuation_basis: Mapped[str] = mapped_column(String(24), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    price_observations: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False, default=list)


from app.models.alerts import AlertEvent, AlertRule  # noqa: F401
from app.models.execution import ExecutionAuditEvent  # noqa: F401
from app.models.crypto_delta import AppFlag, SentimentAggregateCache, CryptoBacktestRun, CryptoCandle, CryptoForwardTest, DeltaLiveOrder, DeltaLiveOutcome, DeltaLiveState  # noqa: F401
from app.models.mcx_snapshot import McxLastSnapshot  # noqa: F401,E402
from app.models.delta_scanner import DeltaScanner  # noqa: F401,E402
from app.models.five_ema_paper import FiveEmaFrozenSignal  # noqa: F401,E402
from app.models.crypto_paper import CryptoPaperSignal  # noqa: F401,E402
from app.models.market_watch import MarketWatchExtra  # noqa: F401
from app.models.order_block_alerts import OrderBlockAlertSent  # noqa: F401
from app.models.forward_live import DhanLiveOrder, DhanLiveState, ForwardTest  # noqa: F401
from app.models.derivatives import (DerivativeContract, DerivativeDataCoverage, DerivativeIngestionJob, DerivativeIngestionTask, DerivativeInstrument,  # noqa: F401
                                    DerivativeMasterSnapshot, FuturesCandle1d, FuturesCandle1m, OptionCandle1m, OptionChainSnapshot, RollingOptionCandle1m)
from app.models.jobs import Job, ScanRun, ScannerSchedule, ScannerSettings  # noqa: F401
from app.models.provider_coverage import ProviderUnservedWindow  # noqa: F401
from app.models.var_strategy import VarBacktestRun, VarConfigVersion  # noqa: F401
from app.models.strategies import BacktestRun, IntradaySignal, IntradaySignalEvent, OptionContract, OptionQuote, ScanRejection, Strategy, StrategySignal, StrategyVersion  # noqa: F401
from app.models.fundamentals_ops import FundamentalsFetchLog  # noqa: F401
from app.models.fundamental_snapshots import FundamentalSnapshot, GovernanceEvent, ShareholdingSnapshot  # noqa: F401
from app.models.pipeline_v2 import PipelineV2Shadow  # noqa: F401
from app.models.price_crosscheck import PriceCrosscheck  # noqa: F401
from app.models.multibagger import MultibaggerAssessment  # noqa: F401
from app.models.listings import InstrumentListing  # noqa: F401
from app.models.report_snapshot import DailyReportSnapshot  # noqa: F401
from app.models.stock_verdict import StockVerdict  # noqa: F401
from app.models.forward_record import ForwardRecordReport  # noqa: F401
from app.models.delivery import DeliveryPercentage  # noqa: F401
from app.models.dhan_daily_realised import DhanDailyRealised  # noqa: F401,E402
from app.models.computed_board import ComputedBoard  # noqa: F401,E402
from app.models.ipo import IpoDocument, IpoDocumentAnalysis, IpoIssue, IpoMlForecast, IpoOutcome, IpoSubscriptionSnapshot, IpoVerdictRecord  # noqa: F401,E402
from app.models.buy_band_alert import BuyBandAlert  # noqa: F401,E402
from app.models.ml_screener import MlScreenerRank  # noqa: F401,E402
from app.models.quote_depth import QuoteDepth  # noqa: F401,E402
from app.models.live_quote import LiveQuote  # noqa: F401,E402
from app.models.live_minute_bar import LiveMinuteBar  # noqa: F401,E402
from app.models.daily_bar_from_minutes import DailyBarFromMinutes  # noqa: F401,E402
from app.models.stock_call import CallBookSettings, StockCall  # noqa: F401,E402
from app.models.engine_decision import EngineDecision  # noqa: F401,E402
from app.models.nse_feed_window import NseFeedWindow  # noqa: F401,E402
