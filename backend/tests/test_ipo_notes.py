"""Investor notes read by code from offer documents. TEST FIXTURE: every page below copies the layout of real offer documents (wrapped labels, footnote
marks, unit columns, part-year columns first or last, Indian digit grouping) with made-up companies and made-up numbers."""
from decimal import Decimal

from app.research.ipo import notes as N
from test_research_pipeline import test_engine  # noqa: F401

# TEST FIXTURE: a lender's KPI table, part years first, header split over lines, unit column, footnote marks, a label carried onto the next line.
KPI_LENDER = """Key Performance Indicators
Particulars Unit As of/ For the six As of / For the Financial Year
months period ended ended March 31,
September 30
2026 2025 2026 2025 2024
Unique active customers(1) Nos. 12,00,000 9,00,000 11,00,000 8,00,000 6,00,000
Total Assets Under Management (“AUM”)(15) in ₹ million 50,000.00 30,000.00 40,000.00 25,000.00 20,000.00
Gross Stage 3 Loans(8) in ₹ million 900.00 500.00 600.00 650.00 400.00
Gross stage 3 loans ratio(9) % 1.80% 1.67% 1.50% 2.60% 2.00%
Net stage 3 loans ratio(10) % 0.40% 0.45% 0.35% 0.80% 0.60%
Provision coverage ratio(12) % 78.00% 73.00% 77.00% 69.00% 70.00%
Total Gross Loans (on-book)(16) in ₹ million 40,000.00 25,000.00 32,000.00 20,000.00 15,000.00
Return on Equity(13) % 14.00% 12.00% 13.50% 9.00% 3.00%
"""

# TEST FIXTURE: risk factor tables with 'Fiscal' columns and part years named by bare years under 'September'.
RISKS = """RISK FACTORS
1. Our business is significantly dependent on the lending activities of our Material
Subsidiary and any adverse development could affect us.
Some text about the risk.
Particulars As of and for the six months As of and for the Fiscal
period ended September 30,
2026 2025 2026 2025 2024
AUM-Secured loans (as a % 2.00% 0.50% 1.00% 0.20% Nil
of Total AUM)
Particulars For the six For the six Fiscal 2026 Fiscal 2025 Fiscal 2024
months months
period ended period ended
September September
30, 2026 30, 2025
Loss on guarantees settled (in ₹ million) 400.00 300.00 1,500.00 900.00 200.00
Contribution of our Material Subsidiary to our 94.00% 80.00% 82.00% 78.00% 84.00%
total revenue from operations (in %)
Finance Costs (in ₹ million) 2,000.00 1,000.00 2,500.00 1,500.00 1,000.00
Current Borrowings (as a % of total borrowing) 58.00% 50.00% 55.00% 40.00% 30.00%
2. We operate in a highly competitive industry and may not be able to
compete effectively.
On January 2, 2025, trading in one series of non-convertible debentures issued by our Material Subsidiary was suspended by the BSE for a delay in filing.
There are no instances of default in repayment of principal or interest in the past.
"""

# TEST FIXTURE: basis for offer price.
BASIS = """BASIS FOR OFFER PRICE
C. Industry Peer Group P/E ratio
Particulars P/E ratio
Highest 70.10
Lowest 15.20
Average 35.50
D. Industry Peer Group P/B ratio
Highest 5.40
Lowest 2.40
Average 3.40
F. Net Asset Value (“NAV”) per Share
Period NAV per Equity Share (₹)
As on September 30, 2026 80.00
As on March 31, 2026 70.00
- At the Cap Price [●]*
G. Comparison of accounting ratios with Listed Industry Peers
O. Weighted average cost of acquisition
(a) Weighted average cost of acquisition of Primary Issuances Nil [●] [●]
(b) Weighted average cost of acquisition of Secondary Transactions Nil [●] [●]
- Based on Primary Issuance Nil [●] [●]
- Based on Secondary Transactions 200.00 [●] [●]
"""

# TEST FIXTURE: capital structure with the selling shareholders' cost and WACA by period.
CAPITAL = """CAPITAL STRUCTURE
The aggregate of 30,00,00,000 Equity Shares outstanding prior to the Offer.
Last one year preceding the date of this Red Herring 120.00 [●] Nil – 104,000
Prospectus
Last three years preceding the date 140.00 [●] Nil – 104,000
of this Red Herring Prospectus
30. Average cost of acquisition of Specified Securities for the Selling Shareholders
Name of the Selling Shareholder Number of Equity Average cost of
Shares acquisition per Equity
Share* (in ₹)
The Example Fund III Pte. Ltd. 70,000,000 90.50
Sample Ventures 8,000,000 10.70
Notes:
Each equity share of face value of ₹10 has been sub-divided into two Equity Shares of face value of ₹5 each. Bonus issue in the ratio of 399:1 was made.
Our Company does not have an identifiable promoter in terms of the SEBI ICDR Regulations.
"""

