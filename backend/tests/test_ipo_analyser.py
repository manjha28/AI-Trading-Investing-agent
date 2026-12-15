"""IPO analyser. TEST FIXTURES ONLY: every company, symbol, number and document line written below is made up for these tests and never reaches a runtime path
(no file here is read by the app; the fake NSE client exists only inside the tests). fixtures/ipo/nse_ipo_answers_2026_12_13.json holds NSE's own answers, copied
and trimmed, only to test that the parsers read the real shapes."""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from sqlalchemy.orm import Session

from app.config import settings
from app.models.ipo import IpoDocumentAnalysis, IpoIssue, IpoOutcome, IpoSubscriptionSnapshot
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
    "updateTime": "11-Dec-2026 15:00:00",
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
    assert P.update_time(FIXTURE_ACTIVE_CATEGORY) == datetime(2026, 12, 11, 15, 0)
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


def test_a_feature_known_for_only_a_few_past_issues_is_left_out_and_inputs_are_held_in_range():
    df = _fixture_frame()
    few = df.index[:3]                                   # only three past issues had their offer document read
    df.loc[few, ["doc_red", "doc_amber", "doc_good"]] = [[0.0, 1.0, 9.0], [1.0, 2.0, 8.0], [0.0, 0.0, 10.0]]
    doc = M.train(df)
    assert "doc_good" in doc["left_out"] and "doc_missing" in doc["left_out"] and "log_qib" in doc["features"]
    middling = {"qib": {"times": 2}, "total": {"times": 1.5}, "retail": {"times": 0.8}, "nii": {"times": 1}}
    with_doc = M.feature_row(categories=middling, open_date=date(2026, 12, 1), size_cr=Decimal("800"), nifty_30d_pct=None,
                             analysis={"flags": [{"level": "good"}] * 10 + [{"level": "red"}] * 5, "facts": {}})
    without = M.feature_row(categories=middling, open_date=date(2026, 12, 1), size_cr=Decimal("800"), nifty_30d_pct=None, analysis=None)
    assert M.score(doc, with_doc) == M.score(doc, without)
    # an older model that still weighs every feature: the far-out document counts are held within 3 standard deviations, so they cannot force 100%
    params = M.fit(df)
    params.pop("features")
    full = M._prepared(df, params["medians"], M.LEGACY_FEATURES)
    from app.research.ml_scanner.logistic import fit_logistic
    m = fit_logistic(full, df["y"].to_numpy(dtype=float), l2=3.0)
    params.update(coef=m.coef.tolist(), mean=m.feature_mean.tolist(), std=m.feature_std.tolist(), gain=M._fit_gain(full, df["gain_pct"].to_numpy(dtype=float), 10.0))
    p, _g = M.predict(params, pd.DataFrame([with_doc]))
    unheld = m.predict_proba(M._prepared(pd.DataFrame([with_doc]), params["medians"], M.LEGACY_FEATURES))
    assert p[0] < unheld[0] - 0.1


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
    now = datetime(2026, 12, 11, 9, 35, tzinfo=timezone.utc)     # 15:05 IST on the fixture's last bidding day (a Friday)
    c = _fake_client(tmp_path, {"ipo-current-issue": [{"symbol": "TESTCO", "companyName": "Testco Fixture Limited", "series": "EQ", "issueStartDate": "09-Dec-2026",
                                                       "issueEndDate": "11-Dec-2026", "issuePrice": "Rs.200 to Rs.210"},
                                                      {"symbol": "SMEFIX", "companyName": "Sme Fixture Ltd", "series": "SM", "issueStartDate": "09-Dec-2026",
                                                       "issueEndDate": "11-Dec-2026", "issuePrice": "Rs.50"}],
                                "all-upcoming-issues": [], "ipo-active-category": FIXTURE_ACTIVE_CATEGORY})
    with Session(test_engine) as db:
        assert SV.refresh_calendar(db, c, now=now) == {"current": 2, "upcoming": 0, "unrecognised": 0}
        got = SV.snapshot_open(db, c, now=now)
        assert got["read"] == 2                                   # the NSE SME issue's bids are read too
        issue = db.query(IpoIssue).filter_by(symbol="TESTCO").one()
        assert issue.status == "open" and issue.price_high == Decimal("210")
        snap = db.query(IpoSubscriptionSnapshot).filter_by(issue_id=issue.id).one()
        assert snap.categories["qib"]["times"] == 45.0 and snap.is_final is False
        assert SV.snapshot_open(db, c, now=now)["read"] == 0      # the same reading is not stored twice
        issue.lot_size = 70
        db.commit()
        v = SV.verdict_for(db, issue, None, now=now)
        assert v["model_state"] == "not_trained" and v["p_higher"] is None and v["rule"]["passes"] is True and v["early"] is False
        late = SV.verdict_for(db, issue, None, now=now + timedelta(minutes=110))  # 16:55 IST, still bidding hours, reading 110 minutes old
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
        db.add(IpoOutcome(issue_id=a.id, listing_date=date(2025, 3, 6), issue_price=Decimal("100"), listing_open=Decimal("120"), listing_close=Decimal("125"), gain_close_pct=25.0, withdrawn=False,
                          source="dhan_nse", recorded_at=now))
        db.add(IpoOutcome(issue_id=b.id, gain_close_pct=-5.0, withdrawn=False, source="dhan_nse", recorded_at=now))     # no closing bids: left out
        c = store.upsert_issue(db, {"symbol": "CFIX", "company_name": "C Fixture Ltd", "status": "listed", "listing_date": date(2025, 5, 6), "issue_price": Decimal("446")},
                               source="t", now=now)
        store.record_snapshot(db, c, {"qib": {"times": 30.0}, "total": {"times": 12.0}}, source="nse_detail", taken_at=datetime(2025, 5, 3, 18, 0, tzinfo=timezone.utc),
                              is_final=True, raw={})
        db.add(IpoOutcome(issue_id=c.id, listing_date=date(2025, 5, 6), issue_price=Decimal("446"), listing_open=Decimal("221.67"), gain_close_pct=-53.8,
                          withdrawn=False, source="dhan", recorded_at=now))    # Dhan's adjusted prices only, not yet checked on NSE's file: left out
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
    assert body["groups"]["upcoming"] == [] and body["totals"]["upcoming_later"] == 1        # opens more than 10 days from now: counted, not listed
    assert body["model"]["state"] in {"not_trained", "learning", "passed"}
    one = client.get(f"/api/v1/ipos/{issue_id}").json()
    assert one["timeline"][0] == {"what": "Bidding opens", "date": "2099-01-05"} and one["analysis"] is None
    assert one["verdict"]["held_reason"].startswith("No category bids yet")
    assert client.get("/api/v1/ipos/00000000-0000-0000-0000-000000000000").status_code == 404


# --- NSE's real answer shapes (TEST FIXTURE copied from NSE on 13 Dec 2026, trimmed) -------------------------------------------------------------------------

def _nse_answers() -> dict[str, Any]:
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / "fixtures" / "ipo" / "nse_ipo_answers_2026_12_13.json").read_text())


def test_nse_share_counts_in_e_notation_and_the_updated_as_on_stamp_are_read():
    nse = _nse_answers()
    assert P.parse_int("5.7736392E7") == 57736392 and P.parse_int("1.535867422E9") == 1535867422 and P.parse_int("7326991.0") == 7326991
    assert P.update_time(nse["active_category_ATOMBERG"]) == datetime(2026, 12, 11, 17, 3)
    row = P.issue_fields(nse["current"][0], "open")
    assert row["shares_offered"] == 57736392 and row["price_high"] == Decimal("127") and row["open_date"] == date(2026, 12, 11)


def test_issue_page_gives_lot_size_offer_and_anchor_and_the_consolidated_bids():
    detail = _nse_answers()["detail_ATOMBERG"]
    f = P.detail_fields(detail)
    assert f["lot_size"] == 118 and f["price_high"] == Decimal("127") and f["fresh_cr"] == Decimal("425.00")
    assert f["ofs_shares"] == 71225656 and f["anchor_shares"] == 46961517
    assert f["documents"] == [("rhp", "https://nsearchives.nseindia.com/content/ipo/RHP_ATOMBERG.zip")]     # forms, bidding centres and ratios are not offer documents
    table, stamp = P.detail_categories(detail)
    cats = P.categories_from_rows(table)
    assert round(cats["total"]["times"], 4) == 1.995 and round(cats["qib"]["times"], 4) == 0.6592     # consolidated, not the NSE-only 1.28
    assert stamp == datetime(2026, 12, 11, 17, 3)
    assert set(cats) == {"qib", "nii", "bnii", "snii", "retail", "employee", "total"}                  # 'Individuals(Other than RIIs)' sub-rows are not retail


def test_refresh_open_details_fills_an_open_issue_on_a_sunday(test_engine, tmp_path):  # noqa: F811
    nse = _nse_answers()
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)                    # Sunday 15:30 IST: no bidding, but Friday's bids are on NSE's page
    c = _fake_client(tmp_path, {"ipo-current-issue": nse["current"], "all-upcoming-issues": [], "ipo-detail": nse["detail_ATOMBERG"]})
    with Session(test_engine) as db:
        SV.refresh_calendar(db, c, now=now)
        db.query(IpoIssue).filter(IpoIssue.symbol != "ATOMBERG").delete()
        db.commit()
        got = SV.refresh_open_details(db, c, now=now)
        assert got["issues"] == 1 and got["bids"] == 1 and got["documents"] == 1
        issue = db.query(IpoIssue).filter_by(symbol="ATOMBERG").one()
        assert issue.lot_size == 118 and issue.fresh_cr == Decimal("425.00")
        assert issue.issue_size_cr == Decimal("1329.66") and issue.anchor_cr == Decimal("596.41") and issue.ofs_cr == Decimal("904.57")
        assert "upper price" in issue.sources["issue_size_cr"]["source"]
        snap = db.query(IpoSubscriptionSnapshot).one()
        assert store.utc(snap.taken_at) == datetime(2026, 12, 11, 11, 33, tzinfo=timezone.utc) and snap.is_final is False     # NSE's 17:03 IST stamp, not Sunday
        assert SV.refresh_open_details(db, c, now=now + timedelta(hours=3))["bids"] == 0                                     # the same reading is not stored twice
        card = SV.page(db, now=now)["groups"]["open"][0]
        assert card["lot_size"] == 118 and card["size_cr"] == "1329.66" and card["subscription"]["categories"]["retail"]["times"] > 4.9
        v = card["verdict"]
        assert v["held_reason"] is None and v["rule"] is not None and v["decision"] is not None     # a weekend never holds the verdict back as stale


def test_offer_document_inside_a_zip_is_unpacked_and_the_largest_pdf_is_used():
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("addendum.pdf", b"%PDF-1.4 small")
        zf.writestr("RHP_TESTCO.pdf", b"%PDF-1.4 " + b"x" * 5000)
        zf.writestr("readme.txt", b"not a pdf")
    assert S.pdf_from_zip(buf.getvalue()).startswith(b"%PDF-1.4 xxx")
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as zf:
        zf.writestr("readme.txt", b"no pdf")
    with pytest.raises(Exception, match="no PDF"):
        S.pdf_from_zip(empty.getvalue())


def test_listing_prices_adjusted_for_a_later_split_are_not_used():
    assert outcomes.plausible(Decimal("130"), Decimal("100")) and outcomes.plausible(Decimal("45"), Decimal("100"))
    assert not outcomes.plausible(Decimal("54.31"), Decimal("1650")) and not outcomes.plausible(Decimal("578.31"), Decimal("1766"))
    assert not outcomes.plausible(None, Decimal("100"))
    got = outcomes.outcome_from_bars([_bar(date(2017, 10, 23), "54.31", "55.10")], date(2017, 10, 23), Decimal("1650"))
    assert got is not None and got["gain_close_pct"] is None and got["gain_open_pct"] is None


def test_page_lists_each_group_on_its_own_in_a_few_queries(test_engine):  # noqa: F811
    from sqlalchemy import event
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        for n in range(450):                                                      # a long draft backlog never crowds out the open and listed issues
            store.upsert_issue(db, {"company_name": f"Draftfix {n} Ltd", "status": "drhp_filed"}, source="t", now=now)
        store.upsert_issue(db, {"symbol": "OPENFIX", "company_name": "Openfix Ltd", "status": "open", "open_date": date(2026, 12, 11), "close_date": date(2026, 12, 15),
                                "price_high": Decimal("127")}, source="t", now=now)
        for n, (open_, issue_price) in enumerate([("120", "100"), ("54.31", "1650")]):
            i = store.upsert_issue(db, {"symbol": f"LISTFIX{n}", "company_name": f"Listfix {n} Ltd", "status": "listed", "listing_date": date(2025, 1, 10 + n),
                                        "issue_price": Decimal(issue_price)}, source="t", now=now)
            store.record_snapshot(db, i, {"qib": {"times": 20.0}, "total": {"times": 9.0}}, source="nse_detail", taken_at=datetime(2025, 1, 8, 18, tzinfo=timezone.utc),
                                  is_final=True, raw={"big": "x" * 1000})
            db.add(IpoOutcome(issue_id=i.id, listing_date=i.listing_date, issue_price=i.issue_price, listing_open=Decimal(open_), listing_close=Decimal(open_),
                              gain_close_pct=round(float((Decimal(open_) - i.issue_price) / i.issue_price * 100), 2), withdrawn=False,
                              source="dhan_nse" if n == 0 else "dhan", recorded_at=now))
        db.commit()
        statements: list[str] = []
        listener = lambda *a: statements.append(a[2])                      # noqa: E731
        event.listen(test_engine, "before_cursor_execute", listener)
        try:
            body = SV.page(db, now=now)
        finally:
            event.remove(test_engine, "before_cursor_execute", listener)
        g = body["groups"]
        assert [c["symbol"] for c in g["open"]] == ["OPENFIX"] and len(g["drhp_filed"]) == SV.DRAFTS_ON_PAGE and body["totals"]["drhp_filed"] == 450
        assert [c["symbol"] for c in g["listed"]] == ["LISTFIX1", "LISTFIX0"]                       # newest listing first
        bad, good = g["listed"]
        assert bad["outcome"]["gain_close_pct"] is None and bad["outcome"]["listing_close"] is None and "Not yet checked against NSE" in bad["outcome"]["note"]
        assert good["outcome"]["gain_close_pct"] == 20.0 and good["subscription"]["categories"]["qib"]["times"] == 20.0
        assert len(statements) < 25, len(statements)


