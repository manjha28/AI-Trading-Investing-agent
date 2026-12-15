"""IPO analyser (migration 0091): public issues, category-wise bids over time, offer documents and what code and the reader found in them, and the listing outcome.

Shared market data (not per user), like the stored boards. Every field that a source did not give is NULL: unknown is never zero. ``raw`` keeps the source's own answer next to the
parsed values so a parse can be checked against it."""
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import JSON_DOCUMENT


class IpoIssue(Base):
    __tablename__ = "ipo_issues"
    __table_args__ = (UniqueConstraint("issue_key", name="uq_ipo_issues_key"), Index("ix_ipo_issues_status_open", "status", "open_date"))

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    issue_key: Mapped[str] = mapped_column(String(96), nullable=False)          # NSE symbol when known, else a slug of the company name (a draft filed with SEBI has no symbol yet)
    symbol: Mapped[str | None] = mapped_column(String(32))
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    series: Mapped[str | None] = mapped_column(String(8))
    isin: Mapped[str | None] = mapped_column(String(16))
    board: Mapped[str] = mapped_column(String(16), nullable=False, default="mainboard")   # mainboard | sme (SME issues are stored only to be excluded)
    exchange: Mapped[str] = mapped_column(String(8), nullable=False, default="nse")        # nse | bse (bse only for a BSE-only SME issue, matched to an existing NSE row by name/ISIN instead of duplicated)
    status: Mapped[str] = mapped_column(String(16), nullable=False)              # drhp_filed | upcoming | open | closed | listed | withdrawn
    open_date: Mapped[date | None] = mapped_column(Date)
    close_date: Mapped[date | None] = mapped_column(Date)
    listing_date: Mapped[date | None] = mapped_column(Date)
    price_low: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    price_high: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    issue_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))          # final issue price once fixed (the upper band is NOT assumed)
    lot_size: Mapped[int | None] = mapped_column(Integer)
    issue_size_cr: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))        # Rs crore at the upper band, as the source states it
    fresh_cr: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    ofs_cr: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    shares_offered: Mapped[int | None] = mapped_column(BigInteger)
    anchor_cr: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    sources: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False, default=dict)   # field -> {source, url or endpoint, fetched_at}
    raw: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False, default=dict)       # the latest row each source returned for this issue
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IpoSubscriptionSnapshot(Base):
    __tablename__ = "ipo_subscription_snapshots"
    __table_args__ = (UniqueConstraint("issue_id", "source", "taken_at", name="uq_ipo_subscription_issue_source_time"), Index("ix_ipo_subscription_issue_time", "issue_id", "taken_at"))

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    issue_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ipo_issues.id", ondelete="CASCADE"), nullable=False)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)   # the source's own update time when it gives one, else when we fetched it
    source: Mapped[str] = mapped_column(String(32), nullable=False)               # nse_live | nse_detail | bse | allotment_notice
    is_final: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # the closing numbers (after bidding ended), not a during-the-day reading
    categories: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)       # canonical category -> {"times": float|None, "offered": int|None, "bid": int|None, "applications": int|None}
    raw: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IpoDocument(Base):
    __tablename__ = "ipo_documents"
    __table_args__ = (UniqueConstraint("issue_id", "kind", "url", name="uq_ipo_documents_issue_kind_url"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    issue_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ipo_issues.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)                 # drhp | rhp | prospectus | allotment_notice
    url: Mapped[str] = mapped_column(Text, nullable=False)
    filed_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")   # pending | fetched | read | failed | unavailable
    sha256: Mapped[str | None] = mapped_column(String(64))
    pages: Mapped[int | None] = mapped_column(Integer)
    local_path: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IpoDocumentAnalysis(Base):
    __tablename__ = "ipo_document_analyses"
    __table_args__ = (UniqueConstraint("document_id", "reader_version", name="uq_ipo_analysis_document_version"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ipo_documents.id", ondelete="CASCADE"), nullable=False)
    reader_version: Mapped[str] = mapped_column(String(32), nullable=False)
    built_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sections: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)        # section -> {"from_page", "to_page"} as found by the SEBI headings
    facts: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)           # numbers read by code from the document's own tables, each with its page
    answers: Mapped[dict] = mapped_column(JSON_DOCUMENT, nullable=False)         # the reader's answers (text, with page numbers), empty when AI is off
    flags: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False)           # red | amber | good findings computed by code from facts and answers
    ai_model: Mapped[str | None] = mapped_column(String(64))                     # None: AI was off or not configured; facts and flags still stand