# TEST FIXTURE: litigation summary table.
LITIGATION = """OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS
Category of individuals / entities Criminal Tax proceedings Statutory or Material civil Aggregate
proceedings regulatory litigation amount
proceedings involved (in ₹
million)(1)
Against the Company Nil 3 Nil Nil 140.00
By our Material Subsidiary 1,200 NA NA Nil 250.00
Against our Material Subsidiary Nil 6 2 Nil 70.00
Against the Directors Nil Nil Nil Nil Nil
The RBI carried out an inspection of our Material Subsidiary for Fiscal 2024 and made certain observations regarding deficiencies in its collection practices.
As a non-banking financial company, our Material Subsidiary is subject to periodic inspections by the RBI, and any non-compliance with observations made by the RBI could subject us to penalties.
Default risks primarily include delay in repayment of principal or interest on our loans.
(b) actions (including all outstanding penalties and show cause notices) taken by regulatory or statutory authorities against the Relevant Parties;
"""


def _doc():
    pages = ["cover"] * 3 + [RISKS, CAPITAL, BASIS, KPI_LENDER, LITIGATION]
    sections = {"risk_factors": {"from_page": 4, "to_page": 4}, "capital_structure": {"from_page": 5, "to_page": 5},
                "basis_price": {"from_page": 6, "to_page": 7}, "litigation": {"from_page": 8, "to_page": 8}}
    return pages, sections


def test_kpi_rows_get_their_periods_units_and_clean_labels():
    pages, sections = _doc()
    n = N.read(pages, sections)
    k = {r["label"]: r for r in n["kpi_table"]}
    aum = k["Total Assets Under Management (“AUM”)"]
    assert aum["unit"] == "cr" and [v["period"] for v in aum["values"]] == ["2026-09", "2025-09", "FY2026", "FY2025", "FY2024"]
    assert aum["values"][0]["value"] == "5000" and aum["values"][0]["label"] == "Sep 2026"
    assert k["Unique active customers"]["values"][2]["value"] == "1100000"
    assert k["Gross stage 3 loans ratio"]["unit"] == "%"
    m = n["metrics"]
    assert m["gs3_ratio"]["values"][0]["value"] == "1.8" and m["pcr"]["values"][2]["value"] == "77"
    assert m["gs3_amount"]["page"] == 7 and m["gross_loans"]["values"][0]["value"] == "4000"


def test_risk_tables_with_fiscal_columns_and_wrapped_labels():
    pages, sections = _doc()
    m = N.read(pages, sections)["metrics"]
    g = m["guarantee_losses"]
    assert [v["period"] for v in g["values"]] == ["2026-09", "2025-09", "FY2026", "FY2025", "FY2024"]
    assert g["values"][2]["value"] == "150" and g["unit"] == "cr"
    assert m["subsidiary_revenue_share"]["values"][0]["value"] == "94"
    assert m["current_borrowings_share"]["values"][0]["value"] == "58"
    assert m["finance_costs"]["values"][1]["value"] == "100"


def test_basis_waca_sellers_and_shares():
    pages, sections = _doc()
    n = N.read(pages, sections)
    assert n["industry_pe"] == {"page": 6, "high": "70.1", "low": "15.2", "avg": "35.5"}
    assert n["industry_pb"]["avg"] == "3.4"
    assert n["nav"]["value"] == "80" and "September 30, 2026" in n["nav"]["as_of"]
    w = n["waca"]
    assert w["secondary_waca"]["value"] == "200" and w["primary_waca"]["value"] is None
    assert w["selling_waca_1y"]["value"] == "120" and w["selling_waca_3y"]["value"] == "140"
    s = n["selling_costs"]
    assert [x["name"] for x in s] == ["The Example Fund III Pte. Ltd.", "Sample Ventures"] and s[1]["avg_cost"] == "10.7"
    assert n["pre_offer_shares"]["value"] == 300_000_000
    assert {a["kind"] for a in n["corporate_actions"]} == {"bonus", "split"}
    assert n["no_promoter_page"] == 5