# --- listing prices as traded (NSE's daily file) ------------------------------------------------------------------------

BHAV_LEGACY = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"     # TEST FIXTURE: legacy shape, made-up values
               "LISTFIXA,EQ,665.00,700.00,600.00,618.75,619.00,446.00,1000,618750,09-MAY-2016,10,INE000X01011,\n"
               "LISTFIXA,BE,1.00,1.00,1.00,1.00,1.00,1.00,1,1,09-MAY-2016,1,INE000X01011,\n"
               "LISTFIXB,N1,100.00,100.00,100.00,100.00,100.00,100.00,1,100,09-MAY-2016,1,INE000X01029,\n")
BHAV_UDIFF = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,"
              "ClsPric,LastPric,PrvsClsgPric\n"                                                                   # TEST FIXTURE: UDIFF shape, made-up values
              "2025-01-10,2025-01-10,CM,NSE,STK,1,INE000X01037,LISTFIXC,BE,,,,,Listfix C Ltd,130.00,140.00,120.00,135.50,135.00,100.00\n"
              "2025-01-10,2025-01-10,CM,NSE,IDX,2,,NIFTYFIX,EQ,,,,,Index,1.00,1.00,1.00,1.00,1.00,1.00\n")


def test_bhavcopy_day_reads_both_formats_and_prefers_the_eq_series():
    from app.research.ipo import listing_prices as LP
    legacy = LP.parse_day(BHAV_LEGACY)
    assert legacy == {"LISTFIXA": (Decimal("665.00"), Decimal("618.75"))}          # the BE row and the N1 (debt) series are left out
    assert LP.parse_day(BHAV_UDIFF) == {"LISTFIXC": (Decimal("130.00"), Decimal("135.50"))}


def test_listing_prices_as_traded_replace_dhans_adjusted_ones():
    got = outcomes.outcome_from_bars([_bar(date(2016, 5, 9), "221.67", "206.25")], date(2016, 5, 9), Decimal("446"))     # Dhan: a later 2:1 bonus divides by 3
    assert got["gain_close_pct"] < -50                                             # looks like a crash, though the stock opened 49% above its price
    fixed = outcomes.with_exchange_prices(got, dhan_close=Decimal("206.25"), dhan_close30=Decimal("200"), nse_first=(Decimal("665.00"), Decimal("618.75")),
                                          nse_30=(Decimal("600.30"), Decimal("600.00")), issue_price=Decimal("446"))
    assert fixed["listing_close"] == Decimal("618.75") and fixed["listing_open"] == Decimal("665.00") and fixed["day30_close"] == Decimal("600.00")
    assert fixed["gain_close_pct"] == round(float((Decimal("618.75") - 446) / 446 * 100), 2) and fixed["gain_close_pct"] > 0
    split_between = outcomes.with_exchange_prices(got, dhan_close=Decimal("206.25"), dhan_close30=Decimal("200"), nse_first=(None, Decimal("618.75")),
                                                  nse_30=(Decimal("300"), Decimal("300.00")), issue_price=Decimal("446"))
    assert split_between["day30_close"] is None and split_between["listing_open"] == (Decimal("221.67") * 3).quantize(Decimal("0.01"))
    assert outcomes.with_exchange_prices(got, dhan_close=Decimal("206.25"), dhan_close30=None, nse_first=None, nse_30=None, issue_price=Decimal("446")) is None


def test_daily_file_is_fetched_once_and_a_missing_day_is_remembered(tmp_path):
    from app.research.ipo import listing_prices as LP
    calls: list[date] = []

    class FakeNse:
        def equity_bhavcopy(self, day: date) -> Any:
            calls.append(day)
            if day.weekday() >= 5:
                raise FileNotFoundError("404 no file for a holiday")
            p = tmp_path / f"bhav{day:%Y%m%d}.csv"
            p.write_text(BHAV_LEGACY)
            return p
    c = PoliteNse(tmp_path / "raw", nse=FakeNse(), sleep=lambda s: None, min_interval=0)
    assert LP.price_on(c, "listfixa", date(2016, 5, 9)) == (Decimal("665.00"), Decimal("618.75"))
    assert LP.price_on(c, "LISTFIXA", date(2016, 5, 9)) == (Decimal("665.00"), Decimal("618.75"))
    assert LP.day_prices(c, date(2016, 5, 8)) is None and LP.day_prices(c, date(2016, 5, 8)) is None
    assert calls == [date(2016, 5, 9), date(2016, 5, 8)]


def test_outcomes_on_dhans_prices_are_looked_up_again_in_nses_file(test_engine, monkeypatch):  # noqa: F811
    from app.research.ipo import listing_prices as LP
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    listing = date(2016, 5, 9)
    bars = [_bar(listing + timedelta(days=i), "221.67" if i == 0 else "200", "206.25" if i == 0 else "200") for i in range(25)]
    files = {listing: {"LISTFIXA": (Decimal("665.00"), Decimal("618.75"))}, (listing + timedelta(days=21)): {"LISTFIXA": (None, Decimal("600.00"))}}
    monkeypatch.setattr(outcomes, "instrument_for", lambda db, uid, sym, provider=None: SimpleNamespace(id=None, symbol=sym))
    monkeypatch.setattr(outcomes, "_bars", lambda db, iid, start, limit=40: bars)
    monkeypatch.setattr(LP, "day_prices", lambda c, day: files.get(day, {}))
    with Session(test_engine) as db:
        issue = store.upsert_issue(db, {"symbol": "LISTFIXA", "company_name": "Listfix A Ltd", "status": "listed", "listing_date": listing,
                                        "issue_price": Decimal("446")}, source="t", now=now)
        db.add(IpoOutcome(issue_id=issue.id, listing_date=listing, issue_price=Decimal("446"), listing_open=Decimal("221.67"), listing_close=Decimal("206.25"),
                          day30_close=Decimal("200"), gain_close_pct=-53.76, withdrawn=False, source="dhan", recorded_at=now))
        db.commit()
        assert SV.record_outcomes(db, None, now=now) == 0                          # without NSE, a stored outcome with its day-30 close is left as it is
        assert SV.record_outcomes(db, None, now=now, nse=object()) == 1
        row = db.get(IpoOutcome, issue.id)
        assert row.source == "dhan_nse" and row.listing_close == Decimal("618.75") and row.day30_close == Decimal("600.00") and row.gain_close_pct > 38
        assert SV.outcome_ok(row, issue) and SV._outcome_view(row, issue)["note"] is None
        assert SV.record_outcomes(db, None, now=now, nse=object()) == 0            # checked once, not again
        files.clear()
        row.source = "dhan"
        db.commit()
        assert SV.record_outcomes(db, None, now=now, nse=object()) == 1 and db.get(IpoOutcome, issue.id).source == "dhan_unmatched"
        assert SV.record_outcomes(db, None, now=now, nse=object()) == 0            # a symbol NSE's file does not hold is not looked up every evening


def test_issue_size_text_in_rupees_shares_and_anchor_allocation_wording():
    rupees = {"issueInfo": {"dataList": [{"title": "Issue Size", "value": "Fresh Issue aggregating up to Rs. 6,800 million and Offer for Sale aggregating upto "   # TEST FIXTURE
                                                                             "Rs. 2,870 million. (Including Anchor allocation portion of 68,74,405 Equity Shares)"}]}}
    f = P.detail_fields(rupees)
    assert f["fresh_cr"] == Decimal("680.00") and f["ofs_cr"] == Decimal("287.00") and f["ofs_shares"] is None and f["anchor_shares"] == 6874405
    shares = {"issueInfo": {"dataList": [{"title": "Issue Size", "value": "Fresh Issue aggregating upto Rs. 7,500 million and Offer for Sale up to 3,73,40,400 "    # TEST FIXTURE
                                                                             "Equity Shares (Including Eligible Employee Reservation portion aggregating up to Rs 40.00 million and "
                                                                             "Anchor Allocation portion of 2,37,04,912 Equity Shares)"}]}, "activeCat": FIXTURE_ACTIVE_CATEGORY}
    f = P.detail_fields(shares)
    assert f["ofs_shares"] == 37340400 and f["ofs_cr"] is None and f["anchor_shares"] == 23704912 and f["offered_shares"] == 3510000
    issue = IpoIssue(company_name="Sizefix Ltd", price_high=Decimal("179"), sources={})
    SV.apply_detail(issue, shares, now=datetime(2026, 12, 13, tzinfo=timezone.utc))
    assert issue.shares_offered == 3510000 and issue.anchor_cr == Decimal("424.32") and issue.issue_size_cr == Decimal("487.15")
    issue = IpoIssue(company_name="Sizefix Two Ltd", price_high=Decimal("422"), sources={})
    SV.apply_detail(issue, rupees, now=datetime(2026, 12, 13, tzinfo=timezone.utc))
    assert issue.issue_size_cr == Decimal("967.00") and issue.ofs_cr == Decimal("287.00") and "as stated" in issue.sources["issue_size_cr"]["source"]


def test_similar_past_issues_put_the_same_sector_first_and_say_which_match_on_bids_only(test_engine):  # noqa: F811
    from uuid import uuid4

    from app.models import Instrument, ValuationProviderInput
    from app.research.ipo import sectors as SECT
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    # TEST FIXTURE: made-up companies. The two Capital Goods issues have bids closest to the open issue; three Financial Services issues are further away.
    past = [("CAPFIXA", "Capital Goods", 41.0), ("CAPFIXB", "Capital Goods", 39.0), ("FINFIXA", "Financial Services", 8.0), ("FINFIXB", "Financial Services", 6.0),
            ("FINFIXC", "Financial Services", 5.0)]
    with Session(test_engine) as db:
        def classified(symbol: str, name: str, sector: str) -> None:
            inst = Instrument(id=uuid4(), symbol=symbol, display_name=name, asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                              created_at=now)
            db.add(inst)
            db.flush()
            db.add(ValuationProviderInput(id=uuid4(), instrument_id=inst.id, provider="dhan", metric="sector", value=None, text_value=sector, fetched_at=now))
        for n, (sym, sector, qib) in enumerate(past):
            issue = store.upsert_issue(db, {"symbol": sym, "company_name": f"{sym.title()} Ltd", "status": "listed", "listing_date": date(2024, 1, 10 + n),
                                            "issue_price": Decimal("100"), "issue_size_cr": Decimal("1000")}, source="t", now=now)
            store.record_snapshot(db, issue, {"qib": {"times": qib}, "retail": {"times": 3.0}, "total": {"times": qib / 2}}, source="nse_live", taken_at=now, is_final=True, raw={})
            db.add(IpoOutcome(issue_id=issue.id, listing_date=issue.listing_date, issue_price=Decimal("100"), listing_open=Decimal("110"), listing_close=Decimal("112"),
                              gain_close_pct=12.0, withdrawn=False, source="dhan_nse", recorded_at=now))
            classified(sym, f"{sym.title()} Ltd", sector)
        classified("PEERFIX", "Peerfix Finance Limited", "Financial Services")
        current = store.upsert_issue(db, {"symbol": "NEWFIX", "company_name": "Newfix Ltd", "status": "open", "issue_size_cr": Decimal("1000")}, source="t", now=now)
        db.commit()
        feats = M.feature_row(categories={"qib": {"times": 40.0}, "retail": {"times": 3.0}, "total": {"times": 20.0}}, open_date=None, size_cr=Decimal("1000"),
                              nifty_30d_pct=None, analysis=None)
        unknown = SV.similar(db, current, feats)
        assert [r["symbol"] for r in unknown[:2]] == ["CAPFIXA", "CAPFIXB"] and {r["match"] for r in unknown} == {"demand"}
        assert unknown[0]["sector"] == "Capital Goods"
        answers = {"peer_pe": {"answer": "text", "summary": "Listed peers: Peerfix Finance Limited (P/E 22.4).", "quote": "Peerfix Finance Limited 10 22.4", "page": 120,
                               "verified": True}}
        sector = SECT.issue_sector(db, "NEWFIX", "open", answers)
        assert sector == {"sector": "Financial Services", "industry": None, "basis": "peers", "peers": ["PEERFIX"]}
        known = SV.similar(db, current, feats, sector=sector)
        assert [r["symbol"] for r in known] == ["FINFIXA", "FINFIXB", "FINFIXC"] and {r["match"] for r in known} == {"sector_and_demand"}
        assert SECT.issue_sector(db, "NEWFIX", "open", {"peer_pe": {**answers["peer_pe"], "verified": False}}) is None    # an unchecked answer names no sector
        # the peer-comparison pages kept by code name the peer even when the reader's answer was not checked
        facts = {"peers": {"pages": [120], "text": "Comparison with listed industry peers\nName of the company P/E\nPeerfix Finance Limited 10 22.4"}}
        assert SECT.issue_sector(db, "NEWFIX", "open", {}, facts)["peers"] == ["PEERFIX"]


