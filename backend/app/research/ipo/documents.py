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

READER_VERSION = "ipo-reader-0.8"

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
    "other_financial": ("OTHER FINANCIAL INFORMATION",),
    "litigation": ("OUTSTANDING LITIGATION AND MATERIAL DEVELOPMENTS", "OUTSTANDING LITIGATION AND OTHER MATERIAL DEVELOPMENTS"),
    "offer_structure": ("OFFER STRUCTURE", "ISSUE STRUCTURE"),
}


def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", line.replace("’", "'").replace("–", "-")).strip().upper()


_SECTION_PREFIX = re.compile(r"^SECTION\s*[IVXL0-9]+\s*[:.\-]?\s*")


def _undouble(s: str) -> str:
    """'RRIISSKK' -> 'RISK': some offer documents fake bold type by printing each letter twice, and the text comes out doubled."""
    if len(s) >= 6 and len(s) % 2 == 0 and all(s[i] == s[i + 1] for i in range(0, len(s), 2)):
        return s[::2]
    return s


def _hkey(line: str) -> str:
    """A heading reduced to its letters: 'SECTION II: RISK FACTORS', 'R ISK F ACTORS' (small capitals) and 'RRIISSKK FFAACCTTOORRSS' all give 'RISKFACTORS'."""
    n = _SECTION_PREFIX.sub("", _norm(line))
    n = re.sub(r"\s*\d{1,4}\s*$", "", n)                # a page number after the heading
    letters = _undouble(re.sub(r"[^A-Z']", "", n))
    return _SECTION_PREFIX.sub("", letters) if letters.startswith("SECTION") else letters


_TITLE_KEYS: dict[str, tuple[str, ...]] = {key: tuple(_hkey(t) for t in titles) for key, titles in CHAPTERS.items()}


def _toc_like(text: str) -> bool:
    """A table of contents: lines that start with four or more different chapter titles. Body text that only mentions chapters ("see Our Business") does not count."""
    found = set()
    for line in text.splitlines():
        k = _hkey(line)
        for key, titles in _TITLE_KEYS.items():
            if any(t and k.startswith(t) for t in titles):
                found.add(key)
    return len(found) >= 4


def _heading_hits(text: str, *, top: int = 12) -> set[str]:
    """Chapters whose title is a line of its own among the first ``top`` non-empty lines of the page."""
    hits = set()
    lines = [ln for ln in text.splitlines() if ln.strip()][:top]
    for line in lines:
        k = _hkey(line)
        if len(k) < 6:
            continue
        for key, titles in _TITLE_KEYS.items():
            for t in titles:
                if k == t or (k.startswith(t) and len(k) <= len(t) + 3):
                    hits.add(key)
    return hits


def split_sections(pages: list[str]) -> dict[str, dict[str, int]]:
    """section -> {'from_page', 'to_page'} (1-based, inclusive). Pages listing several headings (the table of contents) are skipped. A chapter not found is absent."""
    starts: dict[str, int] = {}
    weak: dict[str, int] = {}
    for pno, text in enumerate(pages, start=1):
        if _toc_like(text):
            continue                              # table of contents
        for key in _heading_hits(text, top=3):    # the title opens the page (after a "SECTION II" line or a running head)
            starts.setdefault(key, pno)
        for key in _heading_hits(text):
            weak.setdefault(key, pno)
    for key, pno in weak.items():                 # a title lower on the page counts only when the chapter never opens a page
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


# When a chapter heading is not found, the pages that mention these phrases most are read instead (each phrase counted once a page).
SECTION_HINTS: dict[str, tuple[str, ...]] = {
    "risk_factors": ("risk factors", "internal risk", "could adversely affect", "may adversely affect", "our top ten customers", "negative cash flow"),
    "objects": ("objects of the offer", "objects of the issue", "net proceeds", "general corporate purposes", "schedule of deployment"),
    "capital_structure": ("capital structure", "build-up of", "shareholding pattern", "pledge", "encumbrance", "equity shares held by our promoters"),
    "offer_summary": ("offer document summary", "weighted average cost of acquisition", "summary of outstanding litigation", "pre-offer shareholding"),
    "basis_price": ("basis for offer price", "basis for issue price", "listed industry peers", "comparison with listed", "p/e"),
    "promoters": ("our promoters", "promoter group", "experience of our promoters"),
    "litigation": ("outstanding litigation", "criminal proceedings", "actions taken by regulatory", "material civil litigation", "tax proceedings"),
    "related_party": ("related party transactions", "related parties", "key managerial personnel"),
    "business": ("our business", "our customers", "our products", "competitive strengths", "order book"),
    "industry": ("industry overview", "cagr", "market size", "industry report"),
    "mdna": ("results of operations", "key performance indicators", "significant factors affecting", "principal components"),
}


def hint_pages(pages: list[str], key: str, *, max_chars: int, skip: set[int] | None = None) -> list[int]:
    """Pages (1-based, in page order) that mention the section's phrases most, up to ``max_chars`` of text. Empty when no page mentions two of them."""
    phrases = SECTION_HINTS.get(key, ())
    scored = []
    for pno, text in enumerate(pages, start=1):
        if skip and pno in skip:
            continue
        low = text.lower()
        n = sum(1 for ph in phrases if ph in low)
        if n >= 2:
            scored.append((n, pno))
    scored.sort(key=lambda t: (-t[0], t[1]))
    chosen, used = [], 0
    for _n, pno in scored:
        size = len(pages[pno - 1]) + 12
        if used + size > max_chars:
            break
        chosen.append(pno)
        used += size
    return sorted(chosen)


def section_text(pages: list[str], sections: dict[str, dict[str, int]], key: str, *, max_chars: int | None = None, by_hint: bool = False) -> str:
    """The section's text with [page N] markers. With ``by_hint``, a section whose heading was not found is made of the pages that mention its phrases most."""
    rng = sections.get(key)
    if rng:
        nos = list(range(rng["from_page"], rng["to_page"] + 1))
    elif by_hint:
        nos = hint_pages(pages, key, max_chars=max_chars or 180_000)
    else:
        nos = []
    if not nos:
        return ""
    parts = [f"[page {p}]\n{pages[p - 1]}" for p in nos]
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
    seen_pages = {p for p, _t in pages_to_read}
    pages_to_read += [(p, t) for p, t in enumerate(pages[:12], start=1) if p not in seen_pages]     # the cover states the offer too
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
    fresh_page = _fresh_issue_only(pages_to_read)
    if fresh_page is not None and "ofs_only" not in out and "ofs_shares" not in out:
        out["fresh_only"] = {"value": True, "page": fresh_page}
    return out


