"""Reading an offer document (DRHP, RHP or prospectus) by code.

1. The SEBI chapter headings (Risk Factors, Objects of the Offer, Restated Financial Information ...) split the text into sections, with page ranges.
2. Numbers are read by rule from the document's own lines: the offer's fresh issue and offer for sale, and the restated summary lines (revenue, profit, net worth,
   borrowings, diluted EPS) with the period each column belongs to. A line whose numbers cannot be matched one to one with its periods is left unread.
3. Flags (red, amber, good) are computed here from those numbers and from the reader's verified answers (see reader.py). Nothing is scored by the AI.

Every fact carries the page it was read from."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from app.research.ipo import parse as P

READER_VERSION = "ipo-reader-0.1.0"

CHAPTERS: dict[str, tuple[str, ...]] = {
    "offer_summary": ("OFFER DOCUMENT SUMMARY", "SUMMARY OF THE OFFER DOCUMENT", "SUMMARY OF THE DRAFT RED HERRING PROSPECTUS", "SUMMARY OF THE RED HERRING PROSPECTUS",
                      "SUMMARY OF THE DRAFT OFFER DOCUMENT", "SUMMARY OF THE PROSPECTUS"),
    "risk_factors": ("RISK FACTORS",),
    "the_offer": ("THE OFFER", "THE ISSUE"),
    "summary_financials": ("SUMMARY FINANCIAL INFORMATION", "SUMMARY OF FINANCIAL INFORMATION", "SUMMARY OF RESTATED FINANCIAL INFORMATION"),
    "capital_structure": ("CAPITAL STRUCTURE",),
    "objects": ("OBJECTS OF THE OFFER", "OBJECTS OF THE ISSUE"),
    "basis_price": ("BASIS FOR OFFER PRICE", "BASIS FOR ISSUE PRICE", "BASIS FOR THE OFFER PRICE", "BASIS FOR THE ISSUE PRICE"),
    "industry": ("INDUSTRY OVERVIEW",),
    "business": ("OUR BUSINESS",),
    "management": ("OUR MANAGEMENT",),
    "promoters": ("OUR PROMOTERS AND PROMOTER GROUP", "OUR PROMOTER AND PROMOTER GROUP", "OUR PROMOTERS"),
    "financials": ("RESTATED FINANCIAL INFORMATION", "RESTATED CONSOLIDATED FINANCIAL INFORMATION", "FINANCIAL INFORMATION", "FINANCIAL STATEMENTS"),
    "related_party": ("RELATED PARTY TRANSACTIONS", "SUMMARY OF RELATED PARTY TRANSACTIONS"),
    "mdna": ("MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION AND RESULTS OF OPERATIONS", "MANAGEMENT’S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION AND RESULTS OF OPERATIONS"),
    "indebtedness": ("FINANCIAL INDEBTEDNESS",),
    "litigation": ("OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS", "OUTSTANDING LITIGATION AND OTHER MATERIAL DEVELOPMENTS"),
    "offer_structure": ("OFFER STRUCTURE", "ISSUE STRUCTURE"),
}


def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", line.replace("’", "'").replace("–", "-")).strip().upper()


def _heading_hits(text: str) -> set[str]:
    hits = set()
    for line in text.splitlines()[:12]:          # a chapter heading is at the top of its first page
        n = _norm(line)
        for key, titles in CHAPTERS.items():
            for t in titles:
                tn = _norm(t)
                if n == tn or (n.startswith(tn) and len(n) <= len(tn) + 4):
                    hits.add(key)
    return hits


def split_sections(pages: list[str]) -> dict[str, dict[str, int]]:
    """section -> {'from_page', 'to_page'} (1-based, inclusive). Pages listing several headings (the table of contents) are skipped. A chapter not found is absent."""
    starts: dict[str, int] = {}
    for pno, text in enumerate(pages, start=1):
        upper_all = sum(1 for line in text.splitlines() for t in ("RISK FACTORS", "OBJECTS OF THE", "CAPITAL STRUCTURE", "OUR BUSINESS", "OUR MANAGEMENT") if t in _norm(line))
        if upper_all >= 4:
            continue                              # table of contents
        for key in _heading_hits(text):
            starts.setdefault(key, pno)
    ordered = sorted(starts.items(), key=lambda kv: kv[1])
    out: dict[str, dict[str, int]] = {}
    for i, (key, start) in enumerate(ordered):
        end = len(pages)
        for _k, nxt in ordered[i + 1:]:
            if nxt > start:
                end = nxt - 1
                break
        out[key] = {"from_page": start, "to_page": end}
    return out


def section_text(pages: list[str], sections: dict[str, dict[str, int]], key: str, *, max_chars: int | None = None) -> str:
    rng = sections.get(key)
    if not rng:
        return ""
    parts = [f"[page {p}]\n{pages[p - 1]}" for p in range(rng["from_page"], rng["to_page"] + 1)]
    text = "\n".join(parts)
    return text[:max_chars] if max_chars else text


# --- numbers by rule ---------------------------------------------------------------------------------------------------

_UNIT = {"crore": Decimal(1), "crores": Decimal(1), "cr": Decimal(1), "million": Decimal("0.1"), "mn": Decimal("0.1"), "lakh": Decimal("0.01"), "lakhs": Decimal("0.01"),
         "billion": Decimal(100), "bn": Decimal(100)}


def to_crore(value: Decimal, unit: str) -> Decimal | None:
    f = _UNIT.get(unit.lower().rstrip("."))
    return None if f is None else value * f


def page_unit(text: str) -> str | None:
    """The unit a page's table states: '(₹ in million)', 'in ₹ lakhs', 'Rs. in crore' ... None when the page does not say (its numbers are then not converted)."""
    m = re.search(r"(?:₹|rs\.?|inr)\s*(?:in\s+)?(million|crores?|lakhs?|billion)|in\s+(?:₹|rs\.?|inr)\s*(million|crores?|lakhs?|billion)", text, flags=re.I)
    if not m:
        return None
    return (m.group(1) or m.group(2)).lower()