# --- drafts, the layered verdict and the Upcoming list ------------------------------------------------------------------

FIXTURE_OFFER_DOCS = [   # TEST FIXTURE: shape of NSE's corporates/offerdocs answer (13 Dec 2026), companies, ISINs and links made up
    {"isin": None, "company": "Draftzip Fixture Limited", "drhp": "Draft Prospectus/Draft Red Herring Prospectus", "drhpDate": "02-Dec-2026",
     "drhpAttach": "https://nsearchives.nseindia.com/corporate/AD_IPO_0001_FIXTURE.zip", "rhp": "", "rhpDate": "", "rhpAttach": "", "fp": "", "fpDate": "",
     "fpAttach": "", "adv": "", "advDate": "", "advAttach": ""},
    {"isin": None, "company": "Olddraft Fixture Limited", "drhp": "Draft Prospectus/Draft Red Herring Prospectus", "drhpDate": "10-Mar-2025",
     "drhpAttach": "https://nsearchives.nseindia.com/corporate/Olddraft_DRHP.pdf", "rhp": "", "rhpDate": "", "rhpAttach": "", "fp": "", "fpDate": "", "fpAttach": ""},
    {"isin": "INE000F01011", "company": "Offered Fixture Limited", "drhp": "Draft Prospectus/Draft Red Herring Prospectus", "drhpDate": "30-Mar-2026",
     "drhpAttach": "https://nsearchives.nseindia.com/corporate/Offered_DRHP.zip", "rhp": "", "rhpDate": "", "rhpAttach": "", "fp": "Final Prospectus",
     "fpDate": "10-Dec-2026", "fpAttach": "https://nsearchives.nseindia.com/corporate/FP_INE000F01011_10DEC2026.pdf", "adv": "Advertisement",
     "advDate": "11-Dec-2026", "advAttach": "https://nsearchives.nseindia.com/corporate/ADV_INE000F01011_11DEC2026.pdf"},
    {"isin": "INE000L01019", "company": "Listedfix Renamed Limited", "drhp": "", "drhpDate": "", "drhpAttach": "", "rhp": "", "rhpDate": "", "rhpAttach": "",
     "fp": "Final Prospectus", "fpDate": "09-Dec-2026", "fpAttach": "https://nsearchives.nseindia.com/corporate/FP_INE000L01019_09DEC2026.pdf"},
]


def test_offer_document_list_records_zipped_drafts_and_never_calls_a_final_prospectus_a_draft(test_engine, tmp_path):  # noqa: F811
    from app.models.ipo import IpoDocument
    from app.research.ipo import history
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    c = _fake_client(tmp_path, {"offerdocs": FIXTURE_OFFER_DOCS})
    with Session(test_engine) as db:
        listed = store.upsert_issue(db, {"symbol": "LSTFIX", "company_name": "Listedfix Ltd", "status": "listed", "isin": "INE000L01019"}, source="t", now=now)
        stale = store.upsert_issue(db, {"company_name": "Offered Fixture Limited", "issue_key": P.slug("Offered Fixture Limited"), "status": "drhp_filed"}, source="t", now=now)
        db.add(IpoDocument(issue_id=stale.id, kind="drhp", url="https://nsearchives.nseindia.com/corporate/FP_INE000F01011_10DEC2026.pdf", status="pending"))
        db.commit()
        got = history.refresh_drafts(db, c, now=now)
        assert got["new"] == 2 and got["relabelled"] == 1 and got["offered_already"] == 2
        zipped = db.query(IpoIssue).filter_by(company_name="Draftzip Fixture Limited").one()
        doc = db.query(IpoDocument).filter_by(issue_id=zipped.id).one()
        assert doc.kind == "drhp" and doc.url.endswith(".zip") and doc.filed_on == date(2026, 12, 2)
        kinds = sorted((d.kind, d.url.rsplit("/", 1)[-1]) for d in db.query(IpoDocument).filter_by(issue_id=stale.id))
        assert kinds == [("drhp", "Offered_DRHP.zip"), ("prospectus", "FP_INE000F01011_10DEC2026.pdf")]       # the advertisement is not an offer document
        assert db.query(IpoDocument).filter_by(issue_id=listed.id).one().kind == "prospectus"                  # matched by ISIN, not by its new name
        assert db.query(IpoIssue).filter_by(company_name="Listedfix Renamed Limited").count() == 0
        q = history.pending_drafts_query()
        assert [db.get(IpoIssue, d.issue_id).company_name for d in db.scalars(q)] == ["Draftzip Fixture Limited", "Olddraft Fixture Limited"]  # newest filing first; offered left out
        page = SV.page(db, now=now)
        assert [i["company_name"] for i in page["groups"]["drhp_filed"]] == ["Draftzip Fixture Limited", "Olddraft Fixture Limited"]
        assert page["totals"]["drhp_filed"] == 2 and page["totals"]["drafts_unread"] == 2


def test_verdict_layers_ml_is_one_layer_and_counts_only_once_it_has_passed():
    from app.research.ipo import verdict as V
    strong = {"qib": {"times": 40.0}, "nii": {"times": 20.0}, "retail": {"times": 8.0}, "total": {"times": 21.0}}
    dem, hard = V.demand(strong, final=True)
    assert dem["points"] == 2 and not hard and "QIB 40.00x" in dem["text"]
    weak, hard = V.demand({"qib": {"times": 0.6}, "total": {"times": 0.9}}, final=True)
    assert weak["points"] == -2 and hard
    early, hard = V.demand({"qib": {"times": 0.2}, "total": {"times": 1.4}}, final=False)
    assert early["points"] == 0 and not hard and "Early reading" in early["text"] and "does not count for or against" in early["text"]
    doc, reds = V.document([{"level": "good", "text": "Low debt."}, {"level": "good", "text": "High return."}], "rhp")
    assert doc["points"] == 1 and reds == 0
    red_doc, reds = V.document([{"level": "red", "text": "Loss in the latest full year."}], "rhp")
    assert red_doc["points"] == -1 and reds == 1 and "Loss in the latest full year" in red_doc["text"]
    assert V.document(None, None)[0]["points"] is None
    mood = V.market(18.0, 10, 2.0)
    assert mood["points"] == 1 and "last 10 listings" in mood["text"]
    assert V.market(None, 2, None)["points"] is None
    learning = V.model_layer("learning", 0.9)
    assert learning["counted"] is False and learning["points"] == 0 and "not counted" in learning["text"]
    passed = V.model_layer("passed", 0.9)
    assert passed["counted"] and passed["points"] == 1
    layers = [dem, doc, V.issue_layer(20.0), mood, learning]
    out = V.combine(layers, hard_skip=False, red_flags=0)
    assert out["verdict"] == "apply" and out["score"] == 4                       # demand +2, document +1, market +1; the learning model adds nothing
    assert V.combine([dem, red_doc, V.issue_layer(80.0), V.market(-4.0, 10, None), learning], hard_skip=False, red_flags=1)["verdict"] == "skip"  # 2-1-1-1
    assert V.combine([weak, doc, mood, passed], hard_skip=True, red_flags=0)["verdict"] == "skip"
    assert V.combine([V.demand(None, final=False)[0], doc], hard_skip=False, red_flags=0)["verdict"] is None


def test_each_layer_carries_the_points_it_can_give_so_the_page_can_draw_the_weighting():
    from app.research.ipo import verdict as V
    strong = {"qib": {"times": 40.0}, "nii": {"times": 20.0}, "retail": {"times": 8.0}, "total": {"times": 21.0}}   # TEST FIXTURE
    dem, _ = V.demand(strong, final=True)
    assert (dem["min"], dem["max"], dem["full_min"], dem["full_max"]) == (-2, 2, -2, 2)
    early, _ = V.demand(strong, final=False)
    assert (early["min"], early["max"]) == (0, 0) and early["full_min"] == -2          # no projection: an early reading can give nothing yet
    proj = {"available": True, "neighbours": 10, "final": {"qib": {"median": 40.0, "low": 20.0, "high": 80.0}, "total": {"median": 25.0, "low": 12.0, "high": 50.0}}}
    early_p, _ = V.demand(strong, final=False, phase={"label": "Day 2 of 3", "days_left": 1}, projection=proj)
    assert (early_p["min"], early_p["max"]) == (0, 1) and early_p["points"] == 1
    doc, _ = V.document([{"level": "good", "text": "Low debt."}], "rhp")
    assert (doc["min"], doc["max"]) == (-2, 1)
    assert (V.issue_layer(20.0)["min"], V.issue_layer(20.0)["max"]) == (-1, 0)
    learning = V.model_layer("learning", 0.9)
    assert learning["reading"] == 1 and learning["points"] == 0 and not learning["counted"]   # what it would give, shown but not counted
    lo, hi = V.score_range()
    assert lo == sum(r[0] for r in V.RANGES.values()) and hi == sum(r[1] for r in V.RANGES.values())
    out = V.combine([dem, doc], hard_skip=False, red_flags=0)
    assert out["thresholds"] == {"apply_small": 1, "apply": 3}


def test_upcoming_lists_the_next_ten_days_sme_has_its_own_list_and_layers_show_before_bids(test_engine):  # noqa: F811
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        store.upsert_issue(db, {"symbol": "SOONFIX", "company_name": "Soonfix Ltd", "status": "upcoming", "open_date": date(2026, 12, 17),
                                "fresh_cr": Decimal("100"), "ofs_cr": Decimal("400")}, source="t", now=now)
        store.upsert_issue(db, {"symbol": "SMEUP", "company_name": "Smeup Fixture Ltd", "status": "upcoming", "series": "SME", "board": "sme",
                                "open_date": date(2026, 12, 15)}, source="t", now=now)
        store.upsert_issue(db, {"symbol": "LATEFIX", "company_name": "Latefix Ltd", "status": "upcoming", "open_date": date(2027, 1, 20)}, source="t", now=now)
        db.commit()
        body = SV.page(db, now=now)
        up = {c["symbol"]: c for c in body["groups"]["upcoming"]}
        assert set(up) == {"SOONFIX"} and body["totals"]["upcoming_later"] == 1 and body["totals"]["upcoming_days"] == 10
        sme = {c["symbol"]: c for c in body["groups"]["sme"]}
        assert set(sme) == {"SMEUP"} and body["totals"]["sme"] == 1
        assert sme["SMEUP"]["board"] == "sme" and sme["SMEUP"]["verdict"]["held_reason"].startswith("SME issue:") and sme["SMEUP"]["verdict"]["decision"] is None
        v = up["SOONFIX"]["verdict"]
        assert v["held_reason"].startswith("No category bids yet") and v["decision"] is None
        layers = {x["key"]: x for x in v["layers"]}
        assert layers["demand"]["points"] is None and layers["issue"]["points"] == -1 and "80%" in layers["issue"]["text"]


def test_market_mood_uses_only_listings_checked_on_nses_prices(test_engine):  # noqa: F811
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        for n, (gain, source) in enumerate([(30.0, "dhan_nse"), (10.0, "dhan_nse"), (-53.8, "dhan")]):
            i = store.upsert_issue(db, {"symbol": f"MOODFIX{n}", "company_name": f"Moodfix {n} Ltd", "status": "listed", "listing_date": date(2026, 11, 1 + n)},
                                   source="t", now=now)
            db.add(IpoOutcome(issue_id=i.id, listing_date=i.listing_date, gain_close_pct=gain, withdrawn=False, source=source, recorded_at=now))
        db.commit()
        assert SV.market_mood(db, today=now.date()) == {"listings": 2, "avg_gain_pct": 20.0}


def test_market_mood_leaves_out_listings_older_than_a_year(test_engine):  # noqa: F811
    """TEST FIXTURE: made-up listings. A listing from 2022 says nothing about today's market, so the mood counts only the past year."""
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        for n, (gain, listed) in enumerate([(12.0, date(2026, 6, 1)), (-40.0, date(2022, 12, 30)), (-30.0, date(2023, 1, 4))]):
            i = store.upsert_issue(db, {"symbol": f"OLDMOOD{n}", "company_name": f"Oldmood {n} Ltd", "status": "listed", "listing_date": listed}, source="t", now=now)
            db.add(IpoOutcome(issue_id=i.id, listing_date=listed, gain_close_pct=gain, withdrawn=False, source="dhan_nse", recorded_at=now))
        db.commit()
        assert SV.market_mood(db, today=now.date()) == {"listings": 1, "avg_gain_pct": 12.0}


class _ZipTransport:
    """TEST FIXTURE: serves one made-up zip whose FIRST file is not the offer document."""
    def __init__(self, data: bytes) -> None:
        self.data, self.downloads = data, 0

    def download(self, url: str, folder: Any) -> Any:
        from pathlib import Path
        self.downloads += 1
        p = Path(folder) / url.rsplit("/", 1)[-1]
        p.write_bytes(self.data)
        return p


def test_a_zipped_offer_document_is_kept_whole_so_the_pdf_inside_is_found_not_its_first_file(tmp_path):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Cover_letter.txt", b"not the document")
        zf.writestr("RHP_TESTCO.pdf", b"%PDF-1.4 " + b"x" * 5000)
    t = _ZipTransport(buf.getvalue())
    c = PoliteNse(tmp_path, sleep=lambda _s: None, nse=SimpleNamespace(_transport=t))
    url = "https://nsearchives.nseindia.com/content/ipo/RHP_TESTCO.zip"
    assert S.pdf(c, url).startswith(b"%PDF-1.4 xxx")
    (tmp_path / "docs" / "RHP_TESTCO.zip").write_bytes(b"not the document")     # an older cached copy that held only the zip's first file
    assert S.pdf(c, url).startswith(b"%PDF-1.4 xxx") and t.downloads == 2