def test_litigation_risks_and_sentences():
    pages, sections = _doc()
    n = N.read(pages, sections)
    rows = {r["who"]: r for r in n["litigation"]["rows"]}
    assert rows["Against our Material Subsidiary"]["tax"] == 6 and rows["Against our Material Subsidiary"]["regulatory"] == 2
    assert rows["By our Material Subsidiary"]["criminal"] == 1200 and rows["Against the Company"]["amount_cr"] == "14"
    assert n["risks"]["count"] == 2 and n["risks"]["first"][0]["text"].startswith("Our business is significantly dependent")
    keys = {s["key"] for s in n["sentences"]}
    assert "suspension" in keys and "regulator_inspection" in keys and "default" not in keys
    assert "show_cause" not in keys and sum(1 for s in n["sentences"] if s["key"] == "regulator_inspection") == 1     # risks described in general are not events


def test_points_worked_out_from_the_band():
    pages, sections = _doc()
    n = N.read(pages, sections)
    fin = {"pat": {"values": {"FY2026": "120", "FY2025": "50"}}}
    out = N.points(n, price_high=Decimal("180"), fin=fin, fresh_cr=Decimal("750"))
    v = {x["key"]: x["text"] for x in out["valuation"]}
    assert "2.25x" in v["pb"] and "3.4x" in v["pb"]
    assert "41,666,667 of them new" in v["market_cap"] and "₹6,150 cr" in v["market_cap"] and "51.3x FY26 profit" in v["market_cap"]
    assert "10% below" in v["secondary_waca"]
    p = {x["key"]: x for x in out["points"]}
    assert p["guarantee_losses"]["level"] == "red" and "FY26" in p["guarantee_losses"]["text"]     # 150 cr paid against 120 cr profit
    assert "Sample Ventures (cost ₹10.7)" in p["seller_low_cost"]["text"] and "17x" in p["seller_low_cost"]["text"]
    assert p["subsidiary_revenue_share"]["level"] == "amber" and p["no_promoter"]["level"] == "info"
    assert p["bad_loans_faster"]["level"] == "red"           # bad loans +50% from FY26 to Sep 2026, loans +25%
    assert out["points"][0]["level"] == "red"


# TEST FIXTURE: a manufacturer's document, worded differently: '(₹ in crore)' as a page unit, 'Fiscal' columns only, ratios in their own words.
KPI_MAKER = """Key Performance Indicators
(₹ in crore, unless otherwise stated)
Particulars Fiscal 2026 Fiscal 2025 Fiscal 2024
Revenue from operations (₹ in crore) 1,250.50 1,000.25 800.10
EBITDA Margin (%) 18.20 17.10 15.00
Capacity utilisation (%) 72.5 68.0 61.0
Attrition rate (%) 31.00 29.00 25.00
Revenue from top 10 customers (% of revenue) 64.00 60.00 55.00
"""

BASIS_MAKER = """BASIS FOR ISSUE PRICE
Industry Peer Group P/E ratio
Highest 48.0
Lowest 22.0
Industry Average 33.0
Net Asset Value per Equity Share
As at March 31, 2026 145.20
There has been no issuance of Equity Shares in the last 18 months.
"""


def test_a_differently_worded_document():
    pages = ["cover", BASIS_MAKER, KPI_MAKER]
    sections = {"basis_price": {"from_page": 2, "to_page": 3}}
    n = N.read(pages, sections)
    m = n["metrics"]
    assert [v["period"] for v in m["ebitda_margin"]["values"]] == ["FY2026", "FY2025", "FY2024"]
    assert m["attrition"]["values"][0]["value"] == "31" and m["top_customers"]["values"][0]["value"] == "64"
    assert m["capacity_utilisation"]["values"][0]["value"] == "72.5"
    assert n["industry_pe"]["avg"] == "33" and n["nav"]["value"] == "145.2"
    p = {x["key"]: x for x in N.points(n, price_high=Decimal("290"))["points"]}
    assert p["attrition"]["level"] == "amber" and p["top_customers"]["level"] == "amber"
    assert "gs3_ratio" not in p