_NO_OFS = re.compile(r"offer for sale(?:\s*size)?[^.]{0,200}?\bnot applicable\b|offer for sale\s*[:\-–]?\s*(?:nil|none|not applicable)\b"
                     r"|(?:comprising|consists?) (?:solely|only|entirely) of (?:an? )?fresh issue|(?:the )?(?:offer|issue) is (?:only )?(?:an? |by way of (?:an? )?)?fresh issue only"
                     r"|by way of an? fresh issue aggregating (?:up to |upto )?(?:₹|rs\.?|inr)\s*[\d,.\[\]●]+\s*(?:million|crores?|lakhs?|billion)?\s*\((?:the )?[“\"]?(?:issue|offer)[”\"]?\)",
                     re.I)
_HAS_OFS = re.compile(r"offer for sale of (?:up to |upto )?[\d,\[●\]]+|selling shareholders?\b(?![^.]{0,40}\bnot applicable)", re.I)


def _fresh_issue_only(pages_to_read: list[tuple[int, str]]) -> int | None:
    """The page that shows the whole issue is new shares (no one selling): the cover's offer-for-sale column reads 'Not Applicable' or 'Nil', or the issue is
    defined as the fresh issue alone ('by way of a fresh issue aggregating up to ₹X million (the "Issue")'). None when any of these pages names an offer for
    sale of shares or selling shareholders."""
    hit: int | None = None
    for pno, text in pages_to_read:
        flat = re.sub(r"\s+", " ", text)
        if _HAS_OFS.search(flat):
            return None
        if hit is None and _NO_OFS.search(flat):
            hit = pno
    return hit


_PCT_IN_QUOTE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


def pct_from_quote(quote: str) -> Decimal | None:
    """The first percentage figure in a reader-verified quote, read here by code (the AI never computes it). None when the quote names no percentage."""
    m = _PCT_IN_QUOTE.search(quote or "")
    if not m:
        return None
    v = P.parse_decimal(m.group(1))
    return v if v is not None and 0 <= v <= 100 else None


_AMOUNT_WITH_UNIT = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d+)?)\s*(million|crores?|lakhs?|billion|cr)\b", re.I)


def amount_cr_from_quote(quote: str) -> Decimal | None:
    """A rupee amount with its own stated unit in a reader-verified quote ('₹ 78.74 million'), read here by code, in crore. None when the quote does not
    state a unit right next to the figure (a bare number is not guessed at)."""
    m = _AMOUNT_WITH_UNIT.search(quote or "")
    if not m:
        return None
    v = P.parse_decimal(m.group(1))
    return to_crore(v, m.group(2)) if v is not None else None


_ROW_LABELS: dict[str, tuple[str, ...]] = {
    "revenue": (r"revenue from operations",),
    "total_income": (r"total income",),
    "pat": (r"restated (?:consolidated )?profit ?(?:/ ?\(loss\) ?)?(?:after tax )?for the (?:year|period)", r"profit ?(?:/ ?\(loss\) ?)?after tax",
            r"net profit ?(?:/ ?\(loss\) ?)?for the (?:year|period)", r"profit ?(?:/ ?\(loss\) ?)?for the (?:year|period)"),
    "net_worth": (r"net worth", r"total equity attributable to (?:the )?(?:owners|equity (?:share)?holders) of the (?:company|holding company|parent)",
                  r"^\s*equity attributable to (?:the )?(?:owners|equity (?:share)?holders)(?: of(?: the (?:company|holding company|parent))?)?"),
    "borrowings": (r"total borrowings(?: \(as per (?:the )?balance sheet\))?",),
    "ebitda": (r"ebitda",),
    "eps_diluted": (r"diluted (?:eps|earnings per (?:equity )?share)(?: \(in (?:₹|rs\.?)\))?", r"earnings per (?:equity )?share[^\n]{0,30}diluted(?: \(in (?:₹|rs\.?)\))?",
                    r"eps[^\n]{0,6}diluted(?: \(in (?:₹|rs\.?)\))?",
                    r"diluted earnings? ?(?:/ ?\(loss\) ?)?per (?:equity )?share(?: \((?:in )?(?:₹|rs\.?|inr)\))?\*?"),
    "cfo": (r"net cash (?:flows?|flow) (?:used in|from|generated (?:from|in)) operating activities",),
    "pbt_core": (r"profit ?(?:/ ?\(loss\) ?)?before exceptional(?: items?)?(?:,? (?:and )?share of[^\d(]{0,60}?)?(?: and tax(?:es)?)?",),
    "tax_total": (r"^\s*(?:total )?(?:income )?tax expenses?(?: ?/ ?\((?:credit|income)\))?(?: \(net\))?(?=\s*[(\d-])", r"^\s*total tax(?: expenses?)?(?=\s*[(\d-])"),
}
_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec"
_PERIOD = re.compile(
    rf"(?P<m1>{_MONTHS})\.?\s+(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?,?\s*(?P<y1>(?:19|20)\d{{2}})"
    rf"|(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m2>{_MONTHS})\.?,?\s*(?P<y2>(?:19|20)\d{{2}})"
    r"|(?:fiscal(?:\s+year)?|financial\s+year|fy)\s*'?\s*(?P<y3>(?:19|20)\d{2}|\d{2})\b"
    r"|(?P<stub>(?:\d+|six|nine|three)\s+months?\s+(?:period\s+)?ended)(?![^\n]{0,6}(?:" + _MONTHS + r"|\d))", re.I)
_YEARS_ROW = re.compile(r"^\s*(?:(?:19|20)\d{2}\s*){2,}$")
_VALUE = re.compile(r"\(?-?\d[\d,]*\.\d+\)?|\(?-?\d{1,3}(?:,\d{2,3})+\)?|\(?-?\d+\)?")
_FOOTNOTE = re.compile(r"^\(\d{1,2}\)$|^\[\d{1,2}\]$")


def _num(token: str) -> Decimal | None:
    neg = token.startswith("(") and token.endswith(")") or token.startswith("-")
    d = P.parse_decimal(token.strip("()").lstrip("-"))
    if d is None:
        return None
    return -d if neg else d


def _line_periods(line: str) -> list[str]:
    """'FY2025' for a year ended 31 March, 'stub' for any other period end or a part-year."""
    found = []
    for m in _PERIOD.finditer(line):
        if m.group("stub"):
            found.append("stub")
            continue
        y = m.group("y1") or m.group("y2") or m.group("y3")
        if m.group("y3"):
            found.append(f"FY{2000 + int(y) if len(y) == 2 else int(y)}")
            continue
        month = (m.group("m1") or m.group("m2") or "").lower()
        day = int(m.group("d1") or m.group("d2"))
        found.append(f"FY{y}" if month.startswith("mar") and day == 31 else "stub")
    return found