def test_offer_documents_are_read_open_first_then_closed_then_upcoming_and_a_failure_is_recorded_and_tried_again(test_engine, tmp_path, monkeypatch):  # noqa: F811
    from app.models.ipo import IpoDocument
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    nse = "https://nsearchives.nseindia.com/content/ipo/"
    with Session(test_engine) as db:
        def issue(sym: str, status: str, opens: date, closes: date) -> IpoIssue:
            return store.upsert_issue(db, {"symbol": sym, "company_name": f"{sym} Fixture Limited", "status": status, "open_date": opens, "close_date": closes},
                                      source="t", now=now)
        up = issue("UPFIX", "upcoming", date(2026, 12, 16), date(2026, 12, 18))
        far = issue("FARFIX", "upcoming", date(2027, 1, 20), date(2027, 1, 22))
        shut = issue("SHUTFIX", "closed", date(2026, 12, 8), date(2026, 12, 10))
        live = issue("OPENFIX", "open", date(2026, 12, 11), date(2026, 12, 15))
        draft = store.upsert_issue(db, {"company_name": "Draftonly Fixture Limited", "issue_key": "draftonly-fixture", "status": "drhp_filed"}, source="t", now=now)
        for i, kind in ((up, "rhp"), (far, "rhp"), (shut, "rhp"), (live, "drhp"), (live, "rhp"), (draft, "drhp")):
            db.add(IpoDocument(issue_id=i.id, kind=kind, url=f"{nse}{i.symbol or 'DRAFT'}_{kind}.zip", status="pending"))
        db.commit()
        order = [(db.get(IpoIssue, d.issue_id).symbol, d.kind) for d in SV.live_document_queue(db, now=now)]
        assert order == [("OPENFIX", "rhp"), ("SHUTFIX", "rhp"), ("UPFIX", "rhp")]   # the open issue's draft is skipped (it has its RHP); far-off and drafts wait

        page = SV.page(db, now=now)
        card = next(c for c in page["groups"]["open"] if c["symbol"] == "OPENFIX")
        assert card["document"] == {"state": "queued", "kind": "rhp", "place": 1}

        def boom(*_a: Any, **_k: Any) -> Any:
            raise TimeoutError("read timed out")
        monkeypatch.setattr(S, "pdf", boom)
        got = SV.read_pending_documents(db, None, limit=2, now=now, open_only=True)  # type: ignore[arg-type]
        assert got["failed"] == 2
        failed = db.query(IpoDocument).filter_by(issue_id=live.id, kind="rhp").one()
        assert failed.status == "failed" and failed.error == "TimeoutError: read timed out"
        assert [db.get(IpoIssue, d.issue_id).symbol for d in SV.live_document_queue(db, now=now)] == ["UPFIX"]           # failed ones wait 12 hours
        later = now + timedelta(hours=13)
        assert [db.get(IpoIssue, d.issue_id).symbol for d in SV.live_document_queue(db, now=later)][:2] == ["OPENFIX", "SHUTFIX"]
        state = SV.document_states(db, [live.id], now=now)[live.id]
        assert state["state"] == "failed" and state["reason"] == "TimeoutError: read timed out" and state["retry_after"].startswith("2026-12-14T00:00")

        stuck = db.query(IpoDocument).filter_by(issue_id=up.id).one()
        stuck.status, stuck.fetched_at = "reading", now - timedelta(hours=3)
        db.commit()
        assert SV.release_stuck_reads(db, now=now) == 1
        assert db.get(IpoDocument, stuck.id).status == "failed" and "did not finish" in db.get(IpoDocument, stuck.id).error


# --- bids by bidding day, business quality, Chittorgarh articles (TEST FIXTURES: every name and number below is made up) -----------------------------------

def test_bidding_day_phase_and_the_closing_window():
    from app.research.ipo import bidphase as BP
    o, c = date(2026, 12, 9), date(2026, 12, 11)          # Wed to Fri: three bidding days
    ist = BP.IST
    p1 = BP.phase(o, c, datetime(2026, 12, 9, 17, 0, tzinfo=ist), is_final=False)
    assert p1 == {"day": 1, "days": 3, "days_left": 2, "closing": False, "label": "Day 1 of 3"}
    assert BP.phase(o, c, datetime(2026, 12, 11, 14, 0, tzinfo=ist), is_final=False)["closing"] is False
    assert BP.phase(o, c, datetime(2026, 12, 11, 15, 30, tzinfo=ist), is_final=False)["closing"] is True
    assert BP.phase(o, c, datetime(2026, 12, 11, 18, 0, tzinfo=ist), is_final=True)["label"] == "Closing numbers"
    assert BP.bidding_days(date(2026, 12, 11), date(2026, 12, 15)) == [date(2026, 12, 11), date(2026, 12, 14), date(2026, 12, 15)]   # the weekend is skipped
    assert BP.phase(None, c, datetime(2026, 12, 9, tzinfo=ist), is_final=False) is None


def test_an_early_reading_is_projected_from_past_issues_at_the_same_point_and_never_counts_against(test_engine):  # noqa: F811
    from app.research.ipo import bidphase as BP, verdict as V
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    ids = set()
    with Session(test_engine) as db:
        for n in range(16):
            o = date(2025, 1, 6) + timedelta(days=7 * n)          # Mondays; bidding Mon to Wed
            i = store.upsert_issue(db, {"symbol": f"DAYFIX{n}", "company_name": f"Dayfix {n} Ltd", "status": "listed", "open_date": o,
                                        "close_date": o + timedelta(days=2)}, source="t", now=now)
            ids.add(i.id)
            day1 = {"qib": {"times": 0.1 + n * 0.01}, "nii": {"times": 0.5}, "retail": {"times": 1.0}, "total": {"times": 0.6}}
            final = {"qib": {"times": 40.0 + n}, "nii": {"times": 20.0}, "retail": {"times": 6.0}, "total": {"times": 22.0 + n}}
            store.record_snapshot(db, i, day1, source="nse_live" if n % 2 else "chittorgarh_news", taken_at=datetime.combine(o, datetime.min.time()).replace(hour=16, tzinfo=BP.IST),
                                  is_final=False, raw={}, now=now)
            store.record_snapshot(db, i, final, source="nse_detail", taken_at=datetime.combine(o + timedelta(days=2), datetime.min.time()).replace(hour=19, tzinfo=BP.IST),
                                  is_final=True, raw={}, now=now)
        db.commit()
        pool = [p for p in BP.history(db) if p.issue_id in ids]
        assert len(pool) == 16 and all(p.days_left == 2 for p in pool)
        now_cats = {"qib": {"times": 0.12}, "nii": {"times": 0.5}, "retail": {"times": 1.0}, "total": {"times": 0.6}}
        proj = BP.project(now_cats, 2, pool)
        assert proj["available"] and proj["neighbours"] == 10 and proj["final"]["qib"]["low"] <= proj["final"]["qib"]["median"] <= proj["final"]["qib"]["high"]
        assert BP.project(now_cats, 1, pool) == {"available": False, "days_left": 1, "pool": 0,
                                                 "reason": "0 past issues have a stored reading with 1 bidding day left; the projection needs 15."}
        ph = {"day": 1, "days": 3, "days_left": 2, "closing": False, "label": "Day 1 of 3"}
        dem, hard = V.demand(now_cats, final=False, phase=ph, projection=proj)
        assert dem["points"] == 1 and not hard and "Day 1 of 3" in dem["text"] and "closed at QIB near" in dem["text"]   # strong projection, capped at +1
        weak_proj = {"available": True, "neighbours": 10, "final": {"qib": {"median": 0.4, "low": 0.2, "high": 0.9}, "total": {"median": 0.7, "low": 0.5, "high": 1.1}}}
        dem, hard = V.demand(now_cats, final=False, phase=ph, projection=weak_proj)
        assert dem["points"] == 0 and not hard                 # a weak projection never counts against an early reading


def test_business_quality_score_from_the_document_with_parts_left_out_when_unread():
    from app.research.ipo import quality as Q, verdict as V
    facts = {"derived": {"revenue_cagr_pct": 28.0, "revenue_cagr_years": "FY2023-FY2025", "revenue_fell_last_year": False, "loss_in_any_year": False,
                         "loss_latest_year": False, "pat_margin_pct": 12.0, "debt_to_net_worth": 0.3, "roe_pct": 22.0, "issue_pe": 30.0},
             "financials": {"revenue": {"page": 41}, "pat": {"page": 41}, "borrowings": {"page": 42}}, "offer": {}}
    answers = {k: {"answer": "no", "verified": True} for k in Q.GOVERNANCE}
    answers["promoter_pledge"] = {"answer": "yes", "verified": True, "page": 77}
    q = Q.score(facts, answers, ofs_share_pct=30.0, peer_pe_median=40.0, peers_with_pe=3, kind="rhp")
    parts = {p["key"]: p for p in q["parts"]}
    assert parts["growth"]["points"] == 20 and parts["growth"]["page"] == 41
    assert parts["profit"]["points"] == 16 and parts["debt"]["points"] == 11 and parts["returns"]["points"] == 11
    assert parts["price"]["points"] == 15 and "3 listed peers" in parts["price"]["text"]
    assert parts["money_use"]["points"] == 5 and parts["governance"]["points"] == 7 and "pledged promoter shares" in parts["governance"]["text"]
    assert q["known_points"] == 100 and q["score"] == 85 and q["band"] == "strong"
    assert Q.doc_points(q) == 1
    assert V.aim("apply", q)["key"] == "hold" and V.aim("skip", q) is None
    thin = Q.score({"derived": {"debt_to_net_worth": 0.1}, "financials": {}, "offer": {}}, {}, kind="drhp")
    assert thin["score"] is None and "growth and profit are both needed" in thin["reason"]
    assert all(p["points"] is None for p in thin["parts"] if p["key"] in {"growth", "profit", "price", "governance"})
    assert V.aim("apply", thin)["key"] == "listing_gain"
    lossy = Q.score({"derived": {"revenue_cagr_pct": 5.0, "loss_in_any_year": True, "loss_latest_year": True, "debt_to_net_worth": 2.5, "roe_pct": -4.0},
                     "financials": {}, "offer": {"ofs_only": {"value": True}}}, {})
    assert lossy["score"] is not None and lossy["score"] < 30 and Q.doc_points(lossy) == -2
    doc, _reds = V.document([], "rhp", quality=q)
    assert doc["points"] == 1 and "85/100" in doc["text"]


def test_litigation_amount_is_flagged_against_net_worth_only_with_a_stated_unit():
    assert D.amount_cr_from_quote("the aggregate amount involved is ₹ 78.74 million") == Decimal("7.874")
    assert D.amount_cr_from_quote("the aggregate amount involved is 78.74") is None        # no unit next to the figure: not guessed at

    facts = {"derived": {}, "financials": {"net_worth": {"values": {"FY2026": "40"}}}, "offer": {}}
    answers = {"litigation_amount_vs_networth": {"verified": True, "quote": "aggregate claims of ₹ 12 crore are outstanding", "page": 51}}
    flags = D.flags(facts, answers)
    red = next(f for f in flags if f["code"] == "litigation_vs_networth")
    assert red["level"] == "red" and red["page"] == 51 and "30%" in red["text"]            # 12 / 40 = 30% of net worth

    answers["litigation_amount_vs_networth"] = {"verified": True, "quote": "aggregate claims of ₹ 5 crore are outstanding", "page": 51}
    amber = next(f for f in D.flags(facts, answers) if f["code"] == "litigation_vs_networth")
    assert amber["level"] == "amber"                                                       # 5 / 40 = 12.5%: amber, not red

    answers["litigation_amount_vs_networth"] = {"verified": False, "quote": "aggregate claims of ₹ 50 crore are outstanding"}
    assert not [f for f in D.flags(facts, answers) if f["code"] == "litigation_vs_networth"]  # an unverified quote is never used


def test_concentration_governance_loss_is_graded_by_the_quoted_percentage():
    from app.research.ipo import quality as Q
    cfg = Q.DEFAULT
    none_quoted = {"customer_concentration_pct": {"verified": False}}
    assert Q._governance_loss("customer_concentration", none_quoted, 2, cfg) == 2          # no percentage quoted: the flat rate
    light = {"customer_concentration_pct": {"verified": True, "quote": "top ten customers contributed 55% of revenue"}}
    assert Q._governance_loss("customer_concentration", light, 2, cfg) == 1                # just over half: lighter than the flat rate
    full = {"customer_concentration_pct": {"verified": True, "quote": "top ten customers contributed 78% of revenue"}}
    assert Q._governance_loss("customer_concentration", full, 2, cfg) == 3                 # 1.5x+ the 50% threshold: one point more than the flat rate
    severe = {"customer_concentration_pct": {"verified": True, "quote": "top ten customers contributed 92% of revenue"}}
    assert Q._governance_loss("customer_concentration", severe, 2, cfg) == 4               # 1.8x+ the threshold: two points more
    rp_severe = {"related_party_pct": {"verified": True, "quote": "related party transactions were 18% of revenue"}}
    assert Q._governance_loss("related_party_large", rp_severe, 2, cfg) == 4               # 1.8x+ the 10% threshold
    assert "55%" in Q._gov_text("customer_concentration", light)
    assert Q._gov_text("pending_approvals", {}) == Q.GOV_TEXT["pending_approvals"]          # no percentage question for this one