def test_waca_by_period_skips_the_span_and_names_carry_over():
    page = """CAPITAL STRUCTURE
Last 18 months preceding the date of this Red Herring Prospectus 130.00 [●]
Average cost of acquisition of Equity Shares for the Selling Shareholders
Name of the Selling Shareholder Number of Equity Shares Average cost of acquisition per Equity Share (in ₹)
The Long Named Investment Holdings
Fund Example Limited 1,00,000 25.00
Another Holder LLP 2,000,000 Nil
Example Capital Limited (formerly known as Example Capital & Housing 2,28,33,600 37.62
Finance Limited) Kariba Example Holdings II 2,00,00,279 140.56
31. Shareholding of our top ten shareholders
1. The Long Named Investment 1,00,000 23.26% [●]
"""
    n = N.read(["cover", page], {"capital_structure": {"from_page": 2, "to_page": 2}})
    assert n["waca"]["selling_waca_18m"]["value"] == "130"
    assert [x["name"] for x in n["selling_costs"]] == ["The Long Named Investment Holdings Fund Example Limited", "Another Holder LLP",
                                                     "Example Capital Limited (formerly known as Example Capital & Housing Finance Limited)",
                                                     "Kariba Example Holdings II"]
    # TEST FIXTURE: a capital table whose header says 'As of March 31,' above a line of bare years, and a footnote under the last row.
    rows = N.table_rows(["""Particulars As of September 30, As of March 31,
2026 2025 2026 2025 2024
Tier I Capital (%) 23.10% 22.87% 22.58% 24.80% 25.97%
CRAR (%)(1) 24.00% 24.12% 23.83% 26.05% 27.22%
(1) Capital adequacy ratio is computed by dividing capital by risk weighted
"""], [1])
    assert [p_.key for p_ in rows[-1].periods] == ["2026-09", "2025-09", "FY2026", "FY2025", "FY2024"] and rows[-1].label == "CRAR"


def test_a_reading_made_before_the_notes_gets_them_from_its_kept_text(test_engine, tmp_path, monkeypatch):  # noqa: F811
    from datetime import datetime, timezone

    from sqlalchemy.orm import Session

    from app.config import settings
    from app.models.ipo import IpoDocument, IpoDocumentAnalysis
    from app.research.ipo import documents as D, pdftext, service as SV, store
    monkeypatch.setattr(settings, "ipo_raw_dir", str(tmp_path))
    now = datetime(2026, 12, 14, 5, 0, tzinfo=timezone.utc)
    pages, sections = _doc()
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "NOTESFIX", "company_name": "Notes Fixture Limited", "status": "open", "price_high": "180"}, source="t", now=now)
        doc = IpoDocument(issue_id=i.id, kind="rhp", url="https://example.invalid/NOTESFIX.pdf", status="read", sha256="notesfix", pages=len(pages))
        db.add(doc)
        db.flush()
        an = IpoDocumentAnalysis(document_id=doc.id, reader_version=D.READER_VERSION, built_at=now, sections=sections, facts={}, answers={}, flags=[])
        db.add(an)
        db.commit()
        pdftext.save_text(str(tmp_path), "notesfix", pages)
        s = SV.document_summary(db, i, (doc, an), investor=True)
        inv = s["investor"]
        assert inv["version"] == N.NOTES_VERSION and inv["industry_pe"]["avg"] == "35.5" and len(inv["sellers"]) == 2
        assert any(p["key"] == "guarantee_losses" for p in inv["points"])
        db.refresh(an)
        assert an.facts["notes"]["version"] == N.NOTES_VERSION                    # kept with the reading
        assert any(f["code"] == "note_guarantee_losses" for f in an.flags) and any(f["code"] == "note_unsecured" and f["level"] == "red" for f in an.flags)   # counted among the reading's flags
        assert SV.document_summary(db, i, (doc, an))["investor"] is None          # the list view leaves them out


# TEST FIXTURE: more of a lender's document: the cover date, a results summary whose unit is on the page, a capital table, a sentence giving another tier I
# figure for the same date, an allotment at a token price in the share capital history, and the paid-for industry report.
COVER = "RED HERRING PROSPECTUS\nDated December 1, 2026\nFixture Finance Limited"
SUMMARY = """SUMMARY OF FINANCIAL INFORMATION
(₹ in million, unless otherwise stated)
Particulars For the six For the six Fiscal 2026 Fiscal 2025 Fiscal 2024
months months
period ended period ended
September September
30, 2026 30, 2025
Interest on loans 6,000.00 3,500.00 8,500.00 6,000.00 4,000.00
Impairment on financial instruments 1,300.00 200.00 1,800.00 1,500.00 900.00
"""
CAPITAL_TABLE = """Particulars As of September 30, 2026 As of March 31, 2026 As of March 31, 2025
Tier I capital ratio 23.10% 24.00% 26.00%
Total Gross Loans (on-book) as a percentage of Total AUM (in %) 58.00% 60.00% 65.00%
As of September 30, 2026, the Tier I capital ratio of our Material Subsidiary was 21.70%, against the regulatory minimum.
The industry report has been commissioned and paid for by our Company for the purposes of the Offer.
"""
HISTORY = """CAPITAL STRUCTURE
Date of allotment Number of Equity Shares Face value (₹) Issue price (₹) Nature of consideration Nature of allotment
November 22, 2026 4,300,000 5 0.01 Cash Conversion of CCPS
March 3, 2019 10,000 10 10.00 Cash Further issue
"""