_BARE_YEAR = re.compile(r"(?<![\d,.])(?:19|20)\d{2}(?![\d,.])")
_MARCH_CONTEXT = re.compile(r"march\s*31|31\s*march|fiscal|financial year|year ended", re.I)


def _periods(text_before: str) -> list[str]:
    """The period columns of the nearest header line above a row. A header split over lines ('As at March 31,' over '2025 2024 2023', or
    'September 30, 2025 2025 2024') reads bare years as years ended March when the header names March 31 or fiscal years. Empty when none is found."""
    lines = text_before.splitlines()[-25:]
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i]
        found = _line_periods(line)
        if len(found) >= 2:
            return found
        context = " ".join(lines[max(0, i - 2):i + 1])
        if (found or _YEARS_ROW.match(line)) and _MARCH_CONTEXT.search(context):
            spans = [m.span() for m in _PERIOD.finditer(line)]
            cols: list[tuple[int, str]] = [(m.start(), p) for m, p in zip(_PERIOD.finditer(line), found)]
            for m in _BARE_YEAR.finditer(line):
                if not any(a <= m.start() < b for a, b in spans):
                    cols.append((m.start(), f"FY{m.group(0)}"))
            if len(cols) >= 2 and len(cols) > len(found):
                return [p for _pos, p in sorted(cols)]
    return []


_STUB_WORDS = re.compile(r"\b(?:\d{1,2}|three|six|nine)\s+months?\b", re.I)
_OTHER_MONTH = re.compile(r"\b(?:january|february|april|may|june|july|august|september|october|november|december|jan|feb|apr|jun|jul|aug|sept|sep|oct|nov|dec)\b\.?", re.I)
_FISCAL_TOKEN = re.compile(r"(?:fiscal(?:\s+year)?|financial\s+year|fy)\s*'?\s*((?:19|20)\d{2}|\d{2})\b", re.I)
_MARCH_DATE = re.compile(r"march\s*31\s*,?\s*((?:19|20)\d{2})|31(?:st)?\s*march\s*,?\s*((?:19|20)\d{2})", re.I)
_ANY_DATE = re.compile(rf"(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s*(?:19|20)\d{{2}}|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\.?,?\s*(?:19|20)\d{{2}}", re.I)
_PCT_AFTER = re.compile(r"\d\s*%")
_MONTH_DAY = re.compile(rf"(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})\b|\b(?:\d{{1,2}}|three|six|nine)\s+months?\b", re.I)


def _is_data_line(line: str) -> bool:
    """A table row: at least two numbers that are not bare years. A header line of dates split over lines ('September September 31, 2026 31, 2025 31,
    2024': only days of the month beside years) is not a row."""
    has_year = bool(_BARE_YEAR.search(line))
    line = _MONTH_DAY.sub(" ", line)
    toks = [t for t in _VALUE.findall(line) if not _BARE_YEAR.fullmatch(t.strip("()-"))]
    if has_year and toks and all(re.fullmatch(r"\d{1,2}", t) and int(t) <= 31 for t in toks):
        return False
    return len(toks) >= 2 and any(ch.isalpha() for ch in line)


def _header_periods(lines_above: list[str], n: int) -> list[str]:
    """The period columns of a table whose header is split over several lines, read from the header block as a whole, for a row with ``n`` numbers.

    Indian offer documents put part-year (stub) columns first and full years after, newest first: 'Six months Six months Fiscal 2026 Fiscal 2025 Fiscal 2024'
    over 'period ended period ended' over 'September 30, September 30,' over '2026 2025'. Stub columns are counted from their month names or 'N months'; full years
    from 'Fiscal YYYY' or 'March 31, YYYY', else (when the block names March 31 or fiscal years) from bare years. The columns are used only when stubs plus years
    add up to ``n``; otherwise none (the row is left unread rather than guessed)."""
    i = len(lines_above) - 1
    for _ in range(MAX_HEADER_BLOCKS):           # sub-headings inside the table ('Expenses', 'Tax expense') are blocks too: look past them to the header
        block: list[str] = []
        while i >= 0 and (_is_data_line(lines_above[i]) or not lines_above[i].strip()):
            i -= 1                                # rows of the same table above this one
        while i >= 0 and len(block) < 8 and not _is_data_line(lines_above[i]):
            block.insert(0, lines_above[i])
            i -= 1
        if not block:
            return []
        cols = _block_periods(" ".join(block), n, lines=block)
        if cols:
            return cols
        if i < 0:
            return []
    return []


MAX_HEADER_BLOCKS = 20           # a long statement (profit and loss down to EPS) has a dozen label-only lines between its header and its last rows


_STUB_MARK = re.compile(r"\b(?:three|six|nine)\b|\bmonths?\b|\bperiod\b|\b(?:january|february|april|may|june|july|august|september|october|november|december)\b", re.I)
_YEAR_MARK = re.compile(r"\byear\b|\bfiscals?\b|\bfinancial\s+year\b|\bmarch\b|\bfy\s*'?\d", re.I)


def _stubs_first(lines: list[str]) -> bool | None:
    """Whether the part-year columns come before the full years, read line by line: on each header line that names both ('For the six For the six For the
    year ...', 'months period months period ended March ...'), the kind named first comes first. None when no line names both."""
    votes = 0
    for line in lines:
        s, y = _STUB_MARK.search(line), _YEAR_MARK.search(line)
        if s and y:
            votes += 1 if s.start() < y.start() else -1
    return None if votes == 0 and not any(_STUB_MARK.search(x) and _YEAR_MARK.search(x) for x in lines) else votes >= 0