def test_profit_not_backed_by_cash_lowers_the_profit_part_and_flags_red():
    from app.research.ipo import quality as Q
    facts = {"derived": {"loss_in_any_year": False, "loss_latest_year": False, "pat_margin_pct": 12.0, "latest_pat_cr": "50", "latest_ocf_cr": "-5",
                         "pat_not_cash_backed": True},
             "financials": {"pat": {"page": 41}, "cfo": {"page": 43}}, "offer": {}}
    q = Q.score(facts, {})
    parts = {p["key"]: p for p in q["parts"]}
    assert parts["profit"]["points"] == 10 and "does not back the profit" in parts["profit"]["text"]     # 16 (12% margin band) - 6
    red = next(f for f in D.flags(facts, {}) if f["code"] == "profit_not_cash_backed")
    assert red["level"] == "red" and red["page"] == 43 and "50" in red["text"] and "-5" in red["text"]

    backed = {**facts, "derived": {**facts["derived"], "pat_not_cash_backed": False}}
    q2 = Q.score(backed, {})
    assert {p["key"]: p for p in q2["parts"]}["profit"]["points"] == 16                                  # no deduction when cash backs the profit
    assert not [f for f in D.flags(backed, {}) if f["code"] == "profit_not_cash_backed"]


_ARTICLE = """<html><nav>QIB 99 times, retail 50x</nav><h1>Fixtech Labs IPO Subscribed 0.20x on Day 1</h1>
<div>Published: Mar 9, 2026, 12:00 PM IST</div><div>Updated: Mar 9, 2026, 5:10 PM IST</div>
<p>As of 5 PM on Day 1, the IPO has been subscribed 0.83 times. The Qualified Institutional Buyers (QIBs) segment subscribed 1.00 times, Non-Institutional
Investors (NIIs) at 0.73 times, with big NIIs applying above Rs 10 Lakhs subscribed 0.70 times and small NIIs bidding up to Rs 10 Lakhs subscribed 0.80 times.
Retail Investors at 0.77 times and the Employee category at 2.12 times.</p><h3>Related News</h3><p>Other IPO subscribed 70 times; QIB 186 times</p></html>"""
_FINAL = """<html><h1>Fixtech Labs IPO Subscribed 30.10 times on Final Day</h1><div>Updated: Mar 11, 2026, 6:05 PM IST</div>
<p>On the final day the issue was subscribed 30.10 times. QIBs at 61.00 times, NIIs at 25.00 times and retail investors at 9.00 times.</p></html>"""
_IPO_PAGE = """<html><h1>Fixtech Labs IPO</h1><table><tr><td>NSE Symbol</td><td>FIXTECH</td></tr></table>
<a href="https://www.chittorgarh.com/news-detail/ipo/ipo-subscription/fixtech-labs-ipo/101/">Day 1</a>
<a href="https://www.chittorgarh.com/news-detail/ipo/closed-ipo/fixtech-labs-ipo/102/">Final Day</a></html>"""


def test_chittorgarh_articles_are_read_from_the_article_body_only():
    from app.research.ipo import chittorgarh as CH
    body = CH.article_body(_ARTICLE)
    fig = CH.article_figures(body)
    assert fig == {"total": 0.83, "qib": 1.0, "nii": 0.73, "bnii": 0.7, "snii": 0.8, "retail": 0.77, "employee": 2.12}   # the headline's 0.20x and the side lists are not read
    assert CH.consistent(fig) and not CH.consistent({"total": 5.0, "qib": 1.0, "nii": 0.7, "retail": 0.8})
    assert CH.article_time(body) == datetime(2026, 3, 9, 17, 10, tzinfo=CH.IST)
    assert CH.agrees(61.2, 61.0) and not CH.agrees(70.27, 49.35) and CH.agrees(0.04, 0.0)


def test_chittorgarh_day_wise_readings_are_kept_only_when_the_final_day_matches_nse(test_engine, tmp_path):  # noqa: F811
    from app.research.ipo import chittorgarh as CH
    now = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
    pages = {"https://www.chittorgarh.com/news-detail/ipo/ipo-subscription/fixtech-labs-ipo/101/": _ARTICLE,
             "https://www.chittorgarh.com/news-detail/ipo/closed-ipo/fixtech-labs-ipo/102/": _FINAL}
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "FIXTECH", "company_name": "Fixtech Labs Ltd", "status": "listed", "open_date": date(2026, 3, 9),
                                    "close_date": date(2026, 3, 11)}, source="t", now=now)
        c = CH.Polite(tmp_path, get=lambda u: pages[u])
        res = CH.import_issue(db, c, i, "p", _IPO_PAGE)
        assert res.kept == 0 and res.reason == "NSE's closing numbers are not stored for this issue"
        store.record_snapshot(db, i, {"qib": {"times": 40.0}, "total": {"times": 20.0}}, source="nse_detail", taken_at=datetime(2026, 3, 11, 19, 0, tzinfo=CH.IST),
                              is_final=True, raw={}, now=now)
        res = CH.import_issue(db, c, i, "p", _IPO_PAGE)
        assert res.kept == 0 and "does not match NSE" in res.reason
        snap = store.latest_snapshot(db, i.id, final_only=True)
        snap.categories = {"qib": {"times": 61.0}, "total": {"times": 30.1}}
        db.flush()
        res = CH.import_issue(db, c, i, "p", _IPO_PAGE)
        assert res.kept == 1
        kept = db.query(IpoSubscriptionSnapshot).filter_by(issue_id=i.id, source="chittorgarh_news").one()
        assert kept.is_final is False and kept.categories["qib"]["times"] == 1.0
        assert CH.match_issue(db, CH.text_of(_IPO_PAGE), "fixtech-labs-ipo").id == i.id


# --- reader 0.2: headings as real offer documents print them, rows with footnotes and split headers, keyword pages, quoted rows (TEST FIXTURES) -------------

def _fixture_doc_v2() -> list[str]:
    """TEST FIXTURE: a made-up offer document laid out the ways real ones are: 'SECTION II:' before a title, small capitals, letters doubled for bold,
    footnote marks after a row label, a header split over two lines, and a stub period ending in September."""
    toc = ("TABLE OF CONTENTS\nSECTION I: GENERAL 1\nSECTION II: RISK FACTORS 30\nSECTION III: INTRODUCTION\nTHE OFFER 70\nCAPITAL STRUCTURE 90\n"
           "OBJECTS OF THE OFFER 120\nOUR BUSINESS 200\nOUR MANAGEMENT 260")
    risk = "SECTION II: RISK FACTORS\nAn investment involves risk. See Our Business, Objects of the Offer, Capital Structure and Our Management on later pages."
    capital = "C APITAL S TRUCTURE\nNone of the equity shares held by our promoters are pledged."
    objects = "OOBBJJEECCTTSS  OOFF  TTHHEE  OOFFFFEERR\nNet proceeds will fund lending. General corporate purposes as stated."
    summary = ("OFFER DOCUMENT SUMMARY\n(₹ in million, except per share data)\nParticulars As at and for the six months ended As at and for the year ended March 31,\n"
               "September 30, 2025 2025 2024 2023\nRevenue from operations(1) 1,000.00 2,000.00 1,500.00 1,000.00\n"
               "Restated profit/(loss) for the year/period 50.00 120.00 (30.00) 10.00\nNet Worth(2) 900.00 850.00 700.00 650.00\n"
               "Total borrowings (as per balance sheet) 3,000.00 2,500.00 2,000.00 1,000.00\nDiluted EPS (in ₹) 1.20 2.90 (0.80) 0.30")
    peers = "Comparison with listed industry peers\nBasis for offer price workings. Peer Alpha Fixture Finance P/E 22.4. Peer Beta Fixture Capital P/E 30.1."
    return [toc, risk, capital, objects, summary, peers]


def test_headings_with_section_numbers_small_capitals_and_doubled_letters_are_found():
    s = D.split_sections(_fixture_doc_v2())
    assert s["risk_factors"]["from_page"] == 2 and s["capital_structure"]["from_page"] == 3 and s["objects"]["from_page"] == 4
    assert s["offer_summary"]["from_page"] == 5 and "basis_price" not in s
    assert D._toc_like(_fixture_doc_v2()[0]) and not D._toc_like(_fixture_doc_v2()[1])     # body text naming chapters is not a contents page


def test_restated_rows_with_footnotes_and_a_split_header_are_read():
    fin = D.read(_fixture_doc_v2(), price_high=Decimal("58"))["facts"]["financials"]
    assert fin["revenue"]["values"] == {"stub": "100", "FY2025": "200", "FY2024": "150", "FY2023": "100"}
    assert fin["pat"]["values"]["FY2024"] == "-3" and fin["net_worth"]["values"]["FY2025"] == "85" and fin["borrowings"]["values"]["FY2025"] == "250"
    assert fin["eps_diluted"]["values"]["FY2025"] == "2.9"
    assert D._periods("As at March 31,\n2025 2024 2023") == ["FY2025", "FY2024", "FY2023"]
    assert D._periods("Six months ended September 30, 2025 Fiscal 2025 Fiscal 2024") == ["stub", "FY2025", "FY2024"]


def test_a_chapter_without_its_heading_is_read_from_the_pages_that_mention_it_most():
    pages = _fixture_doc_v2()
    seen = {}

    def fake_call(payload: dict[str, Any]) -> dict[str, Any]:
        import json
        text = payload["contents"][0]["parts"][0]["text"]
        if "Section: basis_price" in text:
            seen["basis_price"] = text
            body = {"answers": [{"id": "peer_pe", "answer": "text", "summary": "Two peers.", "quote": "Peer Alpha Fixture Finance P/E 22.4", "page": 6}]}
        else:
            body = {"answers": []}
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(body)}]}}]}
    answers, _ = reader.ask(pages, D.split_sections(pages), call=fake_call)
    assert "[page 6]" in seen["basis_price"]
    assert answers["peer_pe"]["verified"] is True and answers["peer_pe"]["found_by"] == "keywords"


def test_rows_the_code_missed_are_read_from_two_quotes_checked_on_their_page():
    pages = ["SUMMARY OF FINANCIAL INFORMATION\n(₹ in million)\nParticulars As at March 31,\n2025 2024 2023\n"
             "Revenue from operations\n(see note 4) 2,000.00 1,500.00 1,000.00\nNet worth 850.00 700.00 650.00\nTotal borrowings 2,500.00 2,000.00 1,000.00"]
    # TEST FIXTURE: the revenue row wraps, so the code cannot read it; the reader quotes it from the page as it would appear on one line
    pages[0] += "\nRevenue from operations 2,000.00 1,500.00 1,000.00 (as restated)"
    got = D.read(pages)
    assert "revenue" in got["facts"]["financials"]          # found by code on the later line

    pages2 = ["SUMMARY OF FINANCIAL INFORMATION\n(₹ in million)\nAs at March 31, 2025 2024 2023\nNet worth 850.00 700.00 650.00\nTotal borrowings 2,500.00 2,000.00 1,000.00\n"
              "Revenue from operations 2,000.00 1,500.00"]           # the code cannot match two numbers to three periods

    def fake_call(payload: dict[str, Any]) -> dict[str, Any]:
        import json
        rows = [{"id": "revenue", "header_quote": "As at March 31, 2025 2024 2023", "row_quote": "Revenue from operations 2,000.00 1,500.00", "page": 1},
                {"id": "pat", "header_quote": "As at March 31, 2025 2024 2023", "row_quote": "Profit after tax 99.00 88.00 77.00", "page": 1}]   # not on the page
        return {"candidates": [{"content": {"parts": [{"text": json.dumps({"rows": rows})}]}}]}
    got2 = reader.ask_financials(pages2, D.split_sections(pages2), ["revenue", "pat"], call=fake_call)
    assert got2 == {}                                       # revenue's numbers do not match its periods, profit's quote is not on the page

    def good_call(payload: dict[str, Any]) -> dict[str, Any]:
        import json
        rows = [{"id": "pat", "header_quote": "As at March 31, 2025 2024 2023", "row_quote": "Total borrowings 2,500.00 2,000.00 1,000.00", "page": 1}]
        return {"candidates": [{"content": {"parts": [{"text": json.dumps({"rows": rows})}]}}]}
    assert reader.ask_financials(pages2, {}, ["pat"], call=good_call) == {}            # a quote of another row is not taken as profit


def test_documents_read_by_an_older_reader_are_read_again_for_live_issues(test_engine):  # noqa: F811
    from app.models.ipo import IpoDocument
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "OLDREADFIX", "company_name": "Oldread Fixture Limited", "status": "open", "open_date": date(2026, 12, 11),
                                    "close_date": date(2026, 12, 15)}, source="t", now=now)
        doc = IpoDocument(issue_id=i.id, kind="rhp", url="https://nsearchives.nseindia.com/content/ipo/OLDREADFIX.zip", status="read")
        db.add(doc)
        db.flush()
        db.add(IpoDocumentAnalysis(document_id=doc.id, reader_version="ipo-reader-0.1.0", built_at=now, sections={}, facts={}, answers={}, flags=[]))
        db.commit()
        assert [d.id for d in SV.live_document_queue(db, now=now)] == [doc.id]
        db.add(IpoDocumentAnalysis(document_id=doc.id, reader_version=D.READER_VERSION, built_at=now, sections={}, facts={}, answers={}, flags=[]))
        db.commit()
        assert SV.live_document_queue(db, now=now) == []


# --- reader 0.3: split headers, pages outside the summary, looser quote checks for words, peers by code -------------------------------------------------------

