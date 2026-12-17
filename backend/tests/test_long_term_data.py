"""Why the long-term view said "Not enough data": filed NSE years wiped by the Yahoo refresh, filings kept only for the owner's own stocks, too short a history,
and an empty Yahoo row hiding the filed years. No network: a fake NSE client and a fake Yahoo fetch."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Instrument, InstrumentFundamental
from app.services import engine_v5, nse_data as nd
from app.services import fundamentals as F

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
SEP_XML = (
    '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:i="x">'
    '<xbrli:context id="OneD"><xbrli:entity/><xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>'
    '<i:RevenueFromOperations contextRef="OneD">1000</i:RevenueFromOperations>'
    '<i:ProfitLossForPeriod contextRef="OneD">120</i:ProfitLossForPeriod>'
    '</xbrli:xbrl>'
).encode()


@pytest.fixture
def db():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    with Session(e) as s:
        yield s
    Base.metadata.drop_all(e)
    e.dispose()


def _inst(db, symbol="ARE&M"):
    i = Instrument(id=uuid4(), symbol=symbol, display_name=symbol, asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                   is_synthetic=False, relink_required=False, created_at=NOW)
    db.add(i)
    db.commit()
    return i


class Client(nd.PoliteNse):
    def __init__(self, tmp_path):
        super().__init__(tmp_path, min_interval=0.0, sleep=lambda s: None, clock=lambda: 0.0)
        self.doc_calls = 0

    def results_old(self, symbol, period, from_date, to_date):
        return []

    def results_new(self, symbol, from_date, to_date):
        return [{"qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "broadcast_Date": "20-Oct-2026 10:00:00",
                 "xbrl": "https://nsearchives.nseindia.com/filings/sep2026.xml", "ixbrl": "https://nsearchives.nseindia.com/filings/sep2026.html"}]

    def document(self, url, *, now=None):
        self.doc_calls += 1
        return SEP_XML


def _yahoo(monkeypatch, **values):
    row = dict(period_type="quarterly", period_end=date(2026, 9, 30), currency="USD", revenue=Decimal("1111"), net_income=Decimal("99"), eps=None, operating_margin=None,
               total_assets=Decimal("5000"), total_liabilities=None, total_equity=None, operating_cash_flow=None, free_cash_flow=None, total_debt=None,
               shares_outstanding=None, extras={})
    row.update(values)
    payload = {"annual": [], "quarterly": [row], "snapshot": {"market_cap": None, "pe": None, "pb": None, "dividend_yield": None, "sector": None, "industry": None}}
    monkeypatch.setattr(F, "fetch_yfinance_fundamentals", lambda _s: {**payload, "quarterly": [dict(row, extras={})]})


def test_yahoo_refresh_never_replaces_or_strips_filed_figures_and_labels_its_gap_fills(db, tmp_path, monkeypatch):
    i = _inst(db)
    nd.sync_results(db, Client(tmp_path), i, since=date(2026, 4, 1), now=NOW)
    _yahoo(monkeypatch)
    F.sync_instrument_fundamentals(db, i, "ARE&M.NS", fetched_at=NOW + timedelta(days=1))
    row = db.scalar(select(InstrumentFundamental))
    assert row.revenue == Decimal("1000") and row.net_income == Decimal("120")                       # the filed figures stay
    assert row.field_sources["revenue"]["source"] == nd.SOURCE and row.field_sources["revenue"]["basis"] == "consolidated"
    assert row.source == nd.SOURCE and row.currency == "INR"                                          # the row stays the filing's
    assert row.total_assets == Decimal("5000") and row.field_sources["total_assets"]["source"] == "yfinance"   # a real gap is filled, labelled as Yahoo's
    assert "basis" not in row.field_sources["total_assets"]


def test_a_filing_whose_figures_an_older_yahoo_refresh_replaced_is_read_and_stored_again(db, tmp_path):
    i = _inst(db)
    client = Client(tmp_path)
    nd.sync_results(db, client, i, since=date(2026, 4, 1), now=NOW)
    assert nd.sync_results(db, client, i, since=date(2026, 4, 1), now=NOW)["skipped"] == 1 and client.doc_calls == 1
    row = db.scalar(select(InstrumentFundamental))
    row.source, row.net_income, row.revenue, row.field_sources = "yfinance", Decimal("99"), Decimal("1111"), None   # what the old Yahoo refresh left behind
    db.commit()
    out = nd.sync_results(db, client, i, since=date(2026, 4, 1), now=NOW)
    assert out["updated"] == 1 and client.doc_calls == 2
    db.refresh(row)
    assert row.net_income == Decimal("120") and row.source == nd.SOURCE and row.field_sources["net_income"]["source"] == nd.SOURCE


def test_history_window_reaches_back_five_filed_years():
    assert nd.annual_history_since(date(2026, 12, 18)) == date(2022, 1, 1)      # FY2022 was filed in May 2022
    assert nd.annual_history_since(date(2027, 5, 10)) == date(2022, 1, 1)       # FY2027 not filed yet: FY2022-FY2026
    assert nd.annual_history_since(date(2027, 6, 1)) == date(2023, 1, 1)


def test_nightly_window_is_deep_until_five_filed_years_are_stored(db):
    i = _inst(db)
    today = date(2026, 12, 18)
    assert nd.results_since(db, i.id, today) == date(2022, 1, 1)
    for y in range(2022, 2027):
        db.add(InstrumentFundamental(id=uuid4(), instrument_id=i.id, period_type="annual", period_end=date(y, 3, 31), currency="INR", source=nd.SOURCE, fetched_at=NOW,
                                     statement_basis="consolidated", revenue=Decimal("1"), field_sources={"revenue": nd.prov("consolidated", NOW.isoformat())}))
    db.commit()
    assert nd.filed_annual_years(db, i.id) == 5
    assert nd.results_since(db, i.id, today) == today - timedelta(days=2 * 365 + 120)


def test_filings_cover_every_nse_stock_the_research_covers_own_stocks_first(db, monkeypatch):
    from app import research_daily
    from app.config import settings
    own, other, bse = _inst(db, "OWN"), _inst(db, "OTHER"), _inst(db, "BSEONLY")
    bse.venue = "BSE"
    db.commit()
    monkeypatch.setattr(research_daily, "user_universe", lambda _db, _u, **k: [own])
    monkeypatch.setattr(research_daily, "research_universe", lambda _db, _u: [own, bse, other])
    assert [i.symbol for i in nd.filings_universe(db, uuid4())] == ["OWN", "OTHER"]
    monkeypatch.setattr(settings, "nse_results_all_listed_enabled", False)
    assert [i.symbol for i in nd.filings_universe(db, uuid4())] == ["OWN"]


def _year(y, basis="consolidated", source="nse_results"):
    fs = {} if basis is None else {k: {"source": source, "basis": basis} for k in ("revenue", "net_income", "total_equity", "operating_cash_flow", "total_debt")}
    ex = {} if basis is None else {"cash": {"value": "5", "source": source, "basis": basis}}
    return SimpleNamespace(period_type="annual", period_end=date(y, 3, 31), statement_basis=basis, field_sources=fs, extra_metrics=ex, revenue=100.0 + y,
                           net_income=10.0, total_equity=50.0, operating_cash_flow=12.0, total_debt=5.0, total_assets=None, shares_outstanding=None, free_cash_flow=None)


def test_an_empty_basisless_row_no_longer_hides_the_filed_years():
    rows = [_year(y) for y in range(2021, 2026)] + [_year(2026, basis=None, source="yfinance")]
    years = engine_v5.last_years(engine_v5.annual_rows(rows), 5)
    assert [r["period_end"].year for r in years] == [2021, 2022, 2023, 2024, 2025]
