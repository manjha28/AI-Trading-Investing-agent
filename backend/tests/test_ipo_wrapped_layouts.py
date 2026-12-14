"""The IPO reader on a layout it was not first written for: wrapped table headers ("ended June / 30, 2026"), a fresh-issue-only offer, a litigation summary
whose names wrap over lines, borrowings split between non-current and current liabilities, and profit lifted by a tax credit. Fixture text is in
ipo_fixtures_wrapped.py (TEST FIXTURES)."""
from decimal import Decimal

import pytest

from app.research.ipo import ai as AI, documents as D, notes as N
from app.services import ai_analyst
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


def _ai_ready(monkeypatch):
    """Minimal settings so AI.available() is True, with pacing out of the way (last call "long ago") unless a test overrides it."""
    from app.config import settings
    monkeypatch.setattr(settings, "ai_enabled", True)
    monkeypatch.setattr(settings, "ipo_ai_reader_enabled", True)
    monkeypatch.setattr(settings, "gemini_api_key", type("S", (), {"get_secret_value": lambda self: "k"})())
    monkeypatch.setattr(settings, "gemini_model", "test-model")
    monkeypatch.setattr(settings, "ipo_ai_min_interval_seconds", 0.0)
    monkeypatch.setattr(settings, "modelscope_api_key", None)
    monkeypatch.setattr(settings, "ipo_ai_order", "gemini,modelscope")
    monkeypatch.setattr(ai_analyst, "configured_model", lambda: "test-model")
    AI.reset_used()
    monkeypatch.setattr(AI, "_last_call_at", -1e9)