def _fixture_split_header() -> list[str]:
    """TEST FIXTURE: made-up pages. The summary table has two part-year columns whose header runs over four lines; a risk factor quotes a subsidiary's revenue."""
    p_and_l = ("SUMMARY OF FINANCIAL INFORMATION\nSummary of Restated Consolidated Statement of Profit and Loss\n(₹ in million, except per share data)\n"
               "Particulars Six months Six months Fiscal 2026 Fiscal 2025 Fiscal 2024\nperiod ended period ended\nSeptember 30, September 30,\n2026 2025\nIncome\n"
               "Revenue from operations 9,123.45 6,012.34 14,567.89 10,234.56 5,201.23\nTotal income 9,133.45 6,032.34 14,597.89 10,274.56 5,251.23\n"
               "Restated profit/(loss) for the period/year 812.30 401.20 1,200.50 (300.40) (900.10)\n"
               "Earnings per equity share – Basic and Diluted (in ₹) 1.20 0.60 1.80 (0.45) (1.40)\n")
    balance = ("Particulars As at September 30, 2026 As at March 31, 2026 2025 2024\nNet worth 21,858.11 20,100.00 17,059.57 10,383.64\n"
               "Total borrowings (as per balance sheet) 50,000.00 45,000.00 30,000.00 20,000.00\n")
    risk = ("RISK FACTORS\n(₹ in million)\nParticulars Fiscal 2024 Fiscal 2025\nRevenue from operations 520.22 121.20\nOur net worth borrowings earnings per share\n")
    pages = ["Cover page"] * 3 + [risk] + ["Text"] * 6 + [p_and_l, balance] + ["Text"] * 4
    return pages


def test_restated_rows_read_a_header_split_over_lines_and_skip_a_figure_quoted_elsewhere():
    pages = _fixture_split_header()
    fin = D.restated_lines(pages, {"summary_financials": {"from_page": 11, "to_page": 12}})
    assert fin["revenue"]["page"] == 11 and fin["revenue"]["values"] == {"stub": "912.345", "stub_2": "601.234", "FY2026": "1456.789", "FY2025": "1023.456",
                                                                          "FY2024": "520.123"}
    assert fin["pat"]["values"]["FY2025"] == "-30.04" and fin["eps_diluted"]["values"]["FY2026"] == "1.8"
    assert fin["net_worth"]["values"] == {"stub": "2185.811", "FY2026": "2010", "FY2025": "1705.957", "FY2024": "1038.364"}   # unit from the page before
    assert fin["borrowings"]["page"] == 12
    alone = D.restated_lines(pages, {})            # summary chapter not found: page 11 holds a whole summary table, page 4 only one quoted row
    assert alone["revenue"]["page"] == 11
    only_risk = D.restated_lines(pages[:4], {})
    assert "revenue" not in only_risk               # a single row on a risk-factor page is not taken as the company's results


def test_restated_rows_drop_revenue_that_cannot_sit_beside_total_income():
    # TEST FIXTURE: made-up rows; revenue read from a page of its own disagrees with the summary table's total income
    out = D._consistent({"revenue": {"values": {"FY2025": "12.12"}, "page": 395}, "total_income": {"values": {"FY2025": "1000"}, "page": 85},
                         "pat": {"values": {"FY2025": "50"}, "page": 85}})
    assert "revenue" not in out and "total_income" in out


def test_borrowings_missing_from_the_summary_is_read_from_the_indebtedness_chapter():
    """TEST FIXTURE: a lender's balance sheet splits current and non-current borrowings with no combined row, as real NBFC prospectuses do; the combined
    figure is stated only in the Financial Indebtedness chapter."""
    summary = ("SUMMARY OF FINANCIAL INFORMATION\n(₹ in million)\nParticulars Fiscal 2026 Fiscal 2025 Fiscal 2024\nRevenue from operations 9,123.45 6,012.34 5,201.23\n"
               "Restated profit for the year 812.30 401.20 (900.10)\nNet worth 2,100.00 1,800.00 1,000.00\n"
               "Non-current borrowings 1,200.00 1,000.00 800.00\nCurrent borrowings 900.00 700.00 600.00\n")
    indebtedness = "FINANCIAL INDEBTEDNESS\n(₹ in million)\nParticulars Fiscal 2026 Fiscal 2025 Fiscal 2024\nTotal borrowings 2,100.00 1,700.00 1,400.00\n"
    pages = [summary, "Text", "Text", "Text", indebtedness]
    sections = D.split_sections(pages)
    assert "indebtedness" in sections
    fin = D.restated_lines(pages, sections)
    assert "borrowings" not in D._page_rows(pages, 1, "million")           # the balance sheet alone states no combined total
    assert fin["borrowings"] == {"values": {"FY2026": "210", "FY2025": "170", "FY2024": "140"}, "unit": "crore", "source_unit": "million", "page": 5}
    assert fin["revenue"]["page"] == 1                                    # the ordinary summary-table rows are unaffected


def test_a_subsidiarys_own_figures_captioned_as_such_are_not_read_as_the_issuers():
    """TEST FIXTURE: a subsidiary's own revenue, net worth and EPS, captioned as such, must not be read as the issuer's restated summary."""
    caption = "Certain key financial indicators of Subco Limited are set forth below:"
    assert D._is_other_entity_page(caption, "Parentco Limited") is True
    assert D._is_other_entity_page(caption, None) is False                 # no company name given: nothing is excluded by name
    assert D._is_other_entity_page(caption, "Subco Limited") is False      # the issuer's own name: not excluded
    assert D._is_other_entity_page("Results of operations of our Material Subsidiary are discussed below.", "Parentco Limited") is True

    subco = (f"OUR BUSINESS\n{caption}\n(₹ in crore)\nParticulars Fiscal 2026 Fiscal 2025 Fiscal 2024\n"
             "Revenue from operations 10.00 9.00 8.00\nNet worth 5.00 4.00 3.00\nEarnings per share (Diluted) (in ₹) 1.00 0.90 0.80\n")
    own = ("RISK FACTORS\nOur business depends on revenue from operations and net worth, set forth below on a consolidated basis:\n(₹ in crore)\n"
           "Particulars Fiscal 2026 Fiscal 2025 Fiscal 2024\nRevenue from operations 100.00 90.00 80.00\nNet worth 50.00 40.00 30.00\n"
           "Earnings per share (Diluted) (in ₹) 10.00 9.00 8.00\n")
    pages = [subco, own]
    sections = D.split_sections(pages)
    fin = D.restated_lines(pages, sections, company_name="Parentco Limited")
    assert fin["revenue"]["page"] == 2 and fin["revenue"]["values"]["FY2026"] == "100"
    without_name = D.restated_lines(pages, sections)
    assert without_name["revenue"]["page"] == 1                            # without a company name, nothing is excluded by caption


def test_operating_cash_flow_read_from_the_summary_feeds_the_cash_quality_check():
    pages = ["SUMMARY OF FINANCIAL INFORMATION\n(₹ in crore)\nParticulars Fiscal 2026 Fiscal 2025\nRestated profit for the year 50.00 40.00\n"
             "Net cash flow used in operating activities (10.00) 30.00\n"]
    sections = D.split_sections(pages)
    fin = D.restated_lines(pages, sections)
    assert fin["cfo"]["values"]["FY2026"] == "-10"
    d = D.derived({"financials": fin}, price_high=None)
    assert d["pat_not_cash_backed"] is True and d["latest_ocf_cr"] == "-10"


def test_percentages_are_not_read_as_amounts():
    assert D._columns("Particulars Fiscal 2026 Fiscal 2025", " 12.5% 10.1%") is None


def test_quote_check_for_words_allows_punctuation_ellipsis_and_a_page_off_by_one_but_never_a_changed_figure():
    pages = ["Page one.", "We have experienced negative cash flows from operating activities in Fiscal 2026 – and Fiscal 2025.",
             "Our top ten customers contributed 62.5% of our revenue from operations in Fiscal 2026."]
    assert reader.locate("negative cash flows from operating activities in Fiscal 2026 - and Fiscal 2025", 2, pages) == 2
    assert reader.locate("We have experienced negative cash flows ... Fiscal 2025.", 2, pages) == 2
    assert reader.locate("top ten customers contributed 62.5% of our revenue", 2, pages) == 3        # page given was off by one
    assert reader.locate("top ten customers contributed 6.25% of our revenue", 3, pages) is None      # a figure must match as written
    assert reader.locate("customers contributed 625% of our revenue", 3, pages) is None
    assert reader.verify({"quote": "negative cash flows from operating activities in Fiscal 2026 - and", "page": 2}, pages) is False  # figures' check stays exact


def test_reader_asks_a_few_questions_per_call_and_tries_a_failed_call_once_more():
    pages = _fixture_doc()
    sections = D.split_sections(pages)
    calls: list[str] = []

    def flaky(payload: dict[str, Any]) -> dict[str, Any]:
        text = payload["contents"][0]["parts"][0]["text"]
        calls.append(text)
        if "Section: risk_factors" in text and sum("Section: risk_factors" in c for c in calls) == 1:
            raise TimeoutError("made-up failure")
        import json
        return {"candidates": [{"content": {"parts": [{"text": json.dumps({"answers": []})}]}}]}
    answers, _ = reader.ask(pages, sections, call=flaky)
    risk_calls = [c for c in calls if "Section: risk_factors" in c]
    n_risk = sum(1 for q in reader.QUESTIONS if q["section"] == "risk_factors")
    batches = -(-n_risk // reader.QUESTIONS_PER_CALL)
    assert all(c.count("\n- ") <= reader.QUESTIONS_PER_CALL for c in calls)
    assert len(risk_calls) == batches + 1            # the first batch tried twice
    assert not any(a.get("error") for a in answers.values())


def test_peer_pages_are_kept_and_reading_summary_counts_outcomes():
    pages = ["Text"] * 5 + ["BASIS FOR OFFER PRICE\nComparison with listed industry peers\nName P/E\nPeerfix Finance Limited 22.4"] + ["Text"] * 3
    got = D.peer_text(pages, {"basis_price": {"from_page": 6, "to_page": 8}})
    assert got["pages"] == [6] and "Peerfix Finance Limited" in got["text"]
    assert D.peer_text(["Text"] * 4, {}) is None
    summary = SV.reading_summary({"a": {"verified": True}, "b": {"answer": "yes", "verified": False}, "c": {"answer": "not_stated", "verified": False},
                                  "d": {"answer": "not_stated", "section_missing": True}, "e": {"answer": "not_stated", "error": True}}, "gemini:x")
    assert summary["asked"] == len(reader.QUESTIONS) and summary["checked"] == 0      # ids not among the questions are not counted
    qid = [q["id"] for q in reader.QUESTIONS]
    s2 = SV.reading_summary({qid[0]: {"verified": True}, qid[1]: {"answer": "yes"}, qid[2]: {"answer": "not_stated"}, qid[3]: {"section_missing": True},
                             qid[4]: {"error": True}}, "gemini:x")
    assert (s2["checked"], s2["unchecked"], s2["not_stated"], s2["no_chapter"], s2["failed"]) == (1, 1, 1, 1, 1)
    assert SV.reading_summary({}, None)["ai"] is False


def test_pdf_pages_are_read_in_a_separate_process():
    from app.research.ipo import pdftext
    # TEST FIXTURE: a two-page PDF written by hand
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>"]
    for i, t in enumerate(["Revenue from operations 1,234.56", "page two"]):
        stream = f"BT /F1 12 Tf 72 720 Td ({t}) Tj ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R /Resources << /Font << /F1 7 0 R >> >> >>")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offs = "%PDF-1.4\n", []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += f"{i + 1} 0 obj\n{o}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF"
    assert pdftext.pages_isolated(out.encode()) == ["Revenue from operations 1,234.56", "page two"]
    with pytest.raises(pdftext.PdfUnreadable):
        pdftext.pages_isolated(b"not a pdf")


# --- reader 0.4: Gemini copies the restated table and the peers table, code checks each figure on its page (TEST FIXTURES: every name and number made up) -----

def _gem(body: dict[str, Any]) -> dict[str, Any]:
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(body)}]}}]}


EX_PAGES = [   # TEST FIXTURE: a made-up 6-page offer document
    "RISK FACTORS\nOur revenue from operations for a segment was ₹ 81.89 million in Fiscal 2024 and ₹ 12.42 million in Fiscal 2025.",
    "SUMMARY OF FINANCIAL INFORMATION\n(₹ in million, unless otherwise stated)\nParticulars Six months ended September 30, 2026 Fiscal 2026 Fiscal 2025 Fiscal 2024\n"
    "Revenue from operations 6,123.40 10,937.10 7,716.20 5,995.30\nTotal income 6,201.10 10,979.54 7,734.51 6,004.40\n"
    "Restated profit for the period/year 402.10 713.56 424.42 266.08\nNet worth 4,102.00 3,700.20 2,980.10 2,555.70\n"
    "Total borrowings 1,210.00 1,340.50 1,122.00 998.30\nDiluted EPS (in ₹) 3.27 5.80 3.99 2.64",
    "BASIS FOR OFFER PRICE\nComparison with listed industry peers\nName of company P/E Diluted EPS RoNW (%)\nTest Issuer Limited NA 5.80 19.28\n"
    "Alpha Peer Industries Limited 41.20 22.10 14.30\nBeta Peer Works Limited 55.80 9.60 11.10\nGamma Peer Systems Limited 38.40 15.00 16.00",
    "CAPITAL STRUCTURE\nNothing here.", "OBJECTS OF THE OFFER\nNothing here.", "LITIGATION\nNothing here.",
]
EX_SECTIONS = {"summary_financials": {"from_page": 2, "to_page": 2}, "basis_price": {"from_page": 3, "to_page": 3}}