class IpoOutcome(Base):
    __tablename__ = "ipo_outcomes"

    issue_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ipo_issues.id", ondelete="CASCADE"), primary_key=True)
    listing_date: Mapped[date | None] = mapped_column(Date)
    issue_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    listing_open: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    listing_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))
    day30_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))           # close of the 21st session after listing (about 30 calendar days)
    gain_open_pct: Mapped[float | None] = mapped_column(Float)
    gain_close_pct: Mapped[float | None] = mapped_column(Float)
    withdrawn: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)               # dhan (daily candles); never estimated
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_close: Mapped[Decimal | None] = mapped_column(Numeric(24, 4))            # migration 0098: the latest close as traded (NSE's daily file), for recent listings
    last_close_date: Mapped[date | None] = mapped_column(Date)
    gain_last_pct: Mapped[float | None] = mapped_column(Float)                    # last_close against the issue price


class IpoMlForecast(Base):
    """The model's listing call for one mainboard issue, written once its final bids are in and before it lists (migration 0093), then scored against the listing.
    The 'ML GMP' is the expected listing-day gain times the issue price: what the model expects one share to gain, in rupees. It is a forward test, never advice."""
    __tablename__ = "ipo_ml_forecasts"

    issue_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ipo_issues.id", ondelete="CASCADE"), primary_key=True)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    bids_taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model_version: Mapped[str | None] = mapped_column(String(32))
    model_state: Mapped[str] = mapped_column(String(16), nullable=False)            # passed | learning: the model's state when the call was made
    p_higher: Mapped[float] = mapped_column(Float, nullable=False)
    expected_gain_pct: Mapped[float] = mapped_column(Float, nullable=False)          # listing-day close against the issue price, as the model was trained
    issue_price: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)
    gmp_rs: Mapped[Decimal] = mapped_column(Numeric(24, 4), nullable=False)          # expected_gain_pct / 100 x issue_price
    actual_gain_open_pct: Mapped[float | None] = mapped_column(Float)
    actual_gain_close_pct: Mapped[float | None] = mapped_column(Float)
    scored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IpoVerdictRecord(Base):
    """Our verdict on one mainboard issue as it stood before listing (migration 0098), then scored against the listing: Apply and Apply small are right when the
    issue closed its listing day above the issue price, Skip is right when it did not. ``source``: 'live' (written the evening bidding closed) or 'rebuilt'
    (worked out afterwards for an issue that listed before the record existed, from its closing bids and the market of its own dates, without the model layer).
    ``layer_points``: the points of the layers other than the model; the model learns from it which verdicts held up."""
    __tablename__ = "ipo_verdict_records"

    issue_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("ipo_issues.id", ondelete="CASCADE"), primary_key=True)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)               # apply | apply_small | skip
    score: Mapped[int | None] = mapped_column(Integer)
    layer_points: Mapped[float | None] = mapped_column(Float)
    p_higher: Mapped[float | None] = mapped_column(Float)
    model_state: Mapped[str | None] = mapped_column(String(16))
    layers: Mapped[list] = mapped_column(JSON_DOCUMENT, nullable=False, default=list)   # [{key, points, counted}] as they stood
    actual_gain_open_pct: Mapped[float | None] = mapped_column(Float)
    actual_gain_close_pct: Mapped[float | None] = mapped_column(Float)
    right: Mapped[bool | None] = mapped_column(Boolean)
    scored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
