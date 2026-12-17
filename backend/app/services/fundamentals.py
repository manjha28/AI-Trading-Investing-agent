"""Provider-backed company fundamentals with explicit missing values."""

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import logging
import threading
import time
from typing import Any, Callable
from uuid import uuid4

import yfinance as yf
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.market_data import MarketDataProviderError
from app.models import Instrument, InstrumentFundamental, InstrumentSnapshot
from app.provider_adapters import YahooFinanceProvider
from app.services import valuation_inputs

MAX_PERIODS_PER_TYPE = 12
COMPANY_PROFILE_CACHE_TTL = 6 * 60 * 60
COMPANY_PROFILE_FAILURE_CACHE_TTL = 15 * 60
_company_profile_cache: dict[
    str, tuple[float, dict[str, Any] | None, str | None]
] = {}
_company_profile_cache_lock = threading.Lock()
logger = logging.getLogger(__name__)


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def _period_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    converter = getattr(value, "to_pydatetime", None)
    if converter is not None:
        converted = converter()
        return converted.date() if isinstance(converted, datetime) else None
    return None


def _statement_value(frame: Any, labels: tuple[str, ...], period: Any) -> Decimal | None:
    if frame is None or getattr(frame, "empty", True):
        return None
    available = {str(label).casefold(): label for label in frame.index}
    for label in labels:
        actual = available.get(label.casefold())
        if actual is not None:
            try:
                return _decimal(frame.loc[actual, period])
            except (KeyError, TypeError, ValueError):
                continue
    return None


def _period_rows(
    income: Any,
    balance: Any,
    cashflow: Any,
    period_type: str,
    currency: str,
) -> list[dict[str, Any]]:
    if income is None or getattr(income, "empty", True):
        return []
    periods = sorted(
        (period for period in income.columns if _period_date(period) is not None),
        key=lambda period: _period_date(period) or date.min,
    )[-MAX_PERIODS_PER_TYPE:]
    result: list[dict[str, Any]] = []
    for period in periods:
        revenue = _statement_value(income, ("Total Revenue", "Operating Revenue"), period)
        net_income = _statement_value(income, ("Net Income", "Net Income Common Stockholders"), period)
        operating_income = _statement_value(income, ("Operating Income",), period)
        operating_margin = (
            operating_income / revenue * Decimal("100")
            if operating_income is not None and revenue not in (None, Decimal("0"))
            else None
        )
        result.append({
            "period_type": period_type,
            "period_end": _period_date(period),
            "currency": currency,
            "revenue": revenue,
            "net_income": net_income,
            "eps": _statement_value(income, ("Basic EPS", "Diluted EPS"), period),
            "operating_margin": operating_margin,
            "total_assets": _statement_value(balance, ("Total Assets",), period),
            "total_liabilities": _statement_value(
                balance,
                ("Total Liabilities Net Minority Interest", "Total Liabilities"),
                period,
            ),
            "total_equity": _statement_value(
                balance,
                ("Stockholders Equity", "Total Equity Gross Minority Interest"),
                period,
            ),
            "operating_cash_flow": _statement_value(
                cashflow, ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities"), period
            ),
            "free_cash_flow": _statement_value(cashflow, ("Free Cash Flow",), period),
            "total_debt": _statement_value(balance, ("Total Debt",), period),
            "shares_outstanding": _statement_value(
                balance, ("Ordinary Shares Number", "Share Issued"), period
            ),
            # Extra Yahoo rows with no canonical column, under the SAME keys Screener uses (interest_expense, profit_before_tax, fixed_assets) plus ebit and cash. Stored in
            # extra_metrics by sync_instrument_fundamentals and never over a value another source provided (Phase 6 step 1).
            "extras": {
                "interest_expense": _statement_value(income, ("Interest Expense",), period),
                "profit_before_tax": _statement_value(income, ("Pretax Income",), period),
                "ebit": _statement_value(income, ("EBIT",), period),
                "fixed_assets": _statement_value(balance, ("Net PPE",), period),
                "cash": _statement_value(balance, ("Cash And Cash Equivalents",), period),
            },
        })
    return result