def _fin_answer(**over: Any) -> dict[str, Any]:
    body = {"unit_line": "(₹ in million, unless otherwise stated)", "unit_page": 2,
            "periods": [{"key": "p1", "printed": "Six months ended September 30, 2026", "period_end": "2026-09-30", "months": 6},
                        {"key": "p2", "printed": "Fiscal 2026", "period_end": "2026-03-31", "months": 12},
                        {"key": "p3", "printed": "Fiscal 2025", "period_end": "2025-03-31", "months": 12},
                        {"key": "p4", "printed": "Fiscal 2024", "period_end": "2024-03-31", "months": 12}],
            "rows": [{"id": "revenue", "label": "Revenue from operations", "page": 2, "values": [
                         {"period": "p1", "printed": "6,123.40"}, {"period": "p2", "printed": "10,937.10"}, {"period": "p3", "printed": "7,716.20"},
                         {"period": "p4", "printed": "5,995.30"}]},
                     {"id": "pat", "label": "Restated profit for the period/year", "page": 2, "values": [
                         {"period": "p2", "printed": "713.56"}, {"period": "p3", "printed": "424.42"}, {"period": "p4", "printed": "266.08"}]},
                     {"id": "borrowings", "label": "Total borrowings", "page": 2, "values": [   # one figure not printed on the page: that one is dropped
                         {"period": "p2", "printed": "1,340.50"}, {"period": "p3", "printed": "1,999.99"}, {"period": "p4", "printed": "998.30"}]},
                     {"id": "eps_diluted", "label": "Diluted EPS (in ₹)", "page": 2, "values": [
                         {"period": "p2", "printed": "5.80"}, {"period": "p3", "printed": "3.99"}]},
                     {"id": "net_worth", "label": "Net worth", "page": 7, "values": [{"period": "p2", "printed": "3,700.20"}]}]}
    body.update(over)
    return body


def test_extract_financials_keeps_only_figures_printed_on_their_page():
    from app.research.ipo import extract as EX
    out = EX.financials(EX_PAGES, EX_SECTIONS, call=lambda payload: _gem(_fin_answer()))
    assert out["revenue"]["values"] == {"stub": "612.34", "FY2026": "1093.71", "FY2025": "771.62", "FY2024": "599.53"}
    assert out["revenue"]["page"] == 2 and out["revenue"]["found_by"] == "gemini" and out["revenue"]["source_unit"] == "million"
    assert out["pat"]["values"]["FY2026"] == "71.356"
    assert out["borrowings"]["values"] == {"FY2026": "134.05", "FY2024": "99.83"}       # 1,999.99 is not on page 2
    assert out["eps_diluted"]["values"] == {"FY2026": "5.8", "FY2025": "3.99"} and out["eps_diluted"]["unit"] == "rupees"
    assert "net_worth" not in out                                                         # page 7 does not exist


def test_extract_financials_needs_the_unit_line_on_its_page():
    from app.research.ipo import extract as EX
    out = EX.financials(EX_PAGES, EX_SECTIONS, call=lambda payload: _gem(_fin_answer(unit_line="(₹ in crore)")))
    assert set(out) == {"eps_diluted"}            # money rows need a unit that is printed; EPS is in rupees


def test_extract_figure_checks():
    from app.research.ipo import extract as EX
    assert EX.on_page("10,937.10", "Revenue 6,123.40 10,937.10")
    assert not EX.on_page("10,937.1", "Revenue 6,123.40 10,937.10")
    assert EX.on_page("(12.50)", "Loss (12.50) 3.10")
    assert EX._value("(12.50)") == Decimal("-12.50") and EX._value("NA") is None
    assert EX._period_key("2026-03-31", 12) == "FY2026" and EX._period_key("2026-09-30", 6) == "stub" and EX._period_key("bad", 12) is None


def test_extract_peers_and_their_median_pe():
    from app.research.ipo import extract as EX
    body = {"peers": [{"name": "Test Issuer Limited", "page": 3, "is_company": True, "pe": "", "eps_diluted": "5.80", "ronw": "19.28", "revenue": ""},
                      {"name": "Alpha Peer Industries Limited", "page": 3, "is_company": False, "pe": "41.20", "eps_diluted": "22.10", "ronw": "14.30", "revenue": ""},
                      {"name": "Beta Peer Works Limited", "page": 3, "is_company": False, "pe": "55.80", "eps_diluted": "9.60", "ronw": "11.10", "revenue": ""},
                      {"name": "Gamma Peer Systems Limited", "page": 3, "is_company": False, "pe": "99.90", "eps_diluted": "15.00", "ronw": "16.00", "revenue": ""},
                      {"name": "Made Up Not On Page Limited", "page": 3, "is_company": False, "pe": "20.00", "eps_diluted": "", "ronw": "", "revenue": ""}]}
    rows = EX.peers(EX_PAGES, EX_SECTIONS, call=lambda payload: _gem(body))
    assert [r["name"] for r in rows] == ["Test Issuer Limited", "Alpha Peer Industries Limited", "Beta Peer Works Limited", "Gamma Peer Systems Limited"]
    assert rows[3]["pe"] is None                  # 99.90 is not printed on page 3
    assert EX.peer_pe_median(rows) == (48.5, 2)


def test_cross_check_keeps_codes_value_on_disagreement_and_fills_gaps_from_gemini():
    code_fin = {"revenue": {"values": {"FY2026": "100", "FY2025": "90"}, "page": 10, "unit": "crore"},
                "net_worth": {"values": {"FY2026": "50"}, "page": 11, "unit": "crore"}}
    gemini_fin = {"revenue": {"values": {"FY2026": "100.5", "FY2025": "40", "FY2024": "80"}, "page": 10, "unit": "crore", "found_by": "gemini"},
                  "borrowings": {"values": {"FY2026": "20"}, "page": 12, "unit": "crore", "found_by": "gemini"}}
    out = D.cross_check_financials(code_fin, gemini_fin)
    rev = out["revenue"]
    assert rev["values"] == {"FY2026": "100", "FY2025": "90", "FY2024": "80"}         # FY2026 agrees (0.5% apart); FY2025 disagrees: code's value kept
    assert rev["period_source"] == {"FY2026": "both", "FY2025": "code", "FY2024": "gemini"}
    assert rev["gemini_disagreement"] == {"FY2025": "40"}
    assert "gemini_disagreement" not in out["net_worth"]                              # Gemini never read this row: untouched
    assert out["borrowings"]["values"]["FY2026"] == "20" and out["borrowings"]["found_by"] == "gemini"  # a row only Gemini read is kept as is


def test_extract_off_without_ai(monkeypatch):
    from app.research.ipo import extract as EX, reader
    monkeypatch.setattr(reader, "ai_available", lambda: False)
    assert EX.financials(EX_PAGES, EX_SECTIONS) == {} and EX.peers(EX_PAGES, EX_SECTIONS) == []


def test_page_text_is_kept_and_read_back(tmp_path):
    from app.research.ipo import pdftext
    pdftext.save_text(tmp_path, "abc123", ["page one", "page two"])
    assert pdftext.load_text(tmp_path, "abc123") == ["page one", "page two"]
    assert pdftext.load_text(tmp_path, "missing") is None


def test_reads_cut_off_by_a_restart_go_back_in_the_queue(test_engine):  # noqa: F811
    from app.models.ipo import IpoDocument
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "REQUEUEFIX", "company_name": "Requeue Fixture Limited", "status": "open"}, source="t", now=now)
        doc = IpoDocument(issue_id=i.id, kind="rhp", url="https://nsearchives.nseindia.com/content/ipo/REQUEUEFIX.zip", status="reading", error="old")
        db.add(doc)
        db.commit()
        assert SV.requeue_interrupted_reads(db) >= 1
        db.refresh(doc)
        assert doc.status == "pending" and doc.error is None
        other = IpoDocument(issue_id=i.id, kind="drhp", url="https://nsearchives.nseindia.com/content/ipo/REQUEUEFIX2.zip", status="reading",
                            error="reader:another-container:12", fetched_at=now)
        db.add(other)
        db.commit()
        SV.requeue_interrupted_reads(db)                                       # a re-read run by hand in another container is left to finish
        db.refresh(other)
        assert other.status == "reading"


def test_a_document_being_read_elsewhere_is_not_read_twice(test_engine):  # noqa: F811
    from app.models.ipo import IpoDocument
    now = datetime.now(timezone.utc)
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "BUSYFIX", "company_name": "Busy Fixture Limited", "status": "open"}, source="t", now=now)
        doc = IpoDocument(issue_id=i.id, kind="rhp", url="https://nsearchives.nseindia.com/content/ipo/BUSYFIX.zip", status="reading",
                          error="reader:another-container:12", fetched_at=now - timedelta(minutes=10))
        db.add(doc)
        db.commit()
        assert SV.read_document(db, None, doc, now=now) == "busy"              # type: ignore[arg-type]
        db.refresh(doc)
        assert doc.status == "reading" and doc.error == "reader:another-container:12"


def test_document_text_returns_the_pages_the_reader_saw(test_engine, tmp_path, monkeypatch):  # noqa: F811
    from app.models.ipo import IpoDocument
    from app.research.ipo import pdftext
    monkeypatch.setattr(settings, "ipo_raw_dir", str(tmp_path))
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "TEXTFIX", "company_name": "Text Fixture Limited", "status": "open"}, source="t", now=now)
        kept = IpoDocument(issue_id=i.id, kind="rhp", url="https://nsearchives.nseindia.com/content/ipo/TEXTFIX.zip", status="read", sha256="feedbeef", pages=3)
        db.add(kept)
        db.commit()
        pdftext.save_text(str(tmp_path), "feedbeef", ["Cover", "Revenue from operations 1,234.50", "Revenue again"])   # TEST FIXTURE text
        got = SV.document_text(db, i.id, "rhp", start=2, end=3, find="revenue")
        assert got["state"] == "ready" and got["find"]["pages"] == [2, 3] and [p["page"] for p in got["text_pages"]] == [2, 3]
        kept.sha256 = "notcached"
        db.commit()
        assert SV.document_text(db, i.id, "rhp")["state"] == "not_kept"           # nothing on disk, nothing downloaded
        assert SV.document_text(db, i.id, "drhp") is None


def test_document_summary_shows_the_latest_year_with_pages_and_peers():
    from app.models.ipo import IpoDocument
    doc = IpoDocument(kind="rhp", url="u", status="reading", pages=540, fetched_at=datetime.now(timezone.utc) - timedelta(minutes=5))
    an = IpoDocumentAnalysis(reader_version=D.READER_VERSION, built_at=datetime(2026, 12, 13, tzinfo=timezone.utc), ai_model="m", flags=[], sections={},
                             answers={"business_summary": {"summary": "Makes fixture widgets.", "page": 140, "verified": True},
                                      "objects_summary": {"summary": "Not checked.", "page": 95, "verified": False}},
                             facts={"financials": {"revenue": {"values": {"FY2025": "400", "FY2026": "500"}, "page": 2, "unit": "crore", "found_by": "gemini"}},
                                    "derived": {"revenue_cagr_pct": 25.0, "issue_pe": 30.0},
                                    "peer_table": [{"name": "Alpha Peer", "is_company": False, "pe": "40"}, {"name": "Beta Peer", "is_company": False, "pe": "50"},
                                                   {"name": "Issuer", "is_company": True, "pe": None}]})
    s = SV.document_summary(None, None, (doc, an))   # type: ignore[arg-type]
    assert s["rereading"] is True and s["latest_year"] == "FY2026"
    doc.fetched_at = datetime.now(timezone.utc) - timedelta(hours=3)             # a read that stopped long ago no longer shows as being read
    assert SV.document_summary(None, None, (doc, an))["rereading"] is False   # type: ignore[arg-type]
    assert SV.shown_status(doc, an) == "read" and SV.shown_status(doc, None) == "failed"
    doc.fetched_at, an.built_at = datetime.now(timezone.utc) - timedelta(minutes=5), datetime.now(timezone.utc)  # the reading shown came after the mark
    assert SV.document_summary(None, None, (doc, an))["rereading"] is False   # type: ignore[arg-type]
    assert s["figures"]["revenue"] == {"value": "500", "page": 2, "unit": "crore", "by": "gemini", "disagreement": None}
    assert s["business"]["page"] == 140 and s["objects"] is None                # unverified answers are left out
    assert s["peer_pe_median"] == 45.0 and s["peers_with_pe"] == 2 and [p["name"] for p in s["peers"]] == ["Alpha Peer", "Beta Peer"]
    assert s["figures_checked"] == 4


def test_extract_financials_drops_a_row_copied_into_the_wrong_columns():
    from app.research.ipo import extract as EX
    body = _fin_answer()
    body["rows"][0]["values"] = [{"period": "p1", "printed": "6,123.40"}, {"period": "p2", "printed": "7,716.20"},      # TEST FIXTURE: Fiscal 2026 and
                                 {"period": "p3", "printed": "10,937.10"}, {"period": "p4", "printed": "5,995.30"}]   # Fiscal 2025 swapped
    body["rows"][1]["values"] = [{"period": "p1", "printed": "713.56"}, {"period": "p2", "printed": "713.56"},           # one figure in two columns
                                 {"period": "p3", "printed": "424.42"}, {"period": "p4", "printed": "266.08"}]
    out = EX.financials(EX_PAGES, EX_SECTIONS, call=lambda payload: _gem(body))
    assert "revenue" not in out and "pat" not in out
    assert out["borrowings"]["values"] == {"FY2026": "134.05", "FY2024": "99.83"}


def test_extract_financials_leaves_out_two_columns_read_as_the_same_year():
    from app.research.ipo import extract as EX
    body = _fin_answer()
    body["periods"][0] = {"key": "p1", "printed": "Six months ended September 30, 2026", "period_end": "2026-03-31", "months": None}   # TEST FIXTURE
    out = EX.financials(EX_PAGES, EX_SECTIONS, call=lambda payload: _gem(body))
    assert "FY2026" not in out["revenue"]["values"] and out["revenue"]["values"] == {"FY2025": "771.62", "FY2024": "599.53"}