def test_calls_are_paced_at_least_the_configured_gap_apart(monkeypatch):
    from app.config import settings
    _ai_ready(monkeypatch)
    monkeypatch.setattr(settings, "ipo_ai_min_interval_seconds", 5.0)
    clock, sleeps = [0.0], []
    monkeypatch.setattr(AI.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(AI, "_sleep", sleeps.append)
    monkeypatch.setattr(ai_analyst, "_call_gemini", lambda *_a: {"candidates": []})
    AI.call({})                                            # first call: nothing to wait for yet
    assert sleeps == []
    AI.call({})                                            # second call starts at the same instant: must wait out the gap
    assert sleeps == [5.0]


def test_a_rate_limit_is_retried_with_backoff_then_succeeds(monkeypatch):
    from app.services.ai_analyst import AiAnalysisError
    _ai_ready(monkeypatch)
    sleeps, calls = [], []
    monkeypatch.setattr(AI, "_sleep", sleeps.append)
    outcomes = [AiAnalysisError("ai_rate_limited", "quota", 429), {"candidates": []}]

    def fake(*_a):
        calls.append(1)
        item = outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    monkeypatch.setattr(ai_analyst, "_call_gemini", fake)
    AI.call({})
    assert len(calls) == 2 and len(sleeps) == 1 and 10.0 <= sleeps[0] <= 13.0
    assert AI.used_label() == "gemini:test-model"


def test_a_persistent_rate_limit_gives_up_after_bounded_retries(monkeypatch):
    from app.services.ai_analyst import AiAnalysisError
    _ai_ready(monkeypatch)
    calls = []
    monkeypatch.setattr(AI, "_sleep", lambda _s: None)
    monkeypatch.setattr(ai_analyst, "_call_gemini", lambda *_a: calls.append(1) or (_ for _ in ()).throw(AiAnalysisError("ai_rate_limited", "quota", 429)))
    with pytest.raises(AI.AiUnavailable):
        AI.call({})
    assert len(calls) == len(AI._RATE_LIMIT_BACKOFF_S) + 1


def test_a_non_retryable_error_is_raised_immediately(monkeypatch):
    from app.services.ai_analyst import AiAnalysisError
    _ai_ready(monkeypatch)
    calls = []
    monkeypatch.setattr(AI, "_sleep", lambda _s: pytest.fail("must not back off"))
    monkeypatch.setattr(ai_analyst, "_call_gemini", lambda *_a: calls.append(1) or (_ for _ in ()).throw(AiAnalysisError("ai_invalid_response", "m", 502)))
    with pytest.raises(AI.AiUnavailable):
        AI.call({})
    assert len(calls) == 1


def test_modelscope_answers_when_gemini_still_fails(monkeypatch):
    from app.config import settings
    from app.services.ai_analyst import AiAnalysisError
    _ai_ready(monkeypatch)
    monkeypatch.setattr(settings, "modelscope_api_key", type("S", (), {"get_secret_value": lambda self: "m"})())
    monkeypatch.setattr(settings, "modelscope_model", "Qwen/Test-Instruct")
    monkeypatch.setattr(AI, "_sleep", lambda _s: None)
    monkeypatch.setattr(ai_analyst, "_call_gemini", lambda *_a: (_ for _ in ()).throw(AiAnalysisError("ai_rate_limited", "quota", 429)))
    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": '```json\n{"x": 1}\n```'}, "finish_reason": "stop"}]}

    def post(url, json, headers, **_k):
        sent.update(url=url, body=json, auth=headers["Authorization"])
        return Resp()
    monkeypatch.setattr(AI.httpx, "post", post)
    payload = {"systemInstruction": {"parts": [{"text": "Read."}]}, "contents": [{"parts": [{"text": "page 3 text"}]}],
               "generationConfig": {"temperature": 0, "responseSchema": {"type": "OBJECT", "properties": {"x": {"type": "NUMBER", "nullable": True}}}}}
    body = AI.call(payload)
    assert body["candidates"][0]["content"]["parts"][0]["text"] == '{"x": 1}'
    assert body["candidates"][0]["finishReason"] == "STOP"
    assert sent["url"].endswith("/chat/completions") and sent["auth"] == "Bearer m"
    system = sent["body"]["messages"][0]["content"]
    assert "JSON schema" in system and '"type":["number","null"]' in system and "enable_thinking" not in sent["body"]
    assert sent["body"]["messages"][1]["content"] == "page 3 text"
    assert AI.used_label() == "modelscope:Qwen/Test-Instruct"


def test_no_provider_is_asked_when_none_is_set_up(monkeypatch):
    from app.config import settings
    _ai_ready(monkeypatch)
    monkeypatch.setattr(settings, "gemini_api_key", None)
    assert AI.providers() == [] and not AI.available()
    with pytest.raises(AI.AiUnavailable):
        AI.call({})


def test_a_part_year_named_first_but_dated_last_is_the_first_column():
    lines = W.PART_YEAR_LABEL_FIRST.splitlines()
    i = next(k for k, line in enumerate(lines) if "Revenue from Operations" in line)
    assert D._header_periods(lines[:i], 4) == ["stub", "FY2026", "FY2025", "FY2024"]


def test_eps_far_below_the_header_of_a_long_statement_is_read():
    rows = D._page_rows([W.LONG_STATEMENT], 1, D.page_unit(W.LONG_STATEMENT))
    assert rows["eps_diluted"]["values"] == {"stub": "2.26", "FY2026": "7.39", "FY2025": "3.35", "FY2024": "1.5"}
    assert rows["pat"]["values"]["FY2026"] == "49.923"


def test_year_end_dates_wrapped_out_of_order_are_read_newest_first():
    rows = D._page_rows([W.JUMBLED_YEARS], 1, D.page_unit(W.JUMBLED_YEARS))
    assert rows["ebitda"]["values"] == {"stub": "19.933", "FY2026": "55.295", "FY2025": "28.379", "FY2024": "15.339"}
    assert rows["revenue"]["values"]["FY2026"] == "816.985"


def test_an_associates_own_page_is_not_read_as_the_issuers_figures():
    assert D._is_other_entity_page(W.ASSOCIATE_PAGE, "Gujarat Victory Forgings Limited")
    own = "The restated financial information of our Company. The capital structure of the Offer. The registered office of the Company is in Vadodara."
    assert not D._is_other_entity_page(own, "Gujarat Victory Forgings Limited")
