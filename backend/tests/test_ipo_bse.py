"""BSE source: parsers against real captured shapes (tests.bse_fixtures), the browser-driven BseSource's pacing/error-counting/raw-storage (with a fake
``visit`` standing in for the real browser), and the store-level matching that keeps a company found on both exchanges from being stored twice."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.research.ipo import parse as P
from app.research.ipo import sources as S
from app.research.ipo import store
from test_research_pipeline import test_engine  # noqa: F401
from tests import bse_fixtures as F


# --- parse.py -----------------------------------------------------------------------------------------------------

def test_bse_issue_fields_reads_the_sme_rows():
    rows = F.ISSUE_LIST_SME["Table"]
    govindah = P.bse_issue_fields(rows[0])
    assert govindah["company_name"] == "GOVINDAH NUTRITION LIMITED"
    assert govindah["board"] == "sme"
    assert govindah["open_date"].isoformat() == "2026-12-11"
    assert govindah["close_date"].isoformat() == "2026-12-15"
    assert (govindah["price_low"], govindah["price_high"]) == (Decimal("169.00"), Decimal("178.00"))
    assert govindah["issue_price"] is None               # a band, not a fixed price
    assert govindah["shares_offered"] == 4049600


def test_bse_issue_fields_reads_a_fixed_price_fpo():
    meta = P.bse_issue_fields(F.ISSUE_LIST_SME["Table"][3])
    assert (meta["price_low"], meta["price_high"], meta["issue_price"]) == (Decimal("77.00"), Decimal("77.00"), Decimal("77.00"))


def test_bse_issue_fields_refuses_a_buyback_row():
    with pytest.raises(P.FormatUnrecognised):
        P.bse_issue_fields(F.ISSUE_LIST_SME["Table"][1])         # MANINFRA: IR_flag BuyBack, not a fresh issue


def test_bse_issue_fields_refuses_a_row_naming_no_platform():
    # a hypothetical IPO/FPO row that still names no exchange platform (BSE's answer sometimes nulls it for non-fresh issues; guard the shape anyway)
    row = {**F.ISSUE_LIST_SME["Table"][0], "eXCHANGE_PLATFORM": None}
    with pytest.raises(P.FormatUnrecognised):
        P.bse_issue_fields(row)


def test_bse_issue_fields_recognises_mainboard_too():
    fields = P.bse_issue_fields(F.ISSUE_LIST_ALL_EXTRA_ROW)
    assert fields["board"] == "mainboard"


def test_bse_issue_fields_refuses_a_row_without_a_name():
    with pytest.raises(P.FormatUnrecognised):
        P.bse_issue_fields({**F.ISSUE_LIST_SME["Table"][0], "Scrip_Name": None, "LONG_NAME": None})


def test_bse_detail_fields_reads_lot_min_bid_and_document_link():
    f = P.bse_detail_fields(F.IPO_DETAILS_SME)
    assert f["lot_size"] == 800
    assert f["min_bid_quantity"] == 1600
    assert f["document_url"] == "https://www.bseindia.com/downloads/ipo/RHP&GID_101220262131.zip"


def test_bse_detail_fields_refuses_an_unknown_shape():
    with pytest.raises(P.FormatUnrecognised):
        P.bse_detail_fields({"not_table_rows": []})


def test_bse_demand_curve_reads_the_latest_price_quantity_rows():
    curve = P.bse_demand_curve(F.IPO_BBS_SME)
    assert curve[0] == {"price": Decimal("169.00"), "quantity": 4942400}
    assert len(curve) == 3                               # IPONO_2 (the first array with Price/Quantity rows), not IPONO_3


def test_bse_demand_curve_refuses_an_answer_with_no_price_quantity_rows():
    with pytest.raises(P.FormatUnrecognised):
        P.bse_demand_curve({"IPONO_0": [{"ScripName": "x"}]})


# --- store.py: cross-exchange matching ----------------------------------------------------------------------------

def test_upsert_bse_issue_matches_an_nse_stored_company_by_name(test_engine):  # noqa: F811
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        nse_fields = P.issue_fields({"companyName": "Govindah Nutrition Limited", "symbol": None, "issueStartDate": "11-Dec-2026", "issueEndDate": "15-Dec-2026"}, "open")
        nse_issue = store.upsert_issue(db, nse_fields, source="nse_current", raw={}, now=now)
        assert nse_issue.exchange == "nse"

        bse_fields = P.bse_issue_fields(F.ISSUE_LIST_SME["Table"][0])
        bse_fields["status"] = "open"
        matched, created = store.upsert_bse_issue(db, bse_fields, raw=F.ISSUE_LIST_SME["Table"][0], now=now)
        assert created is False
        assert matched.id == nse_issue.id
        assert matched.exchange == "nse"                     # BSE never relabels a company already known from NSE
        assert matched.lot_size is None                       # BSE's list-level row carries no lot size to fill (it only has dates/price band/size)


def test_upsert_bse_issue_creates_a_bse_only_company(test_engine):  # noqa: F811
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        fields = P.bse_issue_fields(F.ISSUE_LIST_SME["Table"][0])
        fields["status"] = "open"
        issue, created = store.upsert_bse_issue(db, fields, raw=F.ISSUE_LIST_SME["Table"][0], now=now)
        assert created is True
        assert issue.exchange == "bse"
        assert issue.board == "sme"
        assert issue.raw["bse"]["Scrip_cd"] == 4981


def test_upsert_bse_issue_never_overwrites_a_value_the_matched_row_already_has(test_engine):  # noqa: F811
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        fields = P.bse_issue_fields(F.ISSUE_LIST_SME["Table"][0])
        fields["status"] = "open"
        issue, _ = store.upsert_bse_issue(db, fields, raw={}, now=now)
        assert issue.price_high == Decimal("178.00")
        changed = {**fields, "price_high": Decimal("999.00")}
        again, created = store.upsert_bse_issue(db, changed, raw={}, now=now)
        assert created is False
        assert again.price_high == Decimal("178.00")          # the value already known is kept, not replaced


# --- sources.py: BseSource (a fake visit() stands in for the real browser) -----------------------------------------

def _responses(*pairs: tuple[str, object]) -> list[tuple[str, object]]:
    return list(pairs)


def test_bse_source_fetch_returns_the_wanted_answers_and_stores_them_raw(tmp_path):
    visited = []

    def fake_visit(url):
        visited.append(url)
        return _responses(("https://api.bseindia.com/BseIndiaAPI/api/GetPublicIssue_par_updated/w?flag=1", F.ISSUE_LIST_SME),
                          ("https://api.bseindia.com/BseIndiaAPI/api/Mkt_GetTicker_ng/w", {"Table": []}))
    c = S.BseSource(tmp_path, visit=fake_visit, sleep=lambda _s: None)
    got = c.fetch("https://www.bseindia.com/markets/publicissues/ipoissues", {"list": "GetPublicIssue_par_updated"}, now=datetime(2026, 12, 15, tzinfo=timezone.utc))
    assert got == {"list": F.ISSUE_LIST_SME}
    assert visited == ["https://www.bseindia.com/markets/publicissues/ipoissues"]
    saved = list((tmp_path / "bse").glob("*.json"))
    assert len(saved) == 1 and "bse_list_" in saved[0].name


def test_bse_source_paces_between_fetches(tmp_path):
    clock = [0.0]
    sleeps = []
    c = S.BseSource(tmp_path, min_interval=5.0, visit=lambda _u: [], sleep=lambda s: sleeps.append(s))
    import app.research.ipo.sources as sources_mod
    orig_monotonic = sources_mod.time.monotonic
    sources_mod.time.monotonic = lambda: clock[0]
    try:
        c.fetch("u1", {})
        assert sleeps == []
        clock[0] = 1.0
        c.fetch("u2", {})
        assert sleeps == [4.0]
    finally:
        sources_mod.time.monotonic = orig_monotonic


def test_bse_source_stops_after_max_consecutive_errors(tmp_path):
    c = S.BseSource(tmp_path, max_consecutive_errors=2, visit=lambda _u: [], sleep=lambda _s: None)
    assert c.fetch("u", {"list": "GetPublicIssue"}) == {}             # answered, but not with what was wanted: 1st failure
    with pytest.raises(S.BseBlocked):
        c.fetch("u", {"list": "GetPublicIssue"})                      # 2nd failure: stopped


def test_bse_source_a_browser_crash_counts_as_a_failure_too(tmp_path):
    def boom(_url):
        raise RuntimeError("the browser crashed")
    c = S.BseSource(tmp_path, max_consecutive_errors=1, visit=boom, sleep=lambda _s: None)
    with pytest.raises(S.BseBlocked):
        c.fetch("u", {"list": "GetPublicIssue"})


def test_bse_client_raises_ipo_source_off_when_disabled(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "ipo_bse_enabled", False)
    with pytest.raises(S.IpoSourceOff):
        S.bse_client()