def test_the_rest_of_the_lender_checks():
    pages = [COVER, "x", "x", RISKS, CAPITAL + HISTORY, BASIS, KPI_LENDER, LITIGATION, SUMMARY, CAPITAL_TABLE]
    sections = {"risk_factors": {"from_page": 4, "to_page": 4}, "capital_structure": {"from_page": 5, "to_page": 5},
                "basis_price": {"from_page": 6, "to_page": 7}, "litigation": {"from_page": 8, "to_page": 8},
                "summary_financials": {"from_page": 9, "to_page": 9}, "mdna": {"from_page": 10, "to_page": 10}}
    n = N.read(pages, sections)
    assert n["metrics"]["impairment"]["values"][0]["value"] == "130"          # ₹ million on the page, read as ₹ crore
    assert n["cheap_allotments"][0]["shares"] == 4_300_000 and n["cheap_allotments"][0]["price"] == "0.01"
    assert {f["value"] for f in n["tier1_figures"] if f["period"] == "2026-09"} == {"23.1", "21.7"}
    fin = {"pat": {"values": {"FY2026": "120", "FY2025": "50"}}}
    out = N.points(n, price_high=Decimal("180"), fin=fin, fresh_cr=Decimal("750"))
    p = {x["key"]: x for x in out["points"]}
    assert p["unsecured"]["level"] == "red" and "98%" in p["unsecured"]["text"]        # 100% less the 2% secured
    assert p["offbook"]["text"].startswith("42%")
    assert p["credit_cost"]["level"] == "red" and "5.8%" in p["credit_cost"]["text"]   # 130 cr x 2 over the average of 5,000 and 4,000 cr AUM
    assert p["tier1_mismatch"]["level"] == "amber" and "23.1%" in p["tier1_mismatch"]["text"] and "21.7%" in p["tier1_mismatch"]["text"]
    assert p["cheap_allotment"]["level"] == "red" and "₹0.01" in p["cheap_allotment"]["text"]
    assert p["paid_report"]["level"] == "info"
    flags = N.merge_flags([{"level": "red", "code": "profit_not_cash_backed", "text": "x", "page": 1}, {"level": "red", "code": "note_old", "text": "old", "page": 1}], n, out)
    codes = [f["code"] for f in flags]
    assert "profit_not_cash_backed" not in codes and "note_old" not in codes          # a lender is judged on its own figures; an earlier merge is replaced
    assert {"note_unsecured", "note_credit_cost", "note_cheap_allotment", "note_guarantee_losses", "note_bad_loans_faster"} <= set(codes)
    assert "note_paid_report" not in codes and len(codes) == len(set(codes))


def test_nim_worked_out_when_the_document_prints_none():
    n = {"metrics": {
        "interest_income": {"page": 9, "unit": "cr", "values": [{"period": "2026-09", "label": "Sep 2026", "value": "600"}, {"period": "FY2026", "label": "FY26", "value": "900"},
                                                                {"period": "FY2025", "label": "FY25", "value": "700"}]},
        "finance_costs": {"page": 4, "unit": "cr", "values": [{"period": "2026-09", "label": "Sep 2026", "value": "200"}, {"period": "FY2026", "label": "FY26", "value": "250"},
                                                              {"period": "FY2025", "label": "FY25", "value": "150"}]},
        "gross_loans": {"page": 7, "unit": "cr", "values": [{"period": "2026-09", "label": "Sep 2026", "value": "4000"}, {"period": "FY2026", "label": "FY26", "value": "3200"},
                                                            {"period": "FY2025", "label": "FY25", "value": "2000"}, {"period": "FY2024", "label": "FY24", "value": "1500"}]}}}
    p = {x["key"]: x for x in N.points(n, price_high=None)["points"]}
    assert p["nim_falling"]["level"] == "amber" and "31.4%" in p["nim_falling"]["text"] and "22.2%" in p["nim_falling"]["text"]