def fetch_yfinance_fundamentals(provider_symbol: str) -> dict[str, Any]:
    """Fetch bounded annual and quarterly statement rows from Yahoo Finance."""
    def fetch() -> dict[str, Any]:
        ticker = yf.Ticker(provider_symbol)
        def field(name: str, read: Callable[[], Any]) -> Any:
            try:
                return YahooFinanceProvider._thread_call(read)
            except MarketDataProviderError as error:
                logger.warning(
                    "Fundamentals field unavailable provider=yfinance field=%s error_class=%s",
                    name,
                    type(error).__name__,
                )
                return None

        return {
            "info": field("snapshot", ticker.get_info) or {},
            "annual_income": field("annual_income", lambda: ticker.income_stmt),
            "quarterly_income": field(
                "quarterly_income", lambda: ticker.quarterly_income_stmt
            ),
            "annual_balance": field("annual_balance", lambda: ticker.balance_sheet),
            "quarterly_balance": field(
                "quarterly_balance", lambda: ticker.quarterly_balance_sheet
            ),
            "annual_cashflow": field("annual_cashflow", lambda: ticker.cashflow),
            "quarterly_cashflow": field(
                "quarterly_cashflow", lambda: ticker.quarterly_cashflow
            ),
        }

    result = fetch()
    info = result.get("info")
    annual = _period_rows(
        result.get("annual_income"),
        result.get("annual_balance"),
        result.get("annual_cashflow"),
        "annual",
        str((info or {}).get("currency") or ""),
    )
    quarterly = _period_rows(
        result.get("quarterly_income"),
        result.get("quarterly_balance"),
        result.get("quarterly_cashflow"),
        "quarterly",
        str((info or {}).get("currency") or ""),
    )
    snapshot = {
        "market_cap": _decimal((info or {}).get("marketCap")),
        "pe": _decimal((info or {}).get("trailingPE")),
        "pb": _decimal((info or {}).get("priceToBook")),
        "dividend_yield": _decimal((info or {}).get("dividendYield")),
        "sector": (info or {}).get("sector"),
        "industry": (info or {}).get("industry"),
    }
    if not annual and not quarterly and not info:
        raise MarketDataProviderError("yfinance_fundamentals_unavailable")
    return {"annual": annual, "quarterly": quarterly, "snapshot": snapshot, "valuation_inputs": valuation_inputs.yahoo_inputs(info)}


