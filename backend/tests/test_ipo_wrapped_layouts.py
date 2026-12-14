"""The IPO reader on a layout it was not first written for: wrapped table headers ("ended June / 30, 2026"), a fresh-issue-only offer, a litigation summary
whose names wrap over lines, borrowings split between non-current and current liabilities, and profit lifted by a tax credit. Fixture text is in
ipo_fixtures_wrapped.py (TEST FIXTURES)."""
from decimal import Decimal

from app.research.ipo import ai as AI, documents as D, notes as N
from tests import ipo_fixtures_wrapped as W

PAGES = [W.COVER, W.COVER_2, W.PLEDGE, W.LITIGATION, W.KPI, W.BALANCE_SHEET, W.PROFIT_LOSS, W.EPS]
SECTIONS = {"risk_factors": {"from_page": 3, "to_page": 4}, "basis_price": {"from_page": 5, "to_page": 5}, "summary_financials": {"from_page": 6, "to_page": 8}}
PERIODS = ["2026-06", "2025-06", "FY2026", "FY2025", "FY2024"]


def test_wrapped_headers_give_each_column_its_own_period():
    rows = N.table_rows(PAGES, [5, 6, 7, 8])
    assert rows and all([p.key for p in r.periods] == PERIODS for r in rows)
    pat = next(r for r in rows if r.page == 7 and r.label.lower().startswith("restated profit/(loss) for the"))
    assert [str(v) for v in pat.values][2] == "9941.84"


def test_a_fresh_issue_only_offer_is_known_as_such():
    got = D.offer_amounts(PAGES, SECTIONS)
    assert got["fresh_issue_cr"]["value"] == "3350" and got["fresh_only"]["value"] is True
    with_sale = [W.COVER_2.replace("BY\nWAY OF A FRESH ISSUE", "COMPRISING AN OFFER FOR SALE OF UP TO 1,000,000 EQUITY SHARES AND A FRESH ISSUE")]
    assert "fresh_only" not in D.offer_amounts(with_sale, {})


def test_litigation_rows_keep_their_names_columns_and_amounts():
    lit = N._litigation(PAGES, SECTIONS)
    rows = {r["who"]: r for r in lit["rows"]}
    assert len(lit["rows"]) == 12 and "Against our Subsidiaries" in rows and "By our SMPs" in rows
    against = rows["Against our Company"]
    assert (against["civil"], against["criminal"], against["regulatory"], against["tax"]) == (1, 5, 2, 32)
    assert rows["Against our Subsidiaries"]["amount_cr"] == "3877.013" and rows["By our Directors"]["amount_cr"] is None


def test_restated_rows_net_worth_eps_and_both_kinds_of_borrowings():
    fin = D.restated_lines(PAGES, SECTIONS)
    assert fin["net_worth"]["values"]["FY2026"] == "6876.989"
    assert fin["eps_diluted"]["values"]["FY2026"] == "0.63"
    assert fin["borrowings"]["values"]["FY2026"] == "7809.556"                  # 76,410.48 non-current + 1,685.08 current, in ₹ million
    assert fin["pbt_core"]["values"]["FY2025"] == "-333.653" and fin["tax_total"]["values"]["FY2026"] == "-595.251"


def test_profit_from_a_tax_credit_and_earlier_core_losses_are_flagged():
    facts = {"financials": D.restated_lines(PAGES, SECTIONS), "offer": D.offer_amounts(PAGES, SECTIONS)}
    der = D.derived(facts, price_high=Decimal(13))
    assert der["issue_pe"] == 20.6 and der["debt_to_net_worth"] == 1.14 and der["ofs_share_pct"] == 0.0
    assert der["core_loss_years"] == ["FY2024", "FY2025"] and der["tax_credit_share_pct"] == 59.9
    facts["derived"] = der
    codes = {f["code"]: f["level"] for f in D.flags(facts, {})}
    assert codes["profit_from_tax_credit"] == "red" and codes["core_loss_earlier"] == "amber" and "growth_profitable" not in codes


def test_pledge_investigation_and_share_claim_sentences():
    found = [(s["key"], s["level"]) for s in N._sentences(PAGES, [3, 4])]
    assert found.count(("pledge", "red")) == 1 and ("investigation", "amber") in found and ("share_claim", "amber") in found
    clean = ["None of the shares held by our Promoters are pledged or otherwise encumbered."]
    assert not [s for s in N._sentences(clean, [1]) if s["key"] == "pledge"]


def test_zai_requests_and_answers_take_the_gemini_shape(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "zai_model", "glm-test")
    payload = {"systemInstruction": {"parts": [{"text": "Read the section."}]}, "contents": [{"role": "user", "parts": [{"text": "Section text"}]}],
               "generationConfig": {"responseSchema": {"type": "OBJECT", "properties": {"page": {"type": "INTEGER", "nullable": True}}}, "maxOutputTokens": 2048,
                                    "temperature": 0.0}}
    req = AI.zai_request(payload)
    assert req["model"] == "glm-test" and req["max_tokens"] == 2048 and req["response_format"] == {"type": "json_object"}
    assert req["messages"][0]["role"] == "system" and '"page":{"type":["INTEGER","null"]}' in req["messages"][0]["content"]
    assert req["messages"][1]["content"] == "Section text"
    body = AI.zai_answer({"choices": [{"message": {"content": '```json\n{"answers": []}\n```'}, "finish_reason": "stop"}]})
    assert body["candidates"][0]["content"]["parts"][0]["text"] == '{"answers": []}'


def test_the_next_ai_reader_answers_when_the_first_ones_quota_is_gone(monkeypatch):
    from app.config import settings
    from app.services.ai_analyst import AiAnalysisError
    monkeypatch.setattr(AI, "providers", lambda: ["gemini", "zai"])
    monkeypatch.setattr(AI, "_cooled", {})
    monkeypatch.setattr(settings, "zai_model", "glm-test")
    calls = []

    def gemini(_p):
        calls.append("gemini")
        raise AiAnalysisError("ai_rate_limited", "quota", 429)
    monkeypatch.setattr(AI, "_call_gemini", gemini)
    monkeypatch.setattr(AI, "_call_zai", lambda _p: calls.append("zai") or {"candidates": []})
    AI.reset_used()
    AI.call({})
    AI.call({})
    assert calls == ["gemini", "zai", "zai"]                                     # Gemini rests for an hour after its quota runs out
    assert AI.used_label() == "zai:glm-test"