def _m(page: int, unit: str, label: str, **vals: str) -> dict:
    lab = {"s26": ("2026-09", "Sep 2026"), "s25": ("2025-09", "Sep 2025"), "f26": ("FY2026", "FY26"), "f25": ("FY2025", "FY25"), "f24": ("FY2024", "FY24")}
    return {"page": page, "unit": unit, "label": label, "values": [{"period": lab[k][0], "label": lab[k][1], "value": v} for k, v in vals.items()]}


def test_good_points_and_what_each_point_means():
    # TEST FIXTURE: made-up notes of a growing lender.
    n = {"metrics": {
        "aum": _m(176, "cr", "Total AUM", s26="10000", s25="6000", f26="8000", f25="5000"),
        "profit": _m(176, "cr", "Profit for the period/year", s26="220", s25="120", f26="250", f25="110"),
        "roe": _m(177, "%", "Return on Equity", s26="9.5", s25="7", f26="13"),
        "ns3_ratio": _m(176, "%", "Net stage 3 loans ratio", s26="0.34", f26="0.26"),
        "pcr": _m(177, "%", "Provision Coverage Ratio", s26="78", f26="78.5"),
        "roa": _m(176, "%", "Return on average AUM", s26="2.3", f26="4.2")},
        "industry_pe": {"avg": "36.6", "high": "73", "low": "15", "page": 173},
        "litigation": {"page": 431, "rows": [{"who": "Against the Company", "criminal": 0, "tax": 3, "regulatory": 0, "civil": 0, "amount_cr": "147.88"},
                                             {"who": "By our Material Subsidiary", "criminal": 1247, "tax": 0, "regulatory": 0, "civil": 0}]}}
    fin = {"eps_diluted": {"unit": "rupees", "page": 86, "values": {"FY2026": "8.05", "stub": "6.85"}}}
    peers = [{"name": "Our Company", "is_company": True, "pe": None}, {"name": "Peer A", "pe": "35.56"}, {"name": "Peer B", "pe": "30"}]
    out = N.points(n, price_high=Decimal("179"), fin=fin, peers=peers)
    v = {x["key"]: x["text"] for x in out["valuation"]}
    assert "22.2x" in v["issue_pe"] and "6 months to Sep 2026" in v["issue_pe"] and "13.1x" in v["issue_pe"]   # 6.85 x 12 / 6 = 13.70; 179 / 13.70
    p = {x["key"]: x for x in out["points"]}
    assert p["pe_vs_peers"]["level"] == "good" and "median 32.8x" in p["pe_vs_peers"]["text"]
    assert p["book_growth"]["level"] == "good" and "66.67%" in p["book_growth"]["text"]
    assert p["profit_growth"]["level"] == "good" and "+127.27%" in p["profit_growth"]["text"] and "+83.33%" in p["profit_growth"]["text"]
    assert p["roe"]["level"] == "good" and "19%" in p["roe"]["text"]                     # 9.5% for six months, made a year's worth
    assert p["asset_quality"]["level"] == "good" and p["roa"]["level"] == "good" and p["litigation_clean"]["level"] == "good"
    assert all(x["means"] for x in out["points"] if x["level"] in {"red", "amber", "good"})
    flags = N.merge_flags([{"level": "good", "code": "high_roe", "text": "x", "page": 1}, {"level": "red", "code": "loss_latest_year", "text": "y", "page": 1}],
                          n, out)
    codes = {f["code"] for f in flags}
    assert "note_roe" not in codes and {"note_pe_vs_peers", "note_book_growth", "note_asset_quality", "note_litigation_clean"} <= codes
    assert all(f.get("means") for f in flags)                                             # the reading's own flags get what they mean too


def test_part_year_eps_out_of_line_is_not_annualised():
    n = {"metrics": {"roe": _m(1, "%", "RoE", s26="9", f26="13")}}
    fin = {"eps_diluted": {"unit": "rupees", "values": {"FY2026": "8", "stub": "31"}}}       # a date read as a figure
    v = {x["key"]: x["text"] for x in N.points(n, price_high=Decimal("100"), fin=fin)["valuation"]}
    assert "12.5x" in v["issue_pe"] and "months to" not in v["issue_pe"]