def fetch_yfinance_company_profile(provider_symbol: str) -> dict[str, Any]:
    """Fetch Yahoo Finance company-profile fields without persisting raw provider data."""
    cache_key = provider_symbol.strip().casefold()
    now = time.monotonic()
    with _company_profile_cache_lock:
        cached = _company_profile_cache.get(cache_key)
        if cached is not None and cached[0] > now:
            if cached[2] is not None:
                raise MarketDataProviderError(cached[2])
            if cached[1] is not None:
                return dict(cached[1])
            return {}
        if cached is not None:
            _company_profile_cache.pop(cache_key, None)

    ticker = yf.Ticker(provider_symbol)
    try:
        info = YahooFinanceProvider._thread_call(ticker.get_info)
    except MarketDataProviderError as error:
        ttl = (
            COMPANY_PROFILE_FAILURE_CACHE_TTL
            if error.code in {
                "provider_rate_limit_exceeded",
                "rate_limited",
                "yfinance_cooldown_active",
            }
            else min(COMPANY_PROFILE_FAILURE_CACHE_TTL, 5 * 60)
        )
        with _company_profile_cache_lock:
            _company_profile_cache[cache_key] = (
                time.monotonic() + ttl,
                None,
                error.code,
            )
        raise
    if not isinstance(info, dict):
        with _company_profile_cache_lock:
            _company_profile_cache[cache_key] = (
                time.monotonic() + COMPANY_PROFILE_FAILURE_CACHE_TTL,
                None,
                "yfinance_fundamentals_unavailable",
            )
        raise MarketDataProviderError("yfinance_fundamentals_unavailable")
    profile = {
        "name": info.get("longName") or info.get("shortName"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "description": info.get("longBusinessSummary"),
        "market_cap": _decimal(info.get("marketCap")),
        "currency": info.get("currency"),
    }
    ttl = (
        COMPANY_PROFILE_CACHE_TTL
        if any(
            profile.get(field) is not None
            for field in ("name", "sector", "industry", "description", "market_cap")
        )
        else COMPANY_PROFILE_FAILURE_CACHE_TTL
    )
    with _company_profile_cache_lock:
        if len(_company_profile_cache) >= 256:
            expired_key = next(iter(_company_profile_cache))
            _company_profile_cache.pop(expired_key, None)
        _company_profile_cache[cache_key] = (
            time.monotonic() + ttl,
            profile,
            None,
        )
    return profile


def refresh_valuation_inputs(db: Session, instrument: Instrument, provider_symbol: str, *, fetched_at: datetime | None = None) -> int:
    """Refresh ONLY the Yahoo Finance valuation inputs (one ``info`` call). Price-linked Yahoo values go stale after 3 days, far sooner than
    the 95-day statement refresh, so they need their own light refresh. Returns the number of fields stored (0 if Yahoo returned none)."""
    info = YahooFinanceProvider._thread_call(yf.Ticker(provider_symbol).get_info)
    if not isinstance(info, dict) or not info:
        return 0
    currency = str(info.get("currency") or "")
    if currency and currency.upper() != (instrument.currency or "").upper():
        logger.warning("Yahoo valuation inputs skipped: info currency %s differs from instrument currency %s", currency, instrument.currency)
        return 0
    inputs = valuation_inputs.yahoo_inputs(info)
    if inputs:
        valuation_inputs.store(db, instrument.id, "yfinance", inputs, fetched_at or datetime.now(timezone.utc))
        db.commit()
    return len(inputs)


FILED_SOURCES = frozenset({"nse_results"})  # official exchange filings: Yahoo fills their gaps and never overwrites them


def _filed_value(row: InstrumentFundamental, sources: dict[str, Any], key: str) -> bool:
    """True when the stored value of `key` came from an exchange filing (its own provenance, or the filed row's when the field has none)."""
    if getattr(row, key, None) is None:
        return False
    provenance = sources.get(key)
    origin = provenance.get("source") if isinstance(provenance, dict) else None
    return (origin or row.source) in FILED_SOURCES


def _merge_yahoo_extras(row: InstrumentFundamental, extras_in: dict[str, Any], observed_at: datetime) -> None:
    """Yahoo's extra statement rows into extra_metrics with provenance. A value another source already provided (Screener, an owner import) is NEVER overwritten; Yahoo's own earlier value is refreshed."""
    if not extras_in:
        return
    extras = dict(row.extra_metrics or {})
    for name, value in extras_in.items():
        if value is None:
            continue
        previous = extras.get(name)
        if isinstance(previous, dict) and previous.get("source") not in (None, "yfinance"):
            continue
        extras[name] = {"value": str(value), "source": "yfinance", "fetched_at": observed_at.isoformat(), "basis": row.statement_basis}
    row.extra_metrics = extras or None


def sync_instrument_fundamentals(
    db: Session,
    instrument: Instrument,
    provider_symbol: str,
    *,
    fetched_at: datetime | None = None,
) -> tuple[list[InstrumentFundamental], InstrumentSnapshot]:
    data = fetch_yfinance_fundamentals(provider_symbol)
    observed_at = fetched_at or datetime.now(timezone.utc)
    rows: list[InstrumentFundamental] = []
    for period_type in ("annual", "quarterly"):
        for values in data[period_type]:
            extras_in = values.pop("extras", None) or {}
            values["currency"] = values["currency"] or instrument.currency
            existing = db.scalar(
                select(InstrumentFundamental).where(
                    InstrumentFundamental.instrument_id == instrument.id,
                    InstrumentFundamental.period_type == period_type,
                    InstrumentFundamental.period_end == values["period_end"],
                )
            )
            if existing is None:
                existing = InstrumentFundamental(
                    id=uuid4(),
                    instrument_id=instrument.id,
                    source="yfinance",
                    fetched_at=observed_at,
                    **values,
                )
                db.add(existing)
            else:
                sources = dict(existing.field_sources or {})
                filed_row = existing.source in FILED_SOURCES
                for key, value in values.items():
                    if key in ("period_type", "period_end"):
                        continue
                    if _filed_value(existing, sources, key):
                        continue  # an exchange-filed value is never replaced or stripped by Yahoo (Yahoo only fills its gaps)
                    if filed_row and key == "currency":
                        continue
                    if value is None and getattr(existing, key, None) is not None and sources.get(key, {}).get("source") not in (None, "yfinance"):
                        continue  # a gap this refresh still cannot fill: keep the gap-filled value and its provenance
                    setattr(existing, key, value)
                    if value is None:
                        continue
                    if filed_row:
                        # a gap on a filed row: Yahoo's value is labelled as Yahoo's (no statement basis), never as the filing's
                        sources[key] = {"source": "yfinance", "fetched_at": observed_at.isoformat(), "derived": False}
                    else:
                        sources.pop(key, None)  # the primary provider now supplies it; provenance reverts to the row source
                existing.field_sources = sources or None
                if not filed_row:
                    existing.source = "yfinance"
                    existing.fetched_at = observed_at
            _merge_yahoo_extras(existing, extras_in, observed_at)
            rows.append(existing)

    snapshot_values = data["snapshot"]
    snapshot = db.scalar(
        select(InstrumentSnapshot).where(InstrumentSnapshot.instrument_id == instrument.id)
    )
    if snapshot is None:
        snapshot = InstrumentSnapshot(
            id=uuid4(),
            instrument_id=instrument.id,
            source="yfinance",
            fetched_at=observed_at,
            **snapshot_values,
        )
        db.add(snapshot)
    else:
        for key, value in snapshot_values.items():
            setattr(snapshot, key, value)
        snapshot.source = "yfinance"
        snapshot.fetched_at = observed_at
    if data.get("valuation_inputs"):
        valuation_inputs.store(db, instrument.id, "yfinance", data["valuation_inputs"], observed_at)
    db.commit()
    for row in rows:
        db.refresh(row)
    db.refresh(snapshot)
    from app.services import point_in_time
    point_in_time.record_fundamental_snapshot(db, instrument.id, rows, data.get("valuation_inputs"), now=observed_at)       # dated, append-only copy of what was seen today
    return rows, snapshot


def is_stale(fetched_at: datetime, now: datetime | None = None) -> bool:
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    timestamp = fetched_at.replace(tzinfo=timezone.utc) if fetched_at.tzinfo is None else fetched_at
    return (reference - timestamp).total_seconds() > 95 * 24 * 60 * 60