def _block_periods(text: str, n: int, *, lines: list[str] | None = None) -> list[str]:
    """The period columns one header block names, for a row with ``n`` numbers; empty when they do not add up to ``n``. Which kind comes first is read
    from the header lines that name both kinds (see _stubs_first); otherwise from where each kind is first named in the block."""
    if not text.strip():
        return []
    fiscal = [m.group(1) for m in _FISCAL_TOKEN.finditer(text)]
    years = [f"FY{2000 + int(y) if len(y) == 2 else int(y)}" for y in fiscal]
    years += [f"FY{m.group(1) or m.group(2)}" for m in _MARCH_DATE.finditer(text)]
    stubs = max(len(_STUB_WORDS.findall(text)), len(_OTHER_MONTH.findall(text)))
    if not fiscal and re.search(r"march|fiscal|financial year|year ended", text, re.I):
        if years:                                 # 'As at March 31, 2026 2025 2024': the years after the first date are bare
            consumed = [m.span() for m in _ANY_DATE.finditer(text)]
            years += [f"FY{m.group(0)}" for m in _BARE_YEAR.finditer(text) if not any(a <= m.start() < b for a, b in consumed)]
            years = _full_years_in_order(text, years)
        else:                                     # no 'March 31, YYYY' on one line at all: the dates are split over lines
            years = [f"FY{y}" for y in _bare_full_years(text, n - stubs)]
    fys: list[str] = []
    for y in years:
        if y not in fys:
            fys.append(y)
    if stubs + len(fys) != n or not fys:
        return []
    first_stub = min([m.start() for m in _STUB_WORDS.finditer(text)] + [m.start() for m in _OTHER_MONTH.finditer(text)] or [len(text)])
    first_fy = min([m.start() for m in _FISCAL_TOKEN.finditer(text)] + [m.start() for m in _MARCH_DATE.finditer(text)] + [m.start() for m in _BARE_YEAR.finditer(text)]
                   or [len(text)])
    stub_cols = ["stub" if k == 0 else f"stub_{k + 1}" for k in range(stubs)]
    first = _stubs_first(lines) if lines else None
    if first is None:
        # No line names both kinds: the column labels still run left to right through the block ('For the three' over 'For the year For the year'
        # over 'months' ... 'June 30, 2026' last), so the kind whose label word comes first comes first. Dates alone mislead here, because a part
        # year's date is often printed on the last header line. Fall back to the dates only when the block has no such label words.
        s_word, y_word = _STUB_MARK.search(text), _YEAR_MARK.search(text)
        first = s_word.start() < y_word.start() if s_word and y_word else first_stub <= first_fy
    return stub_cols + fys if first else fys + stub_cols


def _full_years_in_order(text: str, years: list[str]) -> list[str]:
    """Full years read partly from 'March 31, YYYY' dates and partly from bare years, put in the order the header prints them. When a header's dates
    wrap over lines that order can come out jumbled ('ended March 31,' over '31, 2025' over '2026 March 31,' over '2024'); consecutive full years are then
    taken newest first, the way Indian offer documents print them."""
    uniq: list[str] = []
    for y in years:
        if y not in uniq:
            uniq.append(y)
    nums = [int(y[2:]) for y in uniq]
    if len(nums) < 2 or sorted(nums) != list(range(min(nums), max(nums) + 1)):
        return uniq
    pos: dict[int, int] = {}
    stub_dates = [m.span() for m in _ANY_DATE.finditer(text) if not _MARCH_DATE.match(m.group(0))]
    for m in _BARE_YEAR.finditer(text):
        y = int(m.group(0))
        if y in nums and y not in pos and not any(a <= m.start() < b for a, b in stub_dates):
            pos[y] = m.start()
    order = sorted(nums, key=lambda y: pos.get(y, 10**9))
    if order == sorted(nums) or order == sorted(nums, reverse=True):
        return [f"FY{y}" for y in order]
    return [f"FY{y}" for y in sorted(nums, reverse=True)]


def _bare_full_years(text: str, want: int) -> list[int]:
    """The full years of a header that prints them only as bare years, the dates split over lines ('ended March' over '31, 2026 31, 2025 31, 2024', with
    the part years' '30, 2026 30, 2025' on the next line): the ``want`` latest years, which must follow one another, in the order the header prints them.
    A part year ends in the latest full year or after it, so its year is never taken for an older full year. Empty when the years do not fit."""
    seen = [int(m.group(0)) for m in _BARE_YEAR.finditer(text)]
    if want < 1 or not seen:
        return []
    top = sorted(set(seen), reverse=True)[:want]
    if len(top) != want or top != list(range(top[0], top[0] - want, -1)):
        return []
    order: list[int] = []
    for y in seen:
        if y in top and y not in order:
            order.append(y)
    return order if order in (top, top[::-1]) else top


def _columns(text_before: str, tail: str) -> tuple[list[str], list[Decimal]] | None:
    """Periods and values of one row, matched one to one: the nearest header line first, then the header block read as a whole. None when they do not match
    or the row's numbers are percentages."""
    if _PCT_AFTER.search(tail):
        return None
    toks = _VALUE.findall(tail)
    periods = _periods(text_before)
    vals = _row_values(tail, len(periods)) if periods else None
    if vals is not None:
        return _dedupe_stubs(periods), vals
    for n in sorted({len(toks), len(toks) - 1}, reverse=True):
        if n < 2:
            continue
        cols = _header_periods(text_before.splitlines()[-90:], n)    # a long statement runs some fifty lines from its header down to EPS
        if cols:
            vals = _row_values(tail, n)
            if vals is not None:
                return cols, vals
    return None


def _dedupe_stubs(periods: list[str]) -> list[str]:
    out: list[str] = []
    for p in periods:
        if p == "stub" and "stub" in out:
            p = f"stub_{sum(1 for q in out if q.startswith('stub')) + 1}"
        out.append(p)
    return out


def _row_values(tail: str, n_periods: int) -> list[Decimal] | None:
    """The row's numbers, one per period. Footnote marks like '(1)' right after the label, or a note number before figures with decimals, are dropped first;
    None when the count still does not match."""
    toks = _VALUE.findall(tail)
    while len(toks) > n_periods and toks and _FOOTNOTE.match(toks[0]):
        toks = toks[1:]
    if len(toks) == n_periods + 1 and re.fullmatch(r"\d{1,2}", toks[0]) and all("." in t for t in toks[1:]):
        toks = toks[1:]                                  # a note number column: 'Revenue from operations 21 9,123.45 6,012.34 ...'
    if any(re.fullmatch(r"(?:19|20)\d\d", t) for t in toks):
        return None                                      # a date ('March 31, 2026'), not a figure: amounts of 1,000 and above carry commas in these documents
    vals = [v for v in (_num(t) for t in toks) if v is not None]
    return vals if vals and len(vals) == n_periods else None


_DROP_NAME_WORDS = {"limited", "ltd", "the", "india", "pvt", "private", "co", "company", "and", "formerly", "known", "as"}


def _name_key(text: str) -> str:
    words = re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split()
    return " ".join(w for w in words if w not in _DROP_NAME_WORDS)


_FOREIGN_ENTITY = re.compile(
    r"(?:key financial indicators|financial (?:information|highlights|summary|statements)|results of operations|shareholding pattern|registered office"
    r"|nature of (?:the )?business|capital structure)\s+of\s+(?:the\s+)?"
    r"(our (?:material )?(?:subsidiar(?:y|ies)|associates?|joint ventures?|group compan(?:y|ies))|[A-Z][A-Za-z&.]{1,30}(?:\s+[A-Z][A-Za-z&.]{1,30}){0,4})", re.I)