def test_extract_order_check():
    from app.research.ipo import extract as EX
    line = "Revenue from operations 6,123.40 10,937.10 7,716.20"
    assert EX._in_printed_order(["6,123.40", "7,716.20"], line) is True
    assert EX._in_printed_order(["7,716.20", "6,123.40"], line) is False
    assert EX._in_printed_order(["6,123.40", "6,123.40"], line) is False
    assert EX._in_printed_order(["6,123.40", "1.00"], line) is None


# --- reader 0.6: headers whose dates are split over lines, sub-headings inside the table, the accounting ratios table -----------------------------------------

_WRAPPED_HEADER = ("(₹ in million, unless otherwise stated)\nParticulars For the six For the six For the year For the year For the year\n"
                   "months ended months ended ended March ended March ended March\nSeptember September 31, 2026 31, 2025 31, 2024\n30, 2026 30, 2025\n")


def _fixture_wrapped_header() -> list[str]:
    """TEST FIXTURE: made-up pages of a lender's offer document. The dates of the five columns (two half-years, three years) are split over four lines with
    no 'March 31, YYYY' on any one line; the table has sub-headings between its rows; net worth appears only in the accounting ratios table."""
    p_and_l = ("SUMMARY OF FINANCIAL INFORMATION\nRestated Consolidated Statement of Profit and Loss\n" + _WRAPPED_HEADER +
               "Income\nRevenue from operations\nInterest income 9,812.11 6,201.40 14,101.20 10,800.10 6,900.00\n"
               "Fees and commission income 1,203.28 784.39 1,744.28 1,289.30 818.63\n"
               "Total revenue from operations 11,015.39 6,985.79 15,845.48 12,089.40 7,718.63\n"
               "Total income 11,163.36 7,054.08 16,014.69 12,248.64 7,800.89\nExpenses\nFinance costs 3,000.00 2,000.00 5,000.00 4,000.00 2,500.00\n"
               "Profit before tax 2,963.36 1,654.08 3,414.69 1,548.64 1,300.89\nTax expense\nCurrent tax 717.47 395.74 840.04 411.32 288.41\n"
               "Restated profit for the period/year 2,245.89 1,258.34 2,574.65 1,137.32 1,012.48\n"
               "Earnings per share – Diluted (in ₹) 6.85 3.98 8.05 3.67 3.65\n")
    cash = ("Restated Consolidated Statement of Cash Flows\n" + _WRAPPED_HEADER + "Operating activities\nProfit before tax 2,963.36 1,654.08 3,414.69 1,548.64 1,300.89\n"
            "Net cash flows used in operating activities (A) (7,235.31) (6,035.36) (17,189.78) (8,724.65) (9,466.75)\n")
    ratios = ("OTHER FINANCIAL INFORMATION\nAccounting ratios\n(₹ in million, unless otherwise stated)\nParticulars Fiscal 2026 Fiscal 2025 Fiscal 2024\n"
              "Net worth 21,858.11 17,059.57 10,383.64\nReturn on net worth (%) 11.78 6.67 9.75\n")
    return ["Cover page"] * 5 + [p_and_l, cash] + ["Text"] * 5 + [ratios] + ["Text"] * 3


def test_restated_rows_read_dates_split_over_lines_past_sub_headings():
    pages = _fixture_wrapped_header()
    secs = {"summary_financials": {"from_page": 6, "to_page": 7}, "other_financial": {"from_page": 13, "to_page": 13}}
    fin = D.restated_lines(pages, secs)
    assert fin["revenue"]["values"] == {"stub": "1101.539", "stub_2": "698.579", "FY2026": "1584.548", "FY2025": "1208.94", "FY2024": "771.863"}
    assert fin["pat"]["values"]["FY2026"] == "257.465" and fin["pat"]["values"]["stub"] == "224.589"
    assert fin["eps_diluted"]["values"] == {"stub": "6.85", "stub_2": "3.98", "FY2026": "8.05", "FY2025": "3.67", "FY2024": "3.65"}
    assert fin["cfo"]["values"]["FY2026"] == "-1718.978" and fin["cfo"]["page"] == 7
    assert fin["net_worth"]["values"] == {"FY2026": "2185.811", "FY2025": "1705.957", "FY2024": "1038.364"} and fin["net_worth"]["page"] == 13
    assert fin["net_worth"]["found_by"] == "accounting_ratios"


def test_a_heading_is_not_read_with_the_row_under_it():
    pages = _fixture_wrapped_header()
    fin = D.restated_lines(pages, {"summary_financials": {"from_page": 6, "to_page": 7}})
    assert fin["revenue"]["values"]["FY2026"] == "1584.548"       # not 'Interest income' under the 'Revenue from operations' heading


def test_bare_full_years_take_the_latest_years_in_printed_order():
    assert D._bare_full_years("March September September 31, 2026 31, 2025 31, 2024 30, 2026 30, 2025", 3) == [2026, 2025, 2024]
    assert D._bare_full_years("March 31, 2024 31, 2025 31, 2026", 3) == [2024, 2025, 2026]
    assert D._bare_full_years("March 31, 2026 31, 2024", 2) == []                     # not consecutive: left unread


# --- reader 0.6.1: half-year dates printed after the year-end dates, dashed sub-rows, total borrowings beside revenue, date rows ------------------------------

_LATE_STUB_HEADER = ("(in ₹ million, except per share data)\nParticulars For the six For the six For the year For the year For the year\n"
                     "months period months period ended March ended March ended March\nended ended 31, 2026 31, 2025 31, 2024\n"
                     "September 30, September 30,\n2026 2025\n")


def _fixture_late_stub() -> list[str]:
    """TEST FIXTURE: made-up pages. The half-year columns come first, but their 'September 30' is printed on the lines after the year-end dates; revenue's
    parts are dashed sub-rows under a 'Revenue from operations' heading; total borrowings sit in a key indicators table outside the summary that prints the
    same revenue; the basis for offer price page prints an EPS table by date and mentions the accounting ratios."""
    p_and_l = ("SUMMARY OF FINANCIAL INFORMATION\nSummary of profit and loss\n" + _LATE_STUB_HEADER +
               "Income\nRevenue from operations\n- Interest on loans 500.00 300.00 900.00 700.00 400.00\n- Fees and commission income 100.00 60.00 150.00 120.00 90.00\n"
               "Total revenue from operations (I) 600.00 360.00 1,050.00 820.00 490.00\nTotal income (III = I + II) 620.00 370.00 1,080.00 840.00 500.00\n"
               "Restated profit for the period/year (IX = VII - 120.00 70.00 160.00 90.00 50.00\nVIII)\n"
               "Earnings per share – Diluted (in ₹)* 4.10 2.40 5.50 3.10 1.70\n")
    indicators = ("Key performance indicators\n(in ₹ million)\nAs at and for the six the six the Fiscal the Fiscal the Fiscal\n"
                  "months months ended 2026 ended 2025 ended 2024\nperiod ended period ended\nSeptember September\n30, 2026 30, 2025\n"
                  "Total revenue from operations 600.00 360.00 1,050.00 820.00 490.00\nTotal Borrowings (in ₹ million) (C=A+B) 2,400.00 1,500.00 2,000.00 1,200.00 900.00\n")
    basis = ("BASIS FOR OFFER PRICE\nThe information is derived from the Restated Financial Information. For details, see Other Financial Information - Accounting ratios.\n"
             "Fiscal/Period Ended Basic EPS (in ₹) Diluted EPS (in ₹) Weight\nMarch 31, 2026 5.60 5.50 3\nMarch 31, 2025 3.20 3.10 2\nMarch 31, 2024 1.80 1.70 1\n")
    return ["Cover page"] * 3 + [indicators] + ["Text"] * 2 + [p_and_l] + ["Text"] * 3 + [basis] + ["Text"] * 2


def test_half_year_columns_are_read_first_when_their_dates_are_printed_last():
    fin = D.restated_lines(_fixture_late_stub(), {"summary_financials": {"from_page": 7, "to_page": 7}})
    assert fin["total_income"]["values"] == {"stub": "62", "stub_2": "37", "FY2026": "108", "FY2025": "84", "FY2024": "50"}
    assert fin["eps_diluted"]["values"]["FY2026"] == "5.5" and fin["eps_diluted"]["page"] == 7


def test_dashed_sub_rows_under_a_heading_are_not_read_as_revenue():
    fin = D.restated_lines(_fixture_late_stub(), {"summary_financials": {"from_page": 7, "to_page": 7}})
    assert fin["revenue"]["values"] == {"stub": "60", "stub_2": "36", "FY2026": "105", "FY2025": "82", "FY2024": "49"}


def test_total_borrowings_read_from_a_table_that_prints_the_same_revenue():
    fin = D.restated_lines(_fixture_late_stub(), {"summary_financials": {"from_page": 7, "to_page": 7}})
    assert fin["borrowings"]["values"]["FY2026"] == "200" and fin["borrowings"]["page"] == 4 and fin["borrowings"]["found_by"] == "beside_revenue"


def test_a_row_of_dates_is_never_read_as_figures():
    assert D._row_values("March 31, 2026 5.60 5.50 3", 3) is None
    assert D._row_values("2,026.00 31.00 5.50", 3) is not None


def test_issue_pe_from_the_peer_tables_own_row_when_the_eps_row_was_not_read():
    from decimal import Decimal
    facts = {"financials": {"eps_diluted": {"values": {"stub": "31", "stub_2": "2026"}, "page": 173}},          # TEST FIXTURE: only half-year junk read
             "peer_table": [{"name": "Our Company", "is_company": True, "eps_diluted": "8.05", "page": 174}, {"name": "Peer", "pe": "30.0", "eps_diluted": "10"}]}
    d = D.derived(facts, price_high=Decimal("179"))
    assert d["issue_pe"] == 22.2 and d["issue_eps"] == "8.05" and d["issue_eps_page"] == 174
    assert "issue_pe" not in D.derived(facts, price_high=None)


def test_issue_pe_follows_a_price_band_announced_after_the_reading():
    from types import SimpleNamespace
    from decimal import Decimal
    from app.research.ipo import service as S
    facts = {"financials": {"eps_diluted": {"values": {"FY2026": "5"}, "page": 9}}, "derived": {"roe_pct": 12.0}}   # TEST FIXTURE: read before the band
    fresh = S._fresh_facts(SimpleNamespace(price_high=Decimal("100")), facts)
    assert fresh["derived"]["issue_pe"] == 20.0 and fresh["derived"]["roe_pct"] == 12.0 and "issue_pe" not in facts["derived"]


def test_pe_on_the_shares_after_the_issue_counts_the_fresh_shares():
    # latest year profit ₹33.507 crore, diluted EPS ₹3.72 (shares before about 9.01 crore), fresh issue ₹800 crore at an upper band of ₹222
    facts = {"financials": {"pat": {"values": {"FY2026": "33.507"}}, "eps_diluted": {"values": {"FY2026": "3.72"}, "page": 9}},
             "offer": {"fresh_issue_cr": {"value": "800", "page": 2}}}
    d = D.derived(facts, price_high=Decimal("222"))
    assert d["issue_pe"] == 59.7 and d["issue_pe_post"] == 83.6 and d["post_issue_dilution_pct"] == 40.0
    sold_only = {**facts, "offer": {"ofs_only": {"value": True, "page": 2}}}
    assert D.derived(sold_only, price_high=Decimal("222"))["issue_pe_post"] == 59.7
    unknown = {**facts, "offer": {"fresh_issue_cr": {"value": None, "page": 2}}}
    assert "issue_pe_post" not in D.derived(unknown, price_high=Decimal("222"))


def test_ml_gmp_is_written_before_listing_and_scored_after(test_engine):  # noqa: F811
    """TEST FIXTURE: a made-up issue and a made-up model document. The call is written once the final bids are in, never twice, and scored on the listing."""
    from app.research.ipo import forward as FWD
    from app.models.ipo import IpoMlForecast
    now = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "GMPFIX", "company_name": "Gmpfix Ltd", "status": "closed", "open_date": date(2026, 12, 9),
                                    "close_date": date(2026, 12, 11), "price_high": Decimal("200")}, source="t", now=now)
        db.add(IpoSubscriptionSnapshot(issue_id=i.id, taken_at=now, fetched_at=now, is_final=True, source="t",
                                       categories={"qib": {"times": 40.0}, "nii": {"times": 20.0}, "retail": {"times": 8.0}, "total": {"times": 21.0}}))
        db.commit()
        fake = {"state": "learning", "version": "test"}
        import app.research.ipo.model as Mod
        real = Mod.score
        Mod.score = lambda doc, feats: {"p_higher": 0.8, "expected_gain_pct": 12.5}
        try:
            assert FWD.record(db, now=now, doc=fake) == 1
            assert FWD.record(db, now=now, doc=fake) == 0            # written once
        finally:
            Mod.score = real
        f = db.get(IpoMlForecast, i.id)
        assert f.gmp_rs == Decimal("25.00") and f.model_state == "learning"
        assert FWD.score(db, now=now) == 0                           # not listed yet
        i.status, i.listing_date = "listed", date(2026, 12, 16)
        db.add(IpoOutcome(issue_id=i.id, listing_date=i.listing_date, gain_open_pct=8.0, gain_close_pct=5.0, withdrawn=False, source="dhan_nse", recorded_at=now))
        db.commit()
        assert FWD.score(db, now=now) == 1
        s = FWD.summary(db)
        assert s["made"] == 1 and s["scored"] == 1 and s["direction_right_pct"] == 100.0 and s["avg_miss_pct"] == 7.5 and s["avg_miss_rs"] == 15.0
        assert s["recent"][0]["actual_rs"] == 10.0
