"""IPO analyser. TEST FIXTURES ONLY: every company, symbol, number and document line below is made up for these tests and never reaches a runtime path
(no file here is read by the app; the fake NSE client exists only inside the tests)."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.orm import Session

from app.config import settings
from app.models.ipo import IpoIssue, IpoOutcome, IpoSubscriptionSnapshot
from app.research.ipo import allotment, documents as D, model as M, outcomes, parse as P, reader, service as SV, sources as S, store
from app.services.nse_data import PoliteNse
from test_research_pipeline import client, register, test_engine  # noqa: F401

FIXTURE_ACTIVE_CATEGORY = {   # TEST FIXTURE: shape of NSE's ipo-active-category answer, values made up
    "dataList": [
        {"srNo": "1", "category": "Qualified Institutional Buyers(QIBs)", "noOfShareOffered": "1,000,000", "noOfSharesBid": "45,000,000", "noOfTotalMeant": "45.00"},
        {"srNo": "1(a)", "category": "Foreign Institutional Investors(FIIs)", "noOfShareOffered": "", "noOfSharesBid": "20,000,000", "noOfTotalMeant": ""},
        {"srNo": "2", "category": "Non Institutional Investors", "noOfShareOffered": "750,000", "noOfSharesBid": "15,000,000", "noOfTotalMeant": "20.00"},
        {"srNo": "2.1", "category": "bNII (bids above Rs 10 lakhs)", "noOfShareOffered": "500,000", "noOfSharesBid": "11,000,000", "noOfTotalMeant": "22.00"},
        {"srNo": "2.2", "category": "sNII (bids upto Rs 10 lakhs)", "noOfShareOffered": "250,000", "noOfSharesBid": "4,000,000", "noOfTotalMeant": "16.00"},
        {"srNo": "3", "category": "Retail Individual Investors(RIIs)", "noOfShareOffered": "1,750,000", "noOfSharesBid": "14,000,000", "noOfTotalMeant": "8.00"},
        {"srNo": "4", "category": "Employees", "noOfShareOffered": "10,000", "noOfSharesBid": "30,000", "noOfTotalMeant": "3.00"},
        {"srNo": "", "category": "Total", "noOfShareOffered": "3,510,000", "noOfSharesBid": "74,030,000", "noOfTotalMeant": "21.09"},
    ],
    "updateTime": "12-Dec-2026 15:00:00",
}


# --- parsers ------------------------------------------------------------------------------------------------------------

def test_dates_prices_and_numbers_never_guess():
    assert P.parse_date("26-Mar-2024") == date(2024, 3, 26)
    assert P.parse_date("22-MAR-2024") == date(2024, 3, 22)
    assert P.parse_date("2024-03-26") == date(2024, 3, 26)
    assert P.parse_date("-") is None and P.parse_date("soon") is None
    assert P.parse_price_band("Rs.200 to Rs.210") == (Decimal("200"), Decimal("210"))
    assert P.parse_price_band("₹1,040 - ₹1,095") == (Decimal("1040"), Decimal("1095"))
    assert P.parse_price_band("Rs.210") == (Decimal("210"), Decimal("210"))
    assert P.parse_price_band("[●]") == (None, None)
    assert P.parse_decimal("1,23,456.50") == Decimal("123456.50")
    assert P.parse_decimal("-") is None and P.parse_decimal("abc") is None
    assert P.parse_decimal(0.1) == Decimal("0.1")          # via str, never Decimal(float)


def test_category_names_map_to_canonical_and_subrows_are_skipped():
    assert P.canon_category("Qualified Institutional Buyers (excluding Anchor)") == "qib"
    assert P.canon_category("Anchor Investors") == "anchor"
    assert P.canon_category("Non Institutional Investors") == "nii"
    assert P.canon_category("bNII (bids above Rs 10 lakhs)") == "bnii"
    assert P.canon_category("sNII (bids upto Rs 10 lakhs)") == "snii"
    assert P.canon_category("Retail Individual Investors(RIIs)") == "retail"
    assert P.canon_category("Foreign Institutional Investors(FIIs)") is None
    assert P.canon_category("Total") == "total"


def test_active_category_answer_parses_with_exchange_times():
    table = P.find_category_table({"wrapper": FIXTURE_ACTIVE_CATEGORY})
    cats = P.categories_from_rows(table)
    assert cats["qib"]["times"] == 45.0 and cats["qib"]["offered"] == 1_000_000
    assert cats["bnii"]["times"] == 22.0 and cats["snii"]["times"] == 16.0
    assert cats["retail"]["times"] == 8.0 and cats["total"]["times"] == 21.09
    assert "anchor" not in cats
    assert P.update_time(FIXTURE_ACTIVE_CATEGORY) == datetime(2026, 12, 12, 15, 0)
    with pytest.raises(P.FormatUnrecognised):
        P.categories_from_rows([{"category": "Something else", "x": 1}])


def test_times_is_computed_from_bid_and_offered_only_when_missing():
    cats = P.categories_from_rows([{"category": "QIB", "noOfShareOffered": "100", "noOfSharesBid": "250"}, {"category": "Total", "noOfShareOffered": "200", "noOfSharesBid": "300"}])
    assert cats["qib"]["times"] == 2.5 and cats["total"]["times"] == 1.5


def test_nii_is_added_from_its_two_halves_when_the_exchange_lists_only_halves():
    cats = P.categories_from_rows([{"category": "bNII", "noOfShareOffered": "100", "noOfSharesBid": "300"}, {"category": "sNII", "noOfShareOffered": "50", "noOfSharesBid": "50"}])
    assert cats["nii"]["times"] == round(350 / 150, 4)


def test_issue_rows_from_current_and_past_lists_and_sme_detection():
    cur = P.issue_fields({"symbol": "TESTCO", "companyName": "Testco Fixture Limited", "series": "EQ", "issueStartDate": "10-Dec-2026", "issueEndDate": "12-Dec-2026",
                          "issuePrice": "Rs.200 to Rs.210", "noOfSharesOffered": "3510000"}, "open")
    assert cur["symbol"] == "TESTCO" and cur["price_high"] == Decimal("210") and cur["issue_price"] is None and cur["board"] == "mainboard"
    past = P.issue_fields({"symbol": "OLDCO", "companyName": "Oldco Fixture Ltd", "ipoStartDate": "22-MAR-2024", "ipoEndDate": "26-MAR-2024", "priceRange": "Rs.95 to Rs.100",
                           "issuePrice": "Rs.100", "listingDate": "02-APR-2024", "securityType": "Equity"}, "listed")
    assert past["issue_price"] == Decimal("100") and past["listing_date"] == date(2024, 4, 2)
    assert P.board_of({"securityType": "SME"}) == "sme" and P.board_of({"series": "ST"}) == "sme"
    with pytest.raises(P.FormatUnrecognised):
        P.issue_fields({"symbol": "X"}, "open")


# --- allotment notice ---------------------------------------------------------------------------------------------------

def test_allotment_notice_rows_are_kept_only_when_their_numbers_agree():
    page = "\n".join([   # TEST FIXTURE lines in the layout of a Basis of Allotment table (made-up numbers)
        "Sr. No Category No. of Applications No. of Equity Shares No. of Shares Reserved No. of times Subscribed Amount",
        "1 Retail Individual Investors 4,52,113 3,25,00,000 25,00,000 13.00 6,825,000,000.00",
        "2 Non Institutional Investors 12,345 1,80,00,000 10,00,000 18.00 3,780,000,000.00",
        "3 Qualified Institutional Buyers (excluding Anchor) 120 9,00,00,000 15,00,000 60.00 18,900,000,000.00",
        "4 Employees 300 30,000 10,000 9.99 630,000.00",     # 30,000 / 10,000 = 3.0, not 9.99: a misread row, dropped
        "Allotment to Anchor Investors: 22,50,000 Equity Shares were allotted to 21 Anchor Investors at ₹210 per Equity Share.",
    ])
    got = allotment.parse_notice([page])
    cats = got["categories"]
    assert cats["retail"]["times"] == 13.0 and cats["retail"]["applications"] == 452113
    assert cats["qib"]["times"] == 60.0 and "employee" not in cats
    assert got["anchor_shares"] == 2_250_000 and got["anchor_price"] == "210"
    with pytest.raises(P.FormatUnrecognised):
        allotment.parse_notice(["nothing useful here"])


# --- document reader ----------------------------------------------------------------------------------------------------

def _fixture_doc() -> list[str]:
    """TEST FIXTURE: a tiny offer document (made-up company and numbers) with a table of contents, the offer summary, summary financials and other chapters."""
    toc = "TABLE OF CONTENTS\nRISK FACTORS 30\nCAPITAL STRUCTURE 80\nOBJECTS OF THE OFFER 95\nOUR BUSINESS 140\nOUR MANAGEMENT 200"
    summary = ("SUMMARY OF THE OFFER DOCUMENT\nThe Offer comprises a Fresh Issue of up to 1,00,00,000 Equity Shares aggregating up to ₹ 4,000.00 million and an Offer for Sale of up to "
               "50,00,000 Equity Shares by the Selling Shareholders.")
    fin = ("SUMMARY FINANCIAL INFORMATION\n(₹ in million, except per share data)\nParticulars Six months ended September 30, 2026 March 31, 2026 March 31, 2025 March 31, 2024\n"
           "Revenue from operations 3,000.00 5,000.00 4,000.00 2,500.00\nRestated profit for the year 300.00 500.00 (100.00) 200.00\n"
           "Net worth 4,500.00 4,200.00 3,700.00 3,800.00\nTotal borrowings 900.00 1,000.00 1,200.00 1,100.00\nDiluted EPS 3.00 5.00 (1.00) 2.00")
    risk = "RISK FACTORS\nWe depend on our top ten customers, who contributed 62.5% of our revenue from operations in Fiscal 2026."
    objects = "OBJECTS OF THE OFFER\nRepayment of borrowings: ₹ 2,000.00 million. General corporate purposes: ₹ 900.00 million."
    business = "OUR BUSINESS\nWe make test widgets for fixture customers."
    return [toc, summary, fin, risk, objects, business]


def test_sections_skip_the_table_of_contents_and_numbers_match_their_periods():
    pages = _fixture_doc()
    got = D.read(pages, price_high=Decimal("210"))
    assert got["sections"]["risk_factors"] == {"from_page": 4, "to_page": 4}
    assert got["sections"]["offer_summary"]["from_page"] == 2
    fin = got["facts"]["financials"]
    assert fin["revenue"]["values"] == {"stub": "300", "FY2026": "500", "FY2025": "400", "FY2024": "250"}          # ₹ million -> crore
    assert fin["pat"]["values"]["FY2025"] == "-10" and fin["eps_diluted"]["values"]["FY2026"] == "5"
    offer = got["facts"]["offer"]
    assert offer["fresh_issue_cr"]["value"] == "400" and offer["ofs_shares"]["value"] == 5_000_000
    d = got["facts"]["derived"]
    assert d["revenue_cagr_pct"] == round(((500 / 250) ** 0.5 - 1) * 100, 1)
    assert d["loss_in_any_year"] is True and d["loss_latest_year"] is False
    assert d["issue_pe"] == 42.0 and d["debt_to_net_worth"] == round(100 / 420, 2)


def test_a_row_whose_numbers_do_not_match_its_periods_is_left_unread():
    pages = ["SUMMARY FINANCIAL INFORMATION\n(₹ in million)\nParticulars March 31, 2026 March 31, 2025 March 31, 2024\nRevenue from operations 5,000.00 4,000.00"]
    assert "revenue" not in D.read(pages)["facts"]["financials"]


def test_flags_come_from_code_facts_and_verified_answers_only():
    pages = _fixture_doc()
    got = D.read(pages, price_high=Decimal("210"))
    answers = {"customer_concentration": {"answer": "yes", "verified": True, "page": 4},
               "auditor_remarks": {"answer": "yes", "verified": False, "page": 9}}     # unverified: not used
    flags = D.flags(got["facts"], answers)
    codes = {f["code"] for f in flags}
    assert "loss_earlier_year" in codes and "customer_concentration" in codes and "auditor_remarks" not in codes
    assert [f["level"] for f in flags] == sorted([f["level"] for f in flags], key=["red", "amber", "good"].index)


def test_reader_keeps_only_answers_whose_quote_is_on_the_named_page(monkeypatch):
    pages = _fixture_doc()
    sections = D.split_sections(pages)

    def fake_call(payload: dict[str, Any]) -> dict[str, Any]:
        text = payload["contents"][0]["parts"][0]["text"]
        if "Section: risk_factors" in text:
            body = {"answers": [{"id": "customer_concentration", "answer": "yes", "summary": "Top ten customers are most of revenue.",
                                 "quote": "top ten customers, who contributed 62.5% of our revenue", "page": 4},
                                {"id": "auditor_remarks", "answer": "yes", "summary": "made up", "quote": "the auditor qualified the accounts", "page": 4}]}
        else:
            body = {"answers": []}
        import json
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(body)}]}}]}
    answers, model = reader.ask(pages, sections, call=fake_call)
    assert answers["customer_concentration"]["verified"] is True
    assert answers["auditor_remarks"]["verified"] is False and "not found" in answers["auditor_remarks"]["note"]
    assert answers["peer_pe"]["section_missing"] is True


def test_reader_asks_nothing_when_ai_is_off(monkeypatch):
    monkeypatch.setattr(settings, "ai_enabled", False)
    assert reader.ask(_fixture_doc(), {}) == ({}, None)


def test_draft_to_red_herring_changes_are_listed():
    old = {"facts": {"offer": {"fresh_issue_cr": {"value": "400", "page": 2}}, "financials": {}}, "answers": {}}
    new = {"facts": {"offer": {"fresh_issue_cr": {"value": "350", "page": 3}}, "financials": {}}, "answers": {}}
    assert D.compare(old, new) == [{"what": "offer.fresh_issue_cr", "draft": "400", "red_herring": "350", "page": 3}]


# --- model --------------------------------------------------------------------------------------------------------------

def _fixture_frame(n_per_year: int = 60, seed: int = 7) -> pd.DataFrame:
    """TEST FIXTURE: made-up issues where heavy QIB demand tends to list higher. Exists only to exercise the training code."""
    rng = np.random.default_rng(seed)
    rows = []
    for yr in range(2019, 2027):
        for i in range(n_per_year):
            qib = float(rng.lognormal(2.0, 1.4))
            tot = qib * float(rng.uniform(0.3, 0.9))
            p = 1 / (1 + np.exp(-(np.log1p(qib) - 2.3) * 2.2))
            y = int(rng.uniform() < p)
            feats = M.feature_row(categories={"qib": {"times": qib}, "nii": {"times": tot}, "retail": {"times": tot / 2}, "total": {"times": tot}},
                                  open_date=date(yr, 1 + i % 12, 1), size_cr=Decimal(str(round(float(rng.uniform(100, 5000)), 2))), nifty_30d_pct=None, analysis=None)
            rows.append({**feats, "y": y, "gain_pct": float(rng.normal(25 if y else -8, 10)), "listed_on": pd.Timestamp(date(yr, 1 + i % 12, 10))})
    return pd.DataFrame(rows)


def test_training_tests_each_year_against_the_rule_and_reports_a_state():
    doc = M.train(_fixture_frame())
    years = {y["year"]: y for y in doc["validation"]["years"]}
    assert set(years) == {2024, 2025, 2026} and all(y["status"] == "tested" for y in years.values())
    assert all("rule_auc" in y and "auc" in y for y in years.values())
    assert doc["state"] in {"passed", "learning"} and doc["weights"]
    sc = M.score(doc, M.feature_row(categories={"qib": {"times": 80}, "total": {"times": 40}, "retail": {"times": 20}, "nii": {"times": 40}}, open_date=date(2026, 12, 1),
                                    size_cr=Decimal("800"), nifty_30d_pct=None, analysis=None))
    assert sc is not None and 0 <= sc["p_higher"] <= 1


def test_too_few_issues_is_not_trained_and_nothing_is_scored():
    doc = M.train(_fixture_frame(n_per_year=5))
    assert doc["state"] == "not_trained" and "model" not in doc
    assert M.score(doc, M.feature_row(categories={"qib": {"times": 5}, "total": {"times": 5}}, open_date=None, size_cr=None, nifty_30d_pct=None, analysis=None)) is None


def test_decision_rules():
    lot = Decimal("14700")
    a = M.decide(p_higher=0.8, expected_gain_pct=30, retail_times=10, lot_value=lot, red_flags=0)
    assert a["verdict"] == "apply" and a["allotment_chance"] == 0.1 and a["expected_value"] == "441"
    assert M.decide(p_higher=0.8, expected_gain_pct=30, retail_times=10, lot_value=lot, red_flags=1)["verdict"] == "apply_small"
    assert M.decide(p_higher=0.6, expected_gain_pct=10, retail_times=10, lot_value=lot, red_flags=0)["verdict"] == "apply_small"
    assert M.decide(p_higher=0.4, expected_gain_pct=-5, retail_times=10, lot_value=lot, red_flags=0)["verdict"] == "skip"
    unknown_lot = M.decide(p_higher=0.8, expected_gain_pct=30, retail_times=10, lot_value=None, red_flags=0)
    assert unknown_lot["verdict"] == "apply_small" and unknown_lot["expected_value"] is None
    assert M.decide(p_higher=None, expected_gain_pct=None, retail_times=None, lot_value=None, red_flags=0)["verdict"] is None


# --- listing outcome ----------------------------------------------------------------------------------------------------

def _bar(day: date, o: str, c: str) -> Any:
    return SimpleNamespace(timestamp=datetime(day.year, day.month, day.day, 3, 45, tzinfo=timezone.utc), open=Decimal(o), close=Decimal(c))


def test_outcome_needs_a_candle_on_the_listing_day():
    listing = date(2026, 12, 17)
    bars = [_bar(listing + timedelta(days=i), "260" if i == 0 else "250", "250") for i in range(25)]
    got = outcomes.outcome_from_bars(bars, listing, Decimal("210"))
    assert got["gain_open_pct"] == round(50 / 210 * 100, 2) and got["day30_close"] == Decimal("250")
    assert outcomes.outcome_from_bars(bars[10:], listing, Decimal("210")) is None
    assert outcomes.outcome_from_bars(bars, listing, None)["gain_close_pct"] is None


# --- sources: flag and hosts --------------------------------------------------------------------------------------------

def test_nothing_calls_nse_while_the_flag_is_off(monkeypatch):
    monkeypatch.setattr(settings, "ipo_nse_enabled", False)
    with pytest.raises(S.IpoSourceOff):
        S.client()


def test_documents_only_from_exchange_or_sebi_hosts():
    assert S.pdf_links({"a": "see https://nsearchives.nseindia.com/corporate/ADV_X_01JAN2026.pdf", "b": "https://evil.example/x.pdf"}) == \
        ["https://nsearchives.nseindia.com/corporate/ADV_X_01JAN2026.pdf"]
    assert S.document_kind("Red Herring Prospectus") == "rhp" and S.document_kind("Draft Red Herring Prospectus") == "drhp"


# --- storing and the page -----------------------------------------------------------------------------------------------

class _FakeTransport:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers, self.calls = answers, []

    def request(self, url: str, params: Any = None) -> Any:
        self.calls.append((url, params))
        key = url.rsplit("/", 1)[-1].split("?")[0]
        return SimpleNamespace(json=lambda: self.answers[key])


def _fake_client(tmp_path, answers: dict[str, Any]) -> PoliteNse:
    return PoliteNse(tmp_path, sleep=lambda _s: None, nse=SimpleNamespace(_transport=_FakeTransport(answers)))


def test_calendar_and_bid_snapshot_cycle(test_engine, tmp_path):  # noqa: F811
    now = datetime(2026, 12, 12, 9, 35, tzinfo=timezone.utc)     # 15:05 IST on the fixture's last bidding day
    c = _fake_client(tmp_path, {"ipo-current-issue": [{"symbol": "TESTCO", "companyName": "Testco Fixture Limited", "series": "EQ", "issueStartDate": "10-Dec-2026",
                                                       "issueEndDate": "12-Dec-2026", "issuePrice": "Rs.200 to Rs.210"},
                                                      {"symbol": "SMEFIX", "companyName": "Sme Fixture Ltd", "series": "SM", "issueStartDate": "10-Dec-2026",
                                                       "issueEndDate": "12-Dec-2026", "issuePrice": "Rs.50"}],
                                "all-upcoming-issues": [], "ipo-active-category": FIXTURE_ACTIVE_CATEGORY})
    with Session(test_engine) as db:
        assert SV.refresh_calendar(db, c, now=now) == {"current": 2, "upcoming": 0, "unrecognised": 0}
        got = SV.snapshot_open(db, c, now=now)
        assert got["read"] == 1                                   # the SME issue is not read
        issue = db.query(IpoIssue).filter_by(symbol="TESTCO").one()
        assert issue.status == "open" and issue.price_high == Decimal("210")
        snap = db.query(IpoSubscriptionSnapshot).one()
        assert snap.categories["qib"]["times"] == 45.0 and snap.is_final is False
        assert SV.snapshot_open(db, c, now=now)["read"] == 0      # the same reading is not stored twice
        issue.lot_size = 70
        db.commit()
        v = SV.verdict_for(db, issue, None, now=now)
        assert v["model_state"] == "not_trained" and v["p_higher"] is None and v["rule"]["passes"] is True and v["early"] is False
        late = SV.verdict_for(db, issue, None, now=now + timedelta(hours=2))      # 17:05 IST, still bidding hours, reading 2 hours old
        assert late["held_reason"] and "fresh reading" in late["held_reason"] and late["decision"] is None


def test_status_never_moves_back(test_engine):  # noqa: F811
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        issue = store.upsert_issue(db, {"symbol": "OLDFIX", "company_name": "Oldfix Fixture Ltd", "status": "listed", "listing_date": date(2026, 12, 18)}, source="t", now=now)
        store.upsert_issue(db, {"symbol": "OLDFIX", "company_name": "Oldfix Fixture Ltd", "status": "open", "listing_date": None}, source="t", now=now)
        assert issue.status == "listed" and issue.listing_date == date(2026, 12, 18)


def test_dataset_rows_need_closing_bids_and_an_outcome(test_engine):  # noqa: F811
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        a = store.upsert_issue(db, {"symbol": "AFIX", "company_name": "A Fixture Ltd", "status": "listed", "open_date": date(2025, 3, 1), "close_date": date(2025, 3, 3),
                                    "listing_date": date(2025, 3, 6), "issue_price": Decimal("100")}, source="t", now=now)
        b = store.upsert_issue(db, {"symbol": "BFIX", "company_name": "B Fixture Ltd", "status": "listed", "listing_date": date(2025, 4, 6)}, source="t", now=now)
        store.record_snapshot(db, a, {"qib": {"times": 30.0}, "total": {"times": 12.0}, "retail": {"times": 6.0}}, source="nse_detail",
                              taken_at=datetime(2025, 3, 3, 18, 0, tzinfo=timezone.utc), is_final=True, raw={})
        db.add(IpoOutcome(issue_id=a.id, listing_date=date(2025, 3, 6), issue_price=Decimal("100"), listing_close=Decimal("125"), gain_close_pct=25.0, withdrawn=False,
                          source="dhan", recorded_at=now))
        db.add(IpoOutcome(issue_id=b.id, gain_close_pct=-5.0, withdrawn=False, source="dhan", recorded_at=now))     # no closing bids: left out
        db.commit()
        df = SV.dataset(db)
        assert list(df["symbol"]) == ["AFIX"] and df.iloc[0]["y"] == 1 and round(np.expm1(df.iloc[0]["log_qib"]), 6) == 30.0


def test_ipo_routes_need_a_verified_session_and_carry_the_disclaimer(client, test_engine):  # noqa: F811
    assert client.get("/api/v1/ipos").status_code in {401, 403}
    register(client, test_engine, "ipo@example.com")
    with Session(test_engine) as db:
        issue = store.upsert_issue(db, {"symbol": "PAGEFIX", "company_name": "Pagefix Fixture Ltd", "status": "upcoming", "open_date": date(2099, 1, 5),
                                        "price_low": Decimal("90"), "price_high": Decimal("95")}, source="t")
        db.commit()
        issue_id = str(issue.id)
    body = client.get("/api/v1/ipos").json()
    assert "Decision support, not investment advice" in body["disclaimer"]
    assert body["groups"]["upcoming"][0]["symbol"] == "PAGEFIX" and body["groups"]["upcoming"][0]["price_high"] == "95"
    assert body["model"]["state"] in {"not_trained", "learning", "passed"}
    one = client.get(f"/api/v1/ipos/{issue_id}").json()
    assert one["timeline"][0] == {"what": "Bidding opens", "date": "2099-01-05"} and one["analysis"] is None
    assert one["verdict"]["held_reason"].startswith("No category bids yet")
    assert client.get("/api/v1/ipos/00000000-0000-0000-0000-000000000000").status_code == 404