_OWN_WORDS = re.compile(r"^(?:our|the|this|its|such|each|any|all)\b|^(?:company|issuer|holding company|group|offer|issue|promoters?|directors?|equity|shares?"
                        r"|selling|investors?|shareholders?|employees?|business|operations?|india|indian)\b", re.I)


def _is_other_entity_page(text: str, company_name: str | None) -> bool:
    """True when a caption on the page ('certain key financial indicators of ESPL are set forth below', 'the shareholding pattern of BRL Zambia is as
    follows') names an entity other than the issuer itself: a subsidiary's, associate's, group company's or peer's own figures shown for context, which
    must not be read as the issuer's restated summary. 'Our Company', 'the Company' and the issuer's own name are the issuer."""
    if not company_name:
        return False
    own = _name_key(company_name)
    for m in _FOREIGN_ENTITY.finditer(text):
        named = m.group(1)
        if re.match(r"our (?:material )?(?:subsidiar|associate|joint venture|group compan)", named, re.I):
            return True
        if _OWN_WORDS.match(named):
            continue
        key = _name_key(named)
        if key and own and key not in own and own not in key:
            return True
    return False


def _summary_candidates(pages: list[str], sections: dict[str, dict[str, int]], *, company_name: str | None = None) -> list[int]:
    """Pages to look for the restated summary on: the summary chapters first, then every page that names revenue from operations with net worth or
    borrowings, restated pages first. A page whose own caption names a different entity (a subsidiary's or peer's figures shown for context) is skipped."""
    cand: list[int] = []
    for k in ("summary_financials", "offer_summary"):
        if k in sections:
            cand += list(range(sections[k]["from_page"], min(sections[k]["to_page"], sections[k]["from_page"] + 12) + 1))
    extra = []
    for pno, text in enumerate(pages, start=1):
        if _is_other_entity_page(text, company_name):
            continue
        low = text.lower()
        if "revenue from operations" in low and ("net worth" in low or "borrowings" in low or "earnings per" in low):
            extra.append((0 if "restated" in low or "summary" in low else 1, pno))
    cand += [p for _r, p in sorted(extra) if p not in cand]
    return cand or list(range(1, min(len(pages), 40) + 1))


def _page_rows(pages: list[str], pno: int, unit: str | None, *, keys: tuple[str, ...] | None = None) -> dict[str, Any]:
    """The summary rows one page holds, read by code. A label split over two lines ('Revenue from' over 'operations 9,123.45 ...') is joined first.
    With ``keys``, only those row labels are tried (used to read one chapter for one row without picking up anything else on the page)."""
    out: dict[str, Any] = {}
    labels = {k: _ROW_LABELS[k] for k in keys} if keys else _ROW_LABELS
    lines = pages[pno - 1].splitlines()
    for idx, line in enumerate(lines):
        cands = [line]
        if idx + 1 < len(lines) and not _VALUE.search(line):
            cands.append(f"{line} {lines[idx + 1]}")
        for joined, cand in enumerate(cands):
            low = cand.lower()
            for key, pats in labels.items():
                if key in out:
                    continue
                for pat in pats:
                    m = re.search(pat, low)
                    if not m:
                        continue
                    if joined and m.end() <= len(line) and len(re.findall(r"[A-Za-z]", re.split(r"\d", lines[idx + 1], maxsplit=1)[0])) >= 3:
                        continue                  # a heading over another row ('Revenue from operations' over 'Interest income 9,812.11 ...')
                    got = _columns("\n".join(lines[:idx]), cand[m.end():])
                    if got is None:
                        continue
                    periods, vals = got
                    if key != "eps_diluted":
                        if unit is None:
                            continue
                        conv = [to_crore(v, unit) for v in vals]
                        if any(v is None for v in conv):
                            continue
                        vals = conv  # type: ignore[assignment]
                    out[key] = {"values": {p: format(v.normalize(), "f") for p, v in zip(periods, vals)}, "unit": "rupees" if key == "eps_diluted" else "crore",
                                "source_unit": unit, "page": pno}
                    break
    return out


MIN_ROWS_OUTSIDE_SUMMARY = 3      # a page outside the summary chapters counts only when it holds at least this many summary rows (a real summary table)


def _consistent(out: dict[str, Any]) -> dict[str, Any]:
    """Drops a row that cannot be right beside the others for the same year: revenue above total income or below half of it, or profit larger than total
    income. The row read from the other page is dropped (or revenue when both are from one page)."""
    def common(a: str, b: str) -> list[str]:
        return [p for p in out[a]["values"] if p.startswith("FY") and p in out[b]["values"]] if a in out and b in out else []
    for key, test in (("revenue", lambda r, t: r > t * Decimal("1.05") or r < t * Decimal("0.5")), ("pat", lambda r, t: abs(r) > t * Decimal("1.05"))):
        yrs = common(key, "total_income")
        if not yrs:
            continue
        r, t = Decimal(out[key]["values"][yrs[-1]]), Decimal(out["total_income"]["values"][yrs[-1]])
        if t > 0 and test(r, t):
            drop = "total_income" if out["total_income"]["page"] != out[key]["page"] and out[key]["page"] in _consistent_pages(out) else key
            out.pop(drop, None)
    return out


def _consistent_pages(out: dict[str, Any]) -> set[int]:
    pages = [v["page"] for v in out.values()]
    return {p for p in pages if pages.count(p) >= 2}


def _agrees(a: Decimal, b: Decimal) -> bool:
    if a == b:
        return True
    big = max(abs(a), abs(b))
    return big > 0 and abs(a - b) <= big * Decimal("0.02")


def cross_check_financials(code_fin: dict[str, Any], gemini_fin: dict[str, Any]) -> dict[str, Any]:
    """Reconciles the code reader's rows (restated_lines) with Gemini's copied rows (extract.financials), period by period: a period only one side read
    fills the gap the other left; a period both read is kept from the code reader when the two disagree (its label and column-position match is
    independently verified by regex, not just checked on the page), and the disagreement is recorded on the row rather than silently overwritten. A row
    only Gemini read (one the code reader's labels never match) is kept as is."""
    out: dict[str, Any] = {}
    for key in set(code_fin) | set(gemini_fin):
        code_row, gem_row = code_fin.get(key), gemini_fin.get(key)
        if code_row is None:
            out[key] = gem_row
            continue
        if gem_row is None:
            out[key] = code_row
            continue
        values = dict(code_row["values"])
        source = dict.fromkeys(values, "code")
        disagree: dict[str, str] = {}
        for period, gv in gem_row["values"].items():
            if period not in values:
                values[period] = gv                          # a period only Gemini read: fills the gap in the code reader's row
                source[period] = "gemini"
                continue
            if _agrees(Decimal(values[period]), Decimal(gv)):
                source[period] = "both"
            else:
                disagree[period] = gv                         # kept as the code reader's own value; the disagreement is recorded, not hidden
        merged = {**code_row, "values": values, "period_source": source}
        if disagree:
            merged["gemini_disagreement"] = disagree
        out[key] = merged
    return out


