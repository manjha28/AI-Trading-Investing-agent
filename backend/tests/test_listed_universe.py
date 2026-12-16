"""Every NSE/BSE listed company for the nightly research and multibagger screen. All master rows below are TEST DATA (made-up security ids, real-format ISINs)."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import research_daily
from app.config import settings
from app.db import Base
from app.models import Instrument, InstrumentProviderIdentifier
from app.services import listed_universe


def row(exch, sid, sym, isin, series="EQ", segment="E", instrument="EQUITY", name=None):
    return {"EXCH_ID": exch, "SEGMENT": segment, "SECURITY_ID": sid, "SYMBOL_NAME": sym, "UNDERLYING_SYMBOL": sym, "INSTRUMENT": instrument,
            "SERIES": series, "ISIN": isin, "DISPLAY_NAME": name or f"{sym} Ltd (test)"}


TEST_MASTER = [
    row("BSE", "500325", "RELTEST", "INE002A01018", series="A"),          # dual listed: the NSE row wins
    row("NSE", "2885", "RELTEST", "INE002A01018"),
    row("BSE", "512345", "BSEONLY", "INE123B01011", series="X"),          # BSE only, group X
    row("NSE", "7777", "SMETEST", "INE999C01012", series="SM"),           # NSE SME series
    row("NSE", "8888", "BETEST", "INE888D01013", series="BE"),            # trade-for-trade
    row("NSE", "1111", "NIFTYBEESX", "INF204K01ZH0"),                     # fund ISIN: excluded
    row("NSE", "2222", "PARTPAID", "IN9002A01024", series="E1"),          # partly paid: excluded
    row("NSE", "3333", "REITTEST", "INE041025011", series="RR"),          # REIT units (security type 25): excluded
    row("NSE", "4444", "RELFUT", "INE002A01018", segment="D", instrument="FUTSTK"),  # derivative: excluded
    row("MCX", "5555", "GOLDX", "INE555E01015"),                           # other exchange: excluded
]


@pytest.fixture
def test_engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_one_listing_per_company_nse_first_and_only_equity_shares():
    chosen = listed_universe.listed_rows(TEST_MASTER)
    assert [(r["EXCH_ID"], r["SECURITY_ID"]) for r in chosen] == [("NSE", "8888"), ("NSE", "2885"), ("NSE", "7777"), ("BSE", "512345")]


def test_ensure_instruments_creates_missing_rows_and_reuses_existing(test_engine):
    with Session(test_engine) as db:
        existing = Instrument(symbol="RELTEST", display_name="Reliance (test)", asset_class="equity", venue="NSE", currency="INR", country="IN",
                              timezone="Asia/Kolkata", created_at=datetime.now(timezone.utc))
        existing.provider_identifiers.append(InstrumentProviderIdentifier(provider="dhan", provider_instrument_id="2885|NSE_EQ", provider_symbol="RELTEST",
                                                                          is_verified=True, last_seen_at=datetime.now(timezone.utc)))
        db.add(existing)
        db.commit()
        ids = listed_universe.ensure_instruments(db, listed_universe.listed_rows(TEST_MASTER))
        assert len(ids) == 4 and existing.id in ids
        assert db.scalar(select(Instrument).where(Instrument.symbol == "RELTEST")) is not None
        assert len(db.scalars(select(Instrument).where(Instrument.symbol == "RELTEST")).all()) == 1      # not duplicated
        bse = db.scalar(select(Instrument).where(Instrument.symbol == "BSEONLY"))
        assert bse.venue == "BSE" and bse.instrument_kind == "stock"
        assert [m.provider_instrument_id for m in bse.provider_identifiers] == ["512345|BSE_EQ"]
        again = listed_universe.ensure_instruments(db, listed_universe.listed_rows(TEST_MASTER))
        assert again == ids                                                                                # a second pass creates nothing new


def test_research_universe_keeps_own_stocks_first_then_every_listed_company(test_engine, monkeypatch):
    with Session(test_engine) as db:
        listed = listed_universe.listed_instruments(db, rows=TEST_MASTER)
        own = [listed[2]]                                                        # e.g. a watchlist stock that is also listed
        monkeypatch.setattr(research_daily, "user_universe", lambda _db, _uid: list(own))
        monkeypatch.setattr(listed_universe, "listed_instruments", lambda _db: listed)
        out = research_daily.research_universe(db, "owner")
        assert out[0].id == own[0].id and len(out) == 4 and len({i.id for i in out}) == 4
        monkeypatch.setattr(settings, "research_all_listed_enabled", False)
        assert [i.id for i in research_daily.research_universe(db, "owner")] == [own[0].id]


def test_no_master_loaded_means_no_guessing(monkeypatch, test_engine):
    from app.broker_adapters import DhanAdapter
    monkeypatch.setattr(DhanAdapter, "_scrip_master_cache", None)
    with Session(test_engine) as db:
        assert listed_universe.listed_instrument_ids(db) == []


def test_unfinished_pass_continues_outside_the_trading_window_only():
    from zoneinfo import ZoneInfo
    at = lambda d, h, m=0: datetime(2026, 11, d, h, m, tzinfo=ZoneInfo("Asia/Kolkata"))  # noqa: E731
    assert research_daily.may_catch_up(at(20, 22))          # Fri 22:00
    assert research_daily.may_catch_up(at(20, 3))           # Fri 03:00, before the open
    assert not research_daily.may_catch_up(at(20, 9, 30))   # Fri 09:30, market hours
    assert not research_daily.may_catch_up(at(20, 16, 0))   # Fri 16:00, before the nightly run
    assert research_daily.may_catch_up(at(21, 12))          # Saturday noon


def test_cycle_skips_done_stocks_in_one_query_and_reports_capped(monkeypatch):
    stocks = [SimpleNamespace(id=i, symbol=f"T{i}") for i in range(5)]
    ran = []

    class FakeSession:
        def __init__(self, *_a, **_k): pass
        def __enter__(self): return self
        def __exit__(self, *_a): return False
        def scalars(self, *_a, **_k): return ["owner"]
        def scalar(self, *_a, **_k): return None
        def rollback(self): pass

    monkeypatch.setattr(research_daily, "Session", FakeSession)
    monkeypatch.setattr(research_daily, "_blue_sky_review_once_a_day", lambda now: None)
    monkeypatch.setattr(research_daily, "research_universe", lambda db, uid: stocks)
    monkeypatch.setattr(research_daily, "done_with_close", lambda db, uid, now: {0, 1})
    from app.services import call_book
    monkeypatch.setattr(call_book, "skip_research", lambda db, uid, now: set())
    monkeypatch.setattr(research_daily.research_pipeline, "run_instrument_research", lambda db, uid, inst: ran.append(inst.id))
    monkeypatch.setattr(settings, "research_daily_max_per_cycle", 2)
    monkeypatch.setattr(settings, "research_daily_pause_seconds", 0)
    out = research_daily._run_cycle(datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc))
    assert ran == [2, 3] and out["skipped"] == 2 and out["capped"] == 1
    monkeypatch.setattr(settings, "research_daily_max_per_cycle", 10)
    ran.clear()
    out = research_daily._run_cycle(datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc))
    assert ran == [2, 3, 4] and out["capped"] == 0


def test_report_shows_wider_market_stocks_only_with_a_current_buy_signal(test_engine, monkeypatch):
    from uuid import uuid4

    from app.models import InstrumentResearchBrief, InstrumentResearchRun
    from app.services import research_pipeline, research_report
    owner = uuid4()
    cutoff = datetime(2026, 11, 20, 10, 15, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        listed = listed_universe.listed_instruments(db, rows=TEST_MASTER)
        monkeypatch.setattr(research_daily, "research_universe", lambda _db, _uid: listed)

        def brief(inst, rec, finished):     # TEST DATA: a stored brief with one recommendation per horizon
            run = InstrumentResearchRun(instrument_id=inst.id, user_id=owner, started_at=finished, finished_at=finished, status="complete")
            db.add(run)
            db.flush()
            db.add(InstrumentResearchBrief(run_id=run.id, instrument_id=inst.id, renderer="template", created_at=finished,
                                           sections={"assessment": {"horizons": {"swing": {"recommendation": rec}, "positional": {"recommendation": "HOLD"}}}}))
        fresh, old = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc), datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)
        brief(listed[0], "BUY", fresh)       # current buy: shown
        brief(listed[1], "HOLD", fresh)      # current, no buy: hidden unless the stock verdict says buy
        brief(listed[2], "BUY", old)         # buy, but not current: hidden
        db.commit()
        base = {listed[3].id}                # the owner's own stock is never counted as "wider"
        got = research_report.wide_candidates(db, owner, base, set(), cutoff)
        assert [i.id for i in got] == [listed[0].id]
        monkeypatch.setattr(research_pipeline, "latest_brief", lambda *_a: pytest.fail("an unchanged brief must not be read again"))
        got = research_report.wide_candidates(db, owner, base, {listed[1].id}, cutoff)
        assert [i.id for i in got] == [listed[0].id, listed[1].id]
        monkeypatch.setattr(settings, "research_all_listed_enabled", False)
        assert research_report.wide_candidates(db, owner, base, set(), cutoff) == []