def offer_amounts(pages: list[str], sections: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Fresh issue amount (Rs crore) and offer-for-sale share count, from the offer summary or The Offer chapter. [●] (not yet fixed) stays unknown."""
    out: dict[str, Any] = {}
    keys = [k for k in ("the_offer", "offer_summary") if k in sections] or []
    pages_to_read = [(p, pages[p - 1]) for k in keys for p in range(sections[k]["from_page"], min(sections[k]["to_page"], sections[k]["from_page"] + 6) + 1)]
    if not pages_to_read:
        pages_to_read = list(enumerate(pages[:12], start=1))
    for pno, text in pages_to_read:
        flat = re.sub(r"\s+", " ", text)
        if "fresh_issue_cr" not in out:
            m = re.search(r"fresh issue[^.]{0,250}?aggregating (?:up to |upto )?(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(million|crores?|lakhs?|billion)", flat, flags=re.I)
            if m:
                v = P.parse_decimal(m.group(1))
                cr = to_crore(v, m.group(2)) if v is not None else None
                if cr is not None:
                    out["fresh_issue_cr"] = {"value": format(cr.normalize(), "f"), "page": pno, "text": m.group(0)[:200]}
        if "ofs_shares" not in out:
            m = re.search(r"offer for sale of (?:up to |upto )?([\d,]{4,}) equity shares", flat, flags=re.I)
            if m:
                n = P.parse_int(m.group(1))
                if n is not None:
                    out["ofs_shares"] = {"value": n, "page": pno, "text": m.group(0)[:200]}
        if "fresh_issue_cr" not in out and re.search(r"fresh issue[^.]{0,250}?aggregating (?:up to |upto )?(?:₹|rs\.?)\s*\[●\]", flat, flags=re.I):
            out["fresh_issue_cr"] = {"value": None, "page": pno, "text": "Not fixed yet in this document ([●])"}
        if re.search(r"(comprising|consists?) (solely|only|entirely) of an? offer for sale|the offer is (an|only an) offer for sale", flat, flags=re.I):
            out["ofs_only"] = {"value": True, "page": pno}
    return out


_ROW_LABELS: dict[str, tuple[str, ...]] = {
    "revenue": (r"revenue from operations",),
    "total_income": (r"total income",),
    "pat": (r"restated (?:consolidated )?profit (?:/ ?\(loss\) )?(?:after tax )?for the (?:year|period)", r"profit (?:/ ?\(loss\) )?after tax", r"net profit (?:/ ?\(loss\) )?for the (?:year|period)",
            r"profit (?:/ ?\(loss\) )?for the (?:year|period)"),
    "net_worth": (r"net worth",),
    "borrowings": (r"total borrowings",),
    "ebitda": (r"ebitda",),
    "eps_diluted": (r"diluted (?:eps|earnings per (?:equity )?share)", r"earnings per (?:equity )?share[^\n]{0,30}diluted"),
}
_PERIOD = re.compile(r"(?:(?:march|mar\.?)\s+31,?\s*|31(?:st)?\s+march,?\s*|fiscal\s*|fy\s*)(\d{4})|(\d+|six|nine|three)\s+months?\s+(?:period\s+)?ended", re.I)
_VALUE = re.compile(r"\(?-?\d[\d,]*\.\d+\)?|\(?-?\d{1,3}(?:,\d{2,3})+\)?|\(?-?\d+\)?")


def _num(token: str) -> Decimal | None:
    neg = token.startswith("(") and token.endswith(")") or token.startswith("-")
    d = P.parse_decimal(token.strip("()").lstrip("-"))
    if d is None:
        return None
    return -d if neg else d


def _periods(text_before: str) -> list[str]:
    """The period columns of the nearest header line above a row: 'FY2025' for a year ended 31 March, 'stub' for a part-year. Empty when none is found."""
    for line in reversed(text_before.splitlines()[-25:]):
        found = []
        for m in _PERIOD.finditer(line):
            found.append(f"FY{m.group(1)}" if m.group(1) else "stub")
        if len(found) >= 2:
            return found
    return []


def restated_lines(pages: list[str], sections: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Summary restated numbers, each {'values': {period: str}, 'unit', 'page'} in Rs crore (EPS in rupees). Read from the summary-financials or offer-summary pages."""
    cand: list[int] = []
    for k in ("summary_financials", "offer_summary"):
        if k in sections:
            cand += list(range(sections[k]["from_page"], min(sections[k]["to_page"], sections[k]["from_page"] + 12) + 1))
    if not cand:
        cand = list(range(1, min(len(pages), 40) + 1))
    out: dict[str, Any] = {}
    for pno in cand:
        text = pages[pno - 1]
        unit = page_unit(text)
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            low = line.lower()
            for key, pats in _ROW_LABELS.items():
                if key in out:
                    continue
                for pat in pats:
                    m = re.search(pat, low)
                    if not m:
                        continue
                    tail = line[m.end():]
                    vals = [v for v in (_num(t) for t in _VALUE.findall(tail)) if v is not None]
                    periods = _periods("\n".join(lines[:idx]))
                    if not vals or not periods or len(vals) != len(periods):
                        continue
                    if key != "eps_diluted":
                        if unit is None:
                            continue
                        vals = [to_crore(v, unit) for v in vals]       # type: ignore[misc]
                        if any(v is None for v in vals):
                            continue
                    out[key] = {"values": {p: format(v.normalize(), "f") for p, v in zip(periods, vals)}, "unit": "rupees" if key == "eps_diluted" else "crore",
                                "source_unit": unit, "page": pno}
                    break
    return out


def _fy(values: dict[str, str]) -> list[tuple[int, Decimal]]:
    """Full financial years only, oldest first."""
    out = [(int(k[2:]), Decimal(v)) for k, v in values.items() if k.startswith("FY")]
    return sorted(out)


def derived(facts: dict[str, Any], *, price_high: Decimal | None) -> dict[str, Any]:
    """Ratios computed from the facts read above. Each needs every input; otherwise it is absent."""
    out: dict[str, Any] = {}
    fin = facts.get("financials") or {}
    rev = _fy(fin.get("revenue", {}).get("values", {})) if fin.get("revenue") else []
    pat = _fy(fin.get("pat", {}).get("values", {})) if fin.get("pat") else []
    if len(rev) >= 2 and rev[0][1] > 0 and rev[-1][0] > rev[0][0]:
        years = rev[-1][0] - rev[0][0]
        out["revenue_cagr_pct"] = round((float(rev[-1][1] / rev[0][1]) ** (1 / years) - 1) * 100, 1)
        out["revenue_cagr_years"] = f"FY{rev[0][0]}-FY{rev[-1][0]}"
    if len(rev) >= 2:
        out["revenue_fell_last_year"] = bool(rev[-1][1] < rev[-2][1])
    if pat:
        out["latest_pat_cr"] = format(pat[-1][1].normalize(), "f")
        out["loss_in_any_year"] = any(v < 0 for _, v in pat)
        out["loss_latest_year"] = bool(pat[-1][1] < 0)
        if rev and rev[-1][0] == pat[-1][0] and rev[-1][1] > 0:
            out["pat_margin_pct"] = round(float(pat[-1][1] / rev[-1][1]) * 100, 1)
    nw = _fy(fin.get("net_worth", {}).get("values", {})) if fin.get("net_worth") else []
    debt = _fy(fin.get("borrowings", {}).get("values", {})) if fin.get("borrowings") else []
    if nw and debt and nw[-1][0] == debt[-1][0] and nw[-1][1] > 0:
        out["debt_to_net_worth"] = round(float(debt[-1][1] / nw[-1][1]), 2)
    if nw and pat and nw[-1][0] == pat[-1][0] and nw[-1][1] > 0:
        out["roe_pct"] = round(float(pat[-1][1] / nw[-1][1]) * 100, 1)
    eps = _fy(fin.get("eps_diluted", {}).get("values", {})) if fin.get("eps_diluted") else []
    if eps and price_high is not None and eps[-1][1] > 0:
        out["issue_pe"] = round(float(price_high / eps[-1][1]), 1)
        out["issue_pe_basis"] = f"upper band / diluted EPS FY{eps[-1][0]}"
    offer = facts.get("offer") or {}
    if offer.get("ofs_only", {}).get("value"):
        out["ofs_share_pct"] = 100.0
    return out


def read(pages: list[str], *, price_high: Decimal | None = None) -> dict[str, Any]:
    """Sections and code-read facts of one document."""
    sections = split_sections(pages)
    facts: dict[str, Any] = {"offer": offer_amounts(pages, sections), "financials": restated_lines(pages, sections)}
    facts["derived"] = derived(facts, price_high=price_high)
    return {"sections": sections, "facts": facts, "pages": len(pages)}


def flags(facts: dict[str, Any], answers: dict[str, Any], *, issue: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Red, amber and good findings, each with its reason and page. Only from code-read facts and from reader answers whose quote was found on its page."""
    out: list[dict[str, Any]] = []
    d = facts.get("derived") or {}
    fin = facts.get("financials") or {}

    def add(level: str, code: str, text: str, page: int | None) -> None:
        out.append({"level": level, "code": code, "text": text, "page": page})
    pat_page = (fin.get("pat") or {}).get("page")
    if d.get("loss_latest_year"):
        add("red", "loss_latest_year", "Loss in the latest full year (restated).", pat_page)
    elif d.get("loss_in_any_year"):
        add("amber", "loss_earlier_year", "A loss in one of the earlier years shown (restated).", pat_page)
    if d.get("revenue_fell_last_year"):
        add("amber", "revenue_fell", "Revenue fell in the latest full year.", (fin.get("revenue") or {}).get("page"))
    dnw = d.get("debt_to_net_worth")
    if dnw is not None:
        if dnw > 2:
            add("red", "high_debt", f"Borrowings are {dnw} times net worth.", (fin.get("borrowings") or {}).get("page"))
        elif dnw < 0.1:
            add("good", "low_debt", "Almost no borrowings against net worth.", (fin.get("borrowings") or {}).get("page"))
    cagr = d.get("revenue_cagr_pct")
    if cagr is not None and cagr >= 20 and d.get("loss_in_any_year") is False:
        add("good", "growth_profitable", f"Revenue grew {cagr}% a year ({d.get('revenue_cagr_years')}) with a profit in every year shown.", (fin.get("revenue") or {}).get("page"))
    roe = d.get("roe_pct")
    if roe is not None and roe >= 20:
        add("good", "high_roe", f"Return on net worth {roe}% in the latest year.", pat_page)
    offer = facts.get("offer") or {}
    if (offer.get("ofs_only") or {}).get("value"):
        add("amber", "ofs_only", "The whole offer is existing shareholders selling; the company gets no new money.", offer["ofs_only"].get("page"))
    if issue:
        ofs_share = issue.get("ofs_share_pct")
        if ofs_share is not None and ofs_share >= 70 and not (offer.get("ofs_only") or {}).get("value"):
            add("amber", "mostly_ofs", f"{round(ofs_share)}% of the offer is existing shareholders selling.", None)
    for qid, rule in QUESTION_FLAGS.items():
        a = answers.get(qid)
        if not a or not a.get("verified") or a.get("answer") != rule["when"]:
            continue
        add(rule["level"], qid, rule["text"], a.get("page"))
    order = {"red": 0, "amber": 1, "good": 2}
    return sorted(out, key=lambda f: order[f["level"]])


QUESTION_FLAGS: dict[str, dict[str, str]] = {
    "negative_operating_cash_flow": {"when": "yes", "level": "red", "text": "Negative cash flow from operations in a period shown."},
    "auditor_remarks": {"when": "yes", "level": "red", "text": "The auditors' report carries a qualification, adverse remark or emphasis of matter."},
    "criminal_or_regulatory_against_promoters": {"when": "yes", "level": "red", "text": "Criminal or regulatory proceedings against the company, its promoters or directors."},
    "customer_concentration": {"when": "yes", "level": "amber", "text": "A few customers bring in a large share of revenue."},
    "promoter_pledge": {"when": "yes", "level": "amber", "text": "Promoter shares are pledged or encumbered."},
    "related_party_large": {"when": "yes", "level": "amber", "text": "Related-party transactions are a large part of revenue or costs."},
    "recent_allotment_below_price": {"when": "yes", "level": "amber", "text": "Shares were issued or bought in the last year well below the offer price."},
    "loan_repayment_main_object": {"when": "yes", "level": "amber", "text": "Repaying loans is a main use of the new money."},
    "supplier_concentration": {"when": "yes", "level": "amber", "text": "A few suppliers provide most of the raw material or services."},
    "pending_approvals": {"when": "yes", "level": "amber", "text": "Material licences or approvals are still pending."},
    "promoter_experience": {"when": "yes", "level": "good", "text": "Promoters have long experience running this business."},
    "order_book_disclosed": {"when": "yes", "level": "good", "text": "An order book or contracted revenue is disclosed."},
}


def compare(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """What changed from the draft to the red herring document: code-read facts and verified answers that differ."""
    changes: list[dict[str, Any]] = []
    of, nf = old.get("facts") or {}, new.get("facts") or {}
    for group in ("offer", "financials"):
        for key in sorted(set((of.get(group) or {}).keys()) | set((nf.get(group) or {}).keys())):
            a, b = (of.get(group) or {}).get(key), (nf.get(group) or {}).get(key)
            va = a.get("values", a.get("value")) if isinstance(a, dict) else a
            vb = b.get("values", b.get("value")) if isinstance(b, dict) else b
            if va != vb:
                changes.append({"what": f"{group}.{key}", "draft": va, "red_herring": vb, "page": b.get("page") if isinstance(b, dict) else None})
    oa, na = old.get("answers") or {}, new.get("answers") or {}
    for qid in sorted(set(oa) | set(na)):
        a, b = (oa.get(qid) or {}), (na.get(qid) or {})
        if a.get("verified") and b.get("verified") and a.get("answer") != b.get("answer"):
            changes.append({"what": qid, "draft": a.get("answer"), "red_herring": b.get("answer"), "page": b.get("page")})
    return changes