def _borrowings_from_indebtedness(pages: list[str], sections: dict[str, dict[str, int]]) -> dict[str, Any]:
    """'Total borrowings' read from the Financial Indebtedness chapter itself: the one place SEBI requires a combined figure, used when the restated
    summary never states one (a lender's balance sheet often splits current and non-current borrowings with no combined row there)."""
    rng = sections.get("indebtedness")
    if not rng:
        return {}
    last_unit: str | None = None
    for pno in range(rng["from_page"], min(rng["to_page"], rng["from_page"] + 12) + 1):
        unit = page_unit(pages[pno - 1]) or last_unit
        last_unit = unit
        rows = _page_rows(pages, pno, unit, keys=("borrowings",))
        if rows:
            return rows
    return {}


def restated_lines(pages: list[str], sections: dict[str, dict[str, int]], *, company_name: str | None = None) -> dict[str, Any]:
    """Summary restated numbers, each {'values': {period: str}, 'unit', 'page'} in Rs crore (EPS in rupees). Read from the summary-financials or offer-summary pages
    (a page that does not restate its unit takes the unit of the page before, as a table running over two pages does), then from other pages only when the
    page holds a summary table of its own (MIN_ROWS_OUTSIDE_SUMMARY rows) and is not captioned as another entity's figures (``company_name``), so a figure
    quoted in a risk factor or a single subsidiary's line is not taken. Borrowings still missing is read from the Financial Indebtedness chapter itself."""
    out: dict[str, Any] = {}
    summary = {p for k in ("summary_financials", "offer_summary") if k in sections
               for p in range(sections[k]["from_page"], min(sections[k]["to_page"], sections[k]["from_page"] + 12) + 1)}
    last_unit: str | None = None
    for pno in _summary_candidates(pages, sections, company_name=company_name):
        if all(k in out for k in _ROW_LABELS):
            break
        unit = page_unit(pages[pno - 1])
        if unit is None and pno in summary and pno - 1 in summary:
            unit = last_unit
        last_unit = unit if pno in summary else last_unit
        rows = _page_rows(pages, pno, unit)
        if pno not in summary and len(rows) < MIN_ROWS_OUTSIDE_SUMMARY:
            continue
        for k, v in rows.items():
            out.setdefault(k, v)
    out = _consistent(out)
    if "borrowings" not in out:
        out.update(_borrowings_split(pages, sorted(summary) + [p for p in _summary_candidates(pages, sections, company_name=company_name) if p not in summary][:20],
                                     company_name=company_name))
    if "borrowings" not in out and "revenue" in out:
        out.update(_borrowings_beside_revenue(pages, out["revenue"], company_name=company_name))
    if "borrowings" not in out:
        out.update(_borrowings_from_indebtedness(pages, sections))
    missing = tuple(k for k in RATIO_ROWS if k not in out)
    if missing:
        out.update(_from_accounting_ratios(pages, sections, missing, company_name=company_name))
    return out


_BORROW_LINE = re.compile(r"^\s*(?:\(?[ivx]{1,4}\)|[a-h][.)]|\d{1,2}[.)])?\s*borrowings?\b", re.I)


def _borrowings_split(pages: list[str], cand: list[int], *, company_name: str | None = None) -> dict[str, Any]:
    """Total borrowings of a balance sheet that prints no total: its 'Borrowings' line under non-current liabilities plus its 'Borrowings' line under current
    liabilities (the statement may run onto the next page), period by period. Read only when both lines are found with the same periods and a stated unit."""
    for pno in cand:
        if not 1 <= pno <= len(pages) or _is_other_entity_page(pages[pno - 1], company_name):
            continue
        unit = page_unit(pages[pno - 1])
        if unit is None or not re.search(r"non-?\s?current liabilities", pages[pno - 1], re.I):
            continue
        got: dict[str, tuple[list[str], list[Decimal], int]] = {}
        for q in (pno, pno + 1):
            if q > len(pages):
                break
            lines = pages[q - 1].splitlines()
            where = None
            for idx, line in enumerate(lines):
                low = line.lower()
                if re.search(r"non-?\s?current liabilities", low):
                    where = "nc"
                elif re.search(r"^\s*current liabilities", low):
                    where = "c"
                elif re.search(r"^\s*(?:total )?(?:equity|assets)\b", low) and where:
                    where = None
                m = _BORROW_LINE.match(line)
                if not m or where is None or where in got:
                    continue
                cols = _columns("\n".join(lines[:idx]), line[m.end():])
                if cols is not None:
                    got[where] = (cols[0], cols[1], q)
            if len(got) == 2:
                break
        if len(got) == 2 and got["nc"][0] == got["c"][0]:
            periods = got["nc"][0]
            vals = [to_crore(a + b, unit) for a, b in zip(got["nc"][1], got["c"][1])]
            if all(v is not None for v in vals):
                return {"borrowings": {"values": {p: format(v.normalize(), "f") for p, v in zip(periods, vals)}, "unit": "crore",  # type: ignore[union-attr]
                                       "source_unit": unit, "page": pno, "found_by": "non_current_plus_current"}}
    return {}


def _borrowings_beside_revenue(pages: list[str], revenue: dict[str, Any], *, company_name: str | None = None) -> dict[str, Any]:
    """'Total borrowings' from a table outside the summary (a lender's balance sheet often splits current and non-current borrowings with no total) that
    also prints the company's total revenue from operations with exactly the summary's figures in the same columns: proof the table is the company's own
    consolidated one, not a subsidiary's."""
    for pno, text in enumerate(pages, start=1):
        if "total borrowings" not in text.lower() or _is_other_entity_page(text, company_name):
            continue
        rows = _page_rows(pages, pno, page_unit(text) or revenue.get("source_unit"), keys=("revenue", "borrowings"))
        if "borrowings" in rows and rows.get("revenue", {}).get("values") == revenue["values"]:
            return {"borrowings": {**rows["borrowings"], "found_by": "beside_revenue"}}
    return {}


RATIO_ROWS = ("net_worth", "ebitda", "eps_diluted")
_RATIOS_PAGE = re.compile(r"accounting ratios", re.I)


def _from_accounting_ratios(pages: list[str], sections: dict[str, dict[str, int]], keys: tuple[str, ...], *, company_name: str | None = None) -> dict[str, Any]:
    """Net worth, EBITDA and diluted EPS read from the accounting ratios table SEBI requires in 'Other Financial Information': one table of the company's own
    full years, so a single row from it is trusted even though the page holds fewer than MIN_ROWS_OUTSIDE_SUMMARY rows. Only rows still missing are read."""
    cand: list[int] = []
    if "other_financial" in sections:
        rng = sections["other_financial"]
        cand += list(range(rng["from_page"], min(rng["to_page"], rng["from_page"] + 8) + 1))
    cand += [p for p, t in enumerate(pages, start=1) if p not in cand and _RATIOS_PAGE.search("\n".join(t.splitlines()[:4]))]   # a heading, not a mention
    out: dict[str, Any] = {}
    for pno in cand[:20]:
        if not 1 <= pno <= len(pages) or _is_other_entity_page(pages[pno - 1], company_name):
            continue
        rows = _page_rows(pages, pno, page_unit(pages[pno - 1]), keys=tuple(k for k in keys if k not in out))
        for k, v in rows.items():
            out.setdefault(k, {**v, "found_by": "accounting_ratios"})
        if all(k in out for k in keys):
            break
    return out


def row_from_quotes(key: str, header: str, row: str, page_text: str) -> dict[str, Any] | None:
    """One restated row from two quotes the reader found on the same page (verified there): the header that names the periods and the row itself. The numbers
    are read here by the same rules as above; None when they do not match the periods one to one or the page does not state its unit."""
    low = row.lower()
    for pat in _ROW_LABELS.get(key, ()):
        m = re.search(pat, low)
        if not m:
            continue
        got = _columns(header, row[m.end():])
        if got is None or len(got[0]) < 2:
            return None
        periods, vals = got
        unit = page_unit(page_text)
        if key != "eps_diluted":
            if unit is None:
                return None
            conv = [to_crore(v, unit) for v in vals]
            if any(v is None for v in conv):
                return None
            vals = conv  # type: ignore[assignment]
        return {"values": {p: format(v.normalize(), "f") for p, v in zip(periods, vals)}, "unit": "rupees" if key == "eps_diluted" else "crore",
                "source_unit": unit, "found_by": "reader_quote"}
    return None


def _fy(values: dict[str, str]) -> list[tuple[int, Decimal]]:
    """Full financial years only, oldest first."""
    out = [(int(k[2:]), Decimal(v)) for k, v in values.items() if k.startswith("FY")]
    return sorted(out)


def _post_issue_pe(facts: dict[str, Any], pat: list[tuple[int, Decimal]], eps: list[tuple[int, Decimal]], own: dict[str, Any] | None,
                   price_high: Decimal | None) -> tuple[float, float] | None:
    """P/E at the upper band on the shares there will be after the issue, as reviewers quote it (market value after listing over the latest
    year's profit): shares before the issue are that year's profit over its diluted EPS, and the fresh issue adds its amount over the upper band.
    Returns (P/E, % more shares) or None when any input is missing, or the numbers do not hang together."""
    if price_high is None or price_high <= 0 or not pat or pat[-1][1] <= 0:
        return None
    year, profit = pat[-1]
    e = dict(eps).get(year) if eps else None
    if e is None and own is not None:
        e = _num(str(own.get("eps_diluted") or ""))
    if e is None or e <= 0:
        return None
    offer = facts.get("offer") or {}
    if (offer.get("ofs_only") or {}).get("value"):
        fresh = Decimal(0)
    else:
        raw = (offer.get("fresh_issue_cr") or {}).get("value")
        fresh = _num(str(raw)) if raw else None
    if fresh is None or fresh < 0:
        return None
    before = profit / e                                  # crore shares (profit in crore, EPS in rupees)
    added = fresh / price_high
    if before <= 0 or added > before * 3:                # more than three times the shares again would mean a unit slip somewhere, not a real issue
        return None
    return round(float(price_high * (before + added) / profit), 1), round(float(added / before) * 100, 1)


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
    ocf = _fy(fin.get("cfo", {}).get("values", {})) if fin.get("cfo") else []
    if pat and ocf and pat[-1][0] == ocf[-1][0] and pat[-1][1] > 0:
        out["latest_ocf_cr"] = format(ocf[-1][1].normalize(), "f")
        out["pat_not_cash_backed"] = bool(ocf[-1][1] <= 0 or ocf[-1][1] < pat[-1][1] * Decimal("0.3"))
    nw = _fy(fin.get("net_worth", {}).get("values", {})) if fin.get("net_worth") else []
    debt = _fy(fin.get("borrowings", {}).get("values", {})) if fin.get("borrowings") else []
    if nw and debt and nw[-1][0] == debt[-1][0] and nw[-1][1] > 0:
        out["debt_to_net_worth"] = round(float(debt[-1][1] / nw[-1][1]), 2)
    if nw and pat and nw[-1][0] == pat[-1][0] and nw[-1][1] > 0:
        out["roe_pct"] = round(float(pat[-1][1] / nw[-1][1]) * 100, 1)
    eps = _fy(fin.get("eps_diluted", {}).get("values", {})) if fin.get("eps_diluted") else []
    own = next((r for r in facts.get("peer_table") or [] if r.get("is_company") and r.get("eps_diluted")), None)
    if eps and price_high is not None and eps[-1][1] > 0:
        out["issue_pe"] = round(float(price_high / eps[-1][1]), 1)
        out["issue_pe_basis"] = f"upper band / diluted EPS FY{eps[-1][0]}"
        out["issue_eps"], out["issue_eps_page"] = format(eps[-1][1].normalize(), "f"), fin["eps_diluted"].get("page")
    elif own is not None and price_high is not None and _num(str(own["eps_diluted"])) and _num(str(own["eps_diluted"])) > 0:
        e = _num(str(own["eps_diluted"]))       # the company's own diluted EPS as the peer comparison table prints it (latest full year), checked on its page
        out["issue_pe"] = round(float(price_high / e), 1)
        out["issue_pe_basis"] = "upper band / diluted EPS in the document's peer table"
        out["issue_eps"], out["issue_eps_page"] = format(e.normalize(), "f"), own.get("page")
    post = _post_issue_pe(facts, pat, eps, own, price_high)
    if post is not None:
        out["issue_pe_post"], out["post_issue_dilution_pct"] = post
    core = _fy(fin.get("pbt_core", {}).get("values", {})) if fin.get("pbt_core") else []
    tax = dict(_fy(fin.get("tax_total", {}).get("values", {}))) if fin.get("tax_total") else {}
    if pat and core:
        core_by = dict(core)
        out["core_loss_years"] = [f"FY{y}" for y, v in pat if y in core_by and core_by[y] < 0 and v > 0]     # profit shown, but a loss before one-offs and tax
        y, v = pat[-1]
        if y in core_by:
            out["core_profit_latest_cr"] = format(core_by[y].normalize(), "f")
            out["core_loss_latest_year"] = bool(core_by[y] < 0)
    if pat and tax:
        y, v = pat[-1]
        if y in tax and tax[y] < 0 and v > 0:
            out["tax_credit_latest_cr"] = format((-tax[y]).normalize(), "f")
            out["tax_credit_share_pct"] = round(float(-tax[y] / v) * 100, 1)
            out["tax_credit_year"] = f"FY{y}"
    offer = facts.get("offer") or {}
    if offer.get("ofs_only", {}).get("value"):
        out["ofs_share_pct"] = 100.0
    elif offer.get("fresh_only", {}).get("value"):
        out["ofs_share_pct"] = 0.0
    return out


PEER_TEXT_MAX = 8000
_PEER_PAGE = re.compile(r"peer", re.I)
_PE_WORD = re.compile(r"p\s*/\s*e|price\s*(?:to|/)?\s*earnings?", re.I)


def peer_text(pages: list[str], sections: dict[str, dict[str, int]]) -> dict[str, Any] | None:
    """The pages of the comparison with listed industry peers (in the Basis for Offer Price chapter, else wherever a page names peers and P/E), kept as text so
    the listed peers can be matched to stored companies by name in code. None when no such page is found."""
    rng = sections.get("basis_price")
    span = range(rng["from_page"], rng["to_page"] + 1) if rng else range(1, len(pages) + 1)
    hits = [p for p in span if _PEER_PAGE.search(pages[p - 1]) and _PE_WORD.search(pages[p - 1])]
    if not hits and rng:
        hits = [p for p in range(1, len(pages) + 1) if "listed industry peers" in pages[p - 1].lower() and _PE_WORD.search(pages[p - 1])]
    text, used = "", []
    for p in hits[:4]:
        if len(text) >= PEER_TEXT_MAX:
            break
        text += pages[p - 1][: PEER_TEXT_MAX - len(text)] + "\n"
        used.append(p)
    return {"pages": used, "text": text} if used else None


def read(pages: list[str], *, price_high: Decimal | None = None, company_name: str | None = None) -> dict[str, Any]:
    """Sections and code-read facts of one document. ``company_name`` (the issuer's own registered name) keeps a subsidiary's or peer's own figures,
    captioned as such, out of the issuer's restated summary."""
    sections = split_sections(pages)
    facts: dict[str, Any] = {"offer": offer_amounts(pages, sections), "financials": restated_lines(pages, sections, company_name=company_name)}
    peers = peer_text(pages, sections)
    if peers:
        facts["peers"] = peers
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
    core_page = (fin.get("pbt_core") or {}).get("page") or pat_page
    if d.get("core_loss_latest_year") and not d.get("loss_latest_year"):
        add("red", "core_loss_latest", f"Profit in the latest full year comes only from one-off items or tax credits: before them it was a loss of "
            f"₹{abs(Decimal(d['core_profit_latest_cr'])).quantize(Decimal('0.1'))} crore.", core_page)
    others = [y for y in d.get("core_loss_years") or [] if not (d.get("core_loss_latest_year") and y == f"FY{_fy(fin['pat']['values'])[-1][0]}")]
    if others:
        add("amber", "core_loss_earlier", f"Before one-off items and tax the company made a loss in {' and '.join(others)}; the profit shown for "
            f"{'that year' if len(others) == 1 else 'those years'} came from one-off gains or tax credits.", core_page)
    share = d.get("tax_credit_share_pct")
    if share is not None and share >= 30:
        add("red" if share >= 50 else "amber", "profit_from_tax_credit",
            f"{share}% of the {d['tax_credit_year']} profit is a tax credit of ₹{Decimal(d['tax_credit_latest_cr']).quantize(Decimal('0.1'))} crore, not earnings "
            f"from the business.", (fin.get("tax_total") or {}).get("page") or pat_page)
    if d.get("revenue_fell_last_year"):
        add("amber", "revenue_fell", "Revenue fell in the latest full year.", (fin.get("revenue") or {}).get("page"))
    if d.get("pat_not_cash_backed"):
        add("red", "profit_not_cash_backed",
            f"Profit of ₹{d.get('latest_pat_cr')} crore in the latest year is not backed by operating cash flow (₹{d.get('latest_ocf_cr')} crore).",
            (fin.get("cfo") or {}).get("page"))
    dnw = d.get("debt_to_net_worth")
    if dnw is not None:
        if dnw > 2:
            add("red", "high_debt", f"Borrowings are {dnw} times net worth.", (fin.get("borrowings") or {}).get("page"))
        elif dnw < 0.1:
            add("good", "low_debt", "Almost no borrowings against net worth.", (fin.get("borrowings") or {}).get("page"))
    cagr = d.get("revenue_cagr_pct")
    if cagr is not None and cagr >= 20 and d.get("loss_in_any_year") is False and not d.get("core_loss_years") and (share is None or share < 30):
        add("good", "growth_profitable", f"Revenue grew {cagr}% a year ({d.get('revenue_cagr_years')}) with a profit in every year shown.", (fin.get("revenue") or {}).get("page"))
    roe = d.get("roe_pct")
    if roe is not None and roe >= 20:
        add("good", "high_roe", f"Return on net worth {roe}% in the latest year.", pat_page)
    lit = answers.get("litigation_amount_vs_networth") or {}
    if lit.get("verified"):
        amt = amount_cr_from_quote(lit.get("quote") or "")
        nw = _fy((fin.get("net_worth") or {}).get("values", {})) if fin.get("net_worth") else []
        if amt is not None and nw and nw[-1][1] > 0:
            ratio = float(amt / nw[-1][1])
            text = f"Outstanding litigation of ₹{amt.normalize():f} crore is {round(ratio * 100)}% of net worth."
            if ratio >= 0.25:
                add("red", "litigation_vs_networth", text, lit.get("page"))
            elif ratio >= 0.1:
                add("amber", "litigation_vs_networth", text, lit.get("page"))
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
