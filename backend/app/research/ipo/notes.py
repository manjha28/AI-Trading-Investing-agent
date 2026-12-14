"""Investor notes: what a seasoned investor looks for in an offer document, read by code (no AI) from the tables and sentences that SEBI's ICDR rules make
every red herring prospectus print, whatever words each document uses for them.

- Tables of figures by period (the KPI table, and the tables in the risk factors) are read row by row: a label, an optional unit, then one figure per column.
  The columns come from the header lines above the table ('Fiscal 2026', 'March 31, 2026', 'September 30, 2025', or bare years under 'For the six months'
  and 'Financial Year'), and a row is kept only when its figures match the columns one to one. Known metrics (asset quality, capital, margins, how much of
  the book is unsecured, losses on guarantees, a subsidiary's share, attrition ...) are picked from the rows by their labels.
- The valuation lines of the Basis for Offer Price chapter: the industry P/E and P/B (highest, lowest, average), the net asset value per share, and the
  weighted average cost of acquisition (recent primary and secondary transactions, the selling shareholders over one year, 18 months and three years).
- The selling shareholders' average cost of acquisition, the shares outstanding before the offer, bonus issues and splits, whether there is a promoter,
  the summary table of outstanding litigation, the first risk factors in the order the document prints them, and sentences about regulators' inspections,
  suspensions, penalties, defaults and auditors' remarks (quoted with their page).

Every figure is printed in the document on the page given; anything worked out from it (a multiple of the price band, a market value, a growth rate) is
computed here by code with Decimal and labelled as such. Nothing found means nothing shown: no figure is guessed."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.research.ipo import documents as D

NOTES_VERSION = "ipo-notes-4"

_MON = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_MON_NAME = {v: k.capitalize() for k, v in _MON.items()}
_VALUE_TOKEN = re.compile(r"^(?:\(?[-–]?\d[\d,]*(?:\.\d+)?\)?%?|nil|n\.?a\.?|[-–—])$", re.I)
_FOOTNOTE_TAIL = re.compile(r"(?<=[\w)”\"'’])\s?\((?:\d{1,2}|[a-z]|[ivx]{1,4})\)$")
_MONEY_UNIT = re.compile(r"(?:₹|rs\.?|inr)\s*(?:in\s+)?(million|crores?|lakhs?|billion)|in\s+(?:₹|rs\.?|inr)\s*(million|crores?|lakhs?|billion)", re.I)


def _dec(token: str) -> Decimal | None:
    t = token.strip().replace("–", "-").replace("—", "-")
    if not t or t.lower().strip(".") in {"nil", "na", "n.a", "-"}:
        return None
    neg = (t.startswith("(") and t.endswith(")")) or t.startswith("-")
    t = t.strip("()%").lstrip("-").replace(",", "")
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    return -d if neg else d


def _s(d: Decimal | None, places: int | None = None) -> str | None:
    if d is None:
        return None
    if places is not None:
        d = d.quantize(Decimal(1).scaleb(-places))
    return format(d.normalize(), "f") if places is None else format(d, "f")


# --- table rows by period ----------------------------------------------------------------------------------------------

@dataclass
class Period:
    key: str          # 'FY2026', or '2026-09' for a part year ending September 2026
    label: str        # 'FY26', 'Sep 2026'
    kind: str         # 'fy' or 'part'


@dataclass
class Row:
    label: str
    unit: str          # 'cr' (converted to ₹ crore), '%', or '' (a count or ratio as printed)
    values: list[Decimal | None]
    periods: list[Period]
    page: int
    raw_unit: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"label": self.label, "unit": self.unit, "page": self.page,
                "values": [{"period": p.key, "label": p.label, "value": _s(v)} for p, v in zip(self.periods, self.values)]}


def _split_row(line: str) -> tuple[str, list[str]] | None:
    """A table row split into its label and the run of figures it ends with; None when it does not end with two figures or more."""
    toks = line.replace(" ", " ").split()
    vals: list[str] = []
    while toks and _VALUE_TOKEN.match(toks[-1]):
        vals.insert(0, toks.pop())
    if len(vals) < 2 or not toks or not any(ch.isalpha() for ch in " ".join(toks)):
        return None
    if all(_dec(v) is None for v in vals) or any(v.endswith(",") or re.fullmatch(r"(?:19|20)\d\d", v) for v in vals):
        return None                                    # a header of dates ('March 31, 2026 2025'), not a row
    return " ".join(toks), vals


_MONTH_WORD = re.compile(r"\b(january|february|march|april|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec)\b\.?"
                         r"|\b(may)\.?(?=\s*\d)", re.I)


def _paired_dates(block: list[str], n: int) -> list[Period] | None:
    """Columns of a header whose dates are wrapped over lines ('June 30, 2026 ... March 31,' over '2024', or 'As at June' over '30, 2026'): when the block
    names exactly ``n`` month names and ``n`` years, the k-th month goes with the k-th year (wrapping moves both the same way). A March date is a full year,
    any other month a part year; part years come first unless the header lines say otherwise. None when the counts do not match."""
    text = " ".join(x.strip() for x in block)
    if D._FISCAL_TOKEN.search(text):
        return None
    months = [(m.group(1) or m.group(2))[:3].lower() for m in _MONTH_WORD.finditer(text)]
    years = [int(m.group(0)) for m in D._BARE_YEAR.finditer(text)]
    if len(months) != n or len(years) != n or n < 2:
        return None
    cols = list(zip(months, years))
    if len(set(cols)) != n:
        return None
    parts = [Period(f"{y}-{_MON[mo]:02d}", f"{_MON_NAME[_MON[mo]]} {y}", "part") for mo, y in cols if mo != "mar"]
    fys = [Period(f"FY{y}", f"FY{str(y)[2:]}", "fy") for mo, y in cols if mo == "mar"]
    if not fys:
        return None                                    # only part years: an ordinary row of dates, left to the rules below
    first = D._stubs_first(block)
    return parts + fys if (True if first is None else first) else fys + parts


def _periods_of(block: list[str], n: int) -> list[Period] | None:
    """The ``n`` columns a header block names, in printed order; None when they cannot be told one to one."""
    text = " ".join(x.strip() for x in block)
    if not text:
        return None
    paired = _paired_dates(block, n)
    if paired is not None:
        return paired
    fy: list[int] = []
    for m in D._FISCAL_TOKEN.finditer(text):
        y = m.group(1)
        fy.append(2000 + int(y) if len(y) == 2 else int(y))
    fy += [int(m.group(1) or m.group(2)) for ln in block for m in D._MARCH_DATE.finditer(ln)]   # per line: 'As of March 31,' over a line of bare years names no year
    fy_cols: list[int] = []
    for y in fy:
        if y not in fy_cols:
            fy_cols.append(y)
    part_month = next((m.group(0)[:3].lower() for m in D._OTHER_MONTH.finditer(text)), None)
    has_part = bool(D._STUB_WORDS.search(text) or part_month)
    years = [int(m.group(0)) for m in D._BARE_YEAR.finditer(text)]

    def fy_p(y: int) -> Period:
        return Period(f"FY{y}", f"FY{str(y)[2:]}", "fy")

    def part_p(y: int) -> Period:
        mon = _MON.get(part_month or "", 0)
        return Period(f"{y}-{mon:02d}" if mon else f"{y}-part", f"{_MON_NAME[mon]} {y}" if mon else f"Part {y}", "part")

    if not has_part:
        if len(fy_cols) == n:
            return [fy_p(y) for y in fy_cols]
        if re.search(r"march|fiscal|financial year|year ended|\bfy", text, re.I) and len(years) == n and len(set(years)) == n:
            return [fy_p(y) for y in years]
        return None
    if fy_cols:
        rest = list(years)
        for y in fy:
            if y in rest:
                rest.remove(y)
        if len(fy_cols) + len(rest) != n or not rest:
            return None
        parts = [part_p(y) for y in rest]
        fys = [fy_p(y) for y in fy_cols]
    else:
        if len(years) != n:
            return None
        groups: list[list[int]] = [[years[0]]]
        for y in years[1:]:
            if y >= groups[-1][-1]:
                groups.append([y])
            else:
                groups[-1].append(y)
        if len(groups) != 2:
            return None
        first = D._stubs_first(block)
        part_first = True if first is None else first
        part_years, fy_years = (groups[0], groups[1]) if part_first else (groups[1], groups[0])
        named = len(D._OTHER_MONTH.findall(text))           # 'ended June ended June' over a wrapped year line: two part years, whatever order the years print in
        if named and len(groups[0]) != len(groups[1]) and named in (len(groups[0]), len(groups[1])):
            part_years, fy_years = (groups[0], groups[1]) if len(groups[0]) == named else (groups[1], groups[0])
        parts, fys = [part_p(y) for y in part_years], [fy_p(y) for y in fy_years]
    first = D._stubs_first(block)
    return parts + fys if (True if first is None else first) else fys + parts


def _unit_of(label: str, vals: list[str]) -> tuple[str, str, str]:
    """(clean label, unit, money unit as printed) of a row: '%' when the label or figures say so, 'cr' for rupee amounts with a stated unit."""
    low = label.lower()
    money = _MONEY_UNIT.search(label)
    pct = any(v.endswith("%") for v in vals) or bool(re.search(r"\(\s*(?:in\s*)?%|\bin %|\s%$|as a %|% of\b|percentage|ratio\b.*%", low))
    clean = _MONEY_UNIT.sub("", label)
    clean = re.sub(r"\(\s*(?:in\s*)?%[^)]*\)|\bin\s*%|\(\s*\)|\s%$|\bNos\.?$|\bnumber$", "", clean, flags=re.I)
    while True:
        new = _FOOTNOTE_TAIL.sub("", clean.strip())
        new = re.sub(r"\((?:[A-Z](?:\s*[=+\-/]\s*[A-Z])*)\)$", "", new.strip())      # '(A)', '(C=A+B)', '(D=A/C)'
        if new == clean.strip():
            break
        clean = new
    clean = re.sub(r"\s{2,}", " ", clean).strip(" -–:,")
    if pct:
        return clean, "%", ""
    if money:
        return clean, "cr", (money.group(1) or money.group(2)).lower()
    return clean, "", ""


def table_rows(pages: list[str], page_nos: list[int]) -> list[Row]:
    """Every row of a table by period on these pages whose figures match the table's columns one to one."""
    out: list[Row] = []
    for pno in page_nos:
        if not 1 <= pno <= len(pages):
            continue
        punit = D.page_unit(pages[pno - 1])
        lines = pages[pno - 1].splitlines()
        cur: tuple[list[Period], int, int] | None = None      # columns, figure count, index of the table's last row
        last_data = -1
        i = 0
        while i < len(lines):
            got = _split_row(lines[i])
            if got is None:
                i += 1
                continue
            label, vals = got
            n = len(vals)
            j = i + 1                                          # a label carried onto the next line: '(in ₹ million)', '(“PDF”)(6)', 'Subsidiary (in ₹ million)'
            while j < len(lines) and j <= i + 2 and _split_row(lines[j]) is None:
                nxt = lines[j].strip()
                if not nxt or len(nxt) > 70 or re.search(r"\d[\d,]*\.\d", nxt) or re.match(r"^(?:\(\d{1,2}\)|\d{1,2}\)|\*|#|\^|notes?\b)\s*[A-Za-z]", nxt, re.I):
                    break
                if label.count("(") > label.count(")") or nxt[:1] in "(“\"" or nxt[:1].islower() or re.search(r"\((?:in\b|₹|%)", nxt) or len(nxt.split()) <= 3:
                    label = f"{label} {nxt}"
                    j += 1
                else:
                    break
            periods = None
            if cur and cur[1] == n and i - cur[2] <= 4:
                periods = cur[0]
            else:
                start = max(last_data + 1, i - 12)
                block = [x for x in lines[start:i] if x.strip()]
                for k in range(1, len(block) + 1):          # the nearest header lines that name the columns one to one
                    periods = _periods_of(block[-k:], n)
                    if periods is not None:
                        break
                if periods is None and cur and cur[1] == n and i - cur[2] <= 8:
                    periods = cur[0]
            last_data = j - 1
            if periods is None or any(re.fullmatch(r"(?:19|20)\d\d", v) for v in vals):
                i = j
                continue
            cur = (periods, n, j - 1)
            clean, unit, money = _unit_of(label, vals)
            nums = [_dec(v) for v in vals]
            if unit == "cr":
                nums = [D.to_crore(v, money) if v is not None else None for v in nums]
            if clean and len(clean) >= 3:
                out.append(Row(clean, unit, nums, periods, pno, money, {"page_unit": punit} if punit and not unit else {}))
            i = j
    return out


# --- known metrics, picked by label ------------------------------------------------------------------------------------

METRICS: dict[str, tuple[str, str, str]] = {
    # key: (label pattern, unit wanted: '%', 'cr' or '' for any, name shown)
    "aum": (r"^(?:total )?(?:assets under management|aum)(?: \(.{0,12}\))?$", "cr", "Assets under management (AUM)"),
    "gross_loans": (r"^(?:total )?gross loans|^loan book|^gross advances|^total advances", "cr", "Gross loans"),
    "disbursements": (r"^(?:total )?disbursements?(?: ?-? ?overall)?$", "cr", "Disbursements"),
    "gs3_amount": (r"^gross (?:stage ?(?:3|iii)|npa|non-performing)", "cr", "Gross stage 3 / NPA"),
    "gs3_ratio": (r"gross (?:stage ?(?:3|iii)|npa|non-performing)|\bgnpa\b", "%", "Gross stage 3 / NPA ratio"),
    "ns3_ratio": (r"net (?:stage ?(?:3|iii)|npa|non-performing)|\bnnpa\b", "%", "Net stage 3 / NPA ratio"),
    "pcr": (r"provision coverage", "%", "Provision coverage"),
    "crar": (r"\bcrar\b|capital (?:to risk|adequacy)", "%", "Capital adequacy (CRAR)"),
    "tier1": (r"tier[ -]?(?:i|1)\b", "%", "Tier I capital"),
    "nim": (r"net interest margin|\bnim\b", "%", "Net interest margin"),
    "credit_cost": (r"credit cost|cost of risk|impairment.*(?:average|aum|loans)", "%", "Credit cost"),
    "cost_of_funds": (r"cost of (?:funds|borrowings?)", "%", "Cost of borrowing"),
    "unsecured_share": (r"unsecured", "%", "Unsecured share of the book"),
    "offbook_share": (r"managed aum|off-?book", "%", "Off-book share of AUM"),
    "guarantee_losses": (r"(?:loss|losses) on (?:default loss )?guarantees?|guarantees? (?:settled|invoked)|\bfldg\b.*(?:paid|loss|settled)", "cr",
                         "Losses paid on default guarantees"),
    "subsidiary_revenue_share": (r"(?:contribution|share) of (?:our )?(?:material )?subsidiar.*(?:revenue|income)", "%", "Subsidiary's share of revenue"),
    "subsidiary_profit_share": (r"(?:contribution|share) of (?:our )?(?:material )?subsidiar.*profit", "%", "Subsidiary's share of profit"),
    "finance_costs": (r"^finance costs?$", "cr", "Finance costs"),
    "current_borrowings_share": (r"^current borrowings.*(?:%|percentage)", "%", "Borrowings due within a year"),
    "roa": (r"return on (?:average )?(?:total )?(?:assets|aum)|\broa\b|roaaum", "%", "Return on assets"),
    "roe": (r"^(?:adjusted )?return on (?:average )?(?:equity|net worth)|\broe\b|\bronw\b", "%", "Return on equity"),
    "ebitda_margin": (r"ebitda margin", "%", "EBITDA margin"),
    "pat_margin": (r"(?:pat|profit after tax|net profit) margin", "%", "Profit margin"),
    "attrition": (r"attrition", "%", "Employee attrition"),
    "top_customers": (r"top (?:\d+|one|five|ten|three) customers?|largest customers?", "%", "Top customers' share of revenue"),
    "top_suppliers": (r"top (?:\d+|one|five|ten|three) suppliers?|largest suppliers?", "%", "Top suppliers' share of purchases"),
    "marketing": (r"advertis|marketing|business promotion|brand (?:building|promotion)", "cr", "Advertising and marketing"),
    "acquisition_cost": (r"customer acquisition cost|\bcac\b", "", "Customer acquisition cost"),
    "capacity_utilisation": (r"capacity utili[sz]ation", "%", "Capacity use"),
    "order_book": (r"order book|backlog", "cr", "Order book"),
    "profit": (r"^(?:restated )?(?:net )?profit (?:after tax|for the (?:period|year)(?:\s*/\s*(?:period|year))?)(?: \(pat\))?$|^pat$", "cr", "Profit after tax"),
    "revenue": (r"^(?:total )?revenue from operations\b|^total income\b", "cr", "Revenue / total income"),
    "debt_equity": (r"debt[ -]?(?:to[ -]?)?equity|debt ?/ ?equity|gearing", "", "Debt to equity"),
    "working_capital_days": (r"working capital (?:days|cycle)|cash conversion cycle|net working capital days", "", "Working capital days"),
    "exceptional": (r"^exceptional items?", "cr", "Exceptional items"),
    "secured_share": (r"(?<!un)secured loans?\b.*(?:%|aum|book)|(?<!un)secured (?:share|portion)", "%", "Secured share of the book"),
    "onbook_share": (r"on-?book.*(?:percentage|% of|of total aum)", "%", "On-book share of AUM"),
    "impairment": (r"^impairment (?:on|of) financial|^impairment (?:losses|allowance)|^provisions? (?:and|&) write-?offs|^(?:expected )?credit (?:loss|impairment)", "cr",
                   "Impairment on loans"),
    "interest_income": (r"^interest (?:income )?on loans|^interest income(?: on loans)?$", "cr", "Interest on loans"),
    "goodwill": (r"^goodwill(?: on consolidation)?$", "cr", "Goodwill"),
    "intangibles": (r"^(?:other )?intangible assets$", "cr", "Intangible assets"),
}


def _pick(rows: list[Row]) -> dict[str, Row]:
    out: dict[str, Row] = {}
    for key, (pat, unit, _name) in METRICS.items():
        for r in rows:
            low = r.label.lower().replace("’", "'")
            if key == "unsecured_share" and "secured loans" in low and "unsecured" not in low:
                continue
            if key == "current_borrowings_share" and "non-current" in low:
                continue
            if key == "gs3_amount" and r.unit == "" and not r.extra.get("page_unit"):
                continue
            if re.search(pat, low) and (not unit or r.unit == unit):
                out[key] = r
                break
            if unit == "cr" and r.unit == "" and r.extra.get("page_unit") and re.search(pat, low):     # the page states the unit: '(₹ in million)'
                vals = [D.to_crore(v, r.extra["page_unit"]) if v is not None else None for v in r.values]
                out[key] = Row(r.label, "cr", vals, r.periods, r.page, r.extra["page_unit"])
                break
    return out


def _latest(row: Row, kind: str) -> tuple[Period, Decimal] | None:
    for p, v in zip(row.periods, row.values):
        if p.kind == kind and v is not None:
            return p, v
    return None


def _same_kind(row: Row, kind: str) -> list[tuple[Period, Decimal]]:
    return sorted([(p, v) for p, v in zip(row.periods, row.values) if p.kind == kind and v is not None], key=lambda t: t[0].key, reverse=True)


def _growth(row: Row) -> tuple[Period, Period, Decimal] | None:
    """Growth from the same part year a year earlier when the table prints two part years, else from the year before (as a fraction)."""
    for kind in ("part", "fy"):
        pts = _same_kind(row, kind)
        if len(pts) >= 2 and pts[1][1] > 0:
            return pts[0][0], pts[1][0], pts[0][1] / pts[1][1] - 1
    return None


# --- valuation lines of the Basis for Offer Price chapter ----------------------------------------------------------------

_NUM = r"(\d[\d,]*(?:\.\d+)?)"


def _range_lines(pages: list[str], nos: list[int]) -> list[tuple[int, str]]:
    return [(p, ln) for p in nos if 1 <= p <= len(pages) for ln in pages[p - 1].splitlines()]


def _industry_multiples(lines: list[tuple[int, str]]) -> dict[str, Any]:
    """'Industry Peer Group P/E ratio' then 'Highest 73.16 / Lowest 15.34 / Average 36.61' (and the same for P/B)."""
    out: dict[str, Any] = {}
    which: str | None = None
    for i, (pno, ln) in enumerate(lines):
        low = ln.lower()
        if re.search(r"industry.{0,30}p\s*/\s*e|p\s*/\s*e.{0,30}industry|price\s*(?:to|/)\s*earnings?.{0,30}industry|industry.{0,30}price\s*(?:to|/)\s*earnings?", low):
            which = "pe"
        elif re.search(r"industry.{0,30}p\s*/\s*b|p\s*/\s*b.{0,30}industry|price\s*(?:to|/)\s*book.{0,30}industry|industry.{0,30}price\s*(?:to|/)\s*book", low):
            which = "pb"
        if which is None:
            continue
        m = re.match(r"^\s*(highest|lowest|average|industry (?:average|composite)|simple average|median)\b[^\d\n]{0,30}" + _NUM + r"\s*x?(?:\s+[A-Za-z].*)?$", ln, re.I)
        if m:
            k = "high" if m.group(1).lower() == "highest" else "low" if m.group(1).lower() == "lowest" else "avg"
            bucket = out.setdefault(f"industry_{which}", {"page": pno})
            if k not in bucket:
                bucket[k] = _s(_dec(m.group(2)))
            if k == "avg":
                which = None
    return {k: v for k, v in out.items() if "avg" in v or "high" in v}


def _nav(lines: list[tuple[int, str]]) -> dict[str, Any] | None:
    """The first dated net asset value per share after the 'Net Asset Value' heading: 'As on September 30, 2026 78.45'."""
    on = False
    for pno, ln in lines:
        if re.search(r"net asset value|\bnav\b", ln, re.I):
            on = True
            continue
        if not on:
            continue
        m = re.search(r"(?:as (?:on|at|of)|for the|period ended|year ended)?\s*(" + D._ANY_DATE.pattern + r"|fiscal\s*\d{4})[^\d\n]{0,10}" + _NUM + r"\s*$", ln, re.I)
        if m:
            v = _dec(m.group(m.lastindex or 1))
            if v is not None and v > 0:
                return {"value": _s(v), "as_of": m.group(1).strip(), "page": pno}
        if re.search(r"comparison|accounting ratios|peer", ln, re.I):
            on = False
    return None


def _waca(lines: list[tuple[int, str]]) -> dict[str, Any]:
    """Weighted average cost of acquisition lines: of primary issuances and secondary transactions (with 'Based on ...' when the last five transactions are
    shown instead), and the selling shareholders' over the last one year, 18 months and three years."""
    out: dict[str, Any] = {}
    flat = [(p, ln.strip()) for p, ln in lines]
    for i, (pno, ln) in enumerate(flat):
        low = ln.lower()
        for kind in ("primary", "secondary"):
            if re.search(rf"(?:weighted average cost of acquisition of|based on)\s+(?:the\s+)?{kind}", low):
                m = re.search(r"(?:issuances?|transactions?|sale|acquisitions?)\)?\s+(nil|na|n\.a\.|" + _NUM + r")\b", ln, re.I)
                if m:
                    v = _dec(m.group(1))
                    key = f"{kind}_waca"
                    if v is not None and (key not in out or out[key].get("value") is None):
                        out[key] = {"value": _s(v), "page": pno}
                    elif key not in out:
                        out[key] = {"value": None, "page": pno}
        m = re.match(r"^(?:last|preceding)\s+(one|1|eighteen|18|three|3)\s+(years?|months?)\b", low)
        if m:
            span = {"one": "1y", "1": "1y", "eighteen": "18m", "18": "18m", "three": "3y", "3": "3y"}[m.group(1)]
            text = ln[m.end():] + " " + (flat[i + 1][1] if i + 1 < len(flat) else "")
            v = re.search(r"(?<![\d,.])" + _NUM + r"(?![\d,])|\bnil\b", re.sub(r"^\D*?(?:prospectus|offer document|rhp|drhp)\b", "", text, flags=re.I), re.I)
            if v and f"selling_waca_{span}" not in out:
                out[f"selling_waca_{span}"] = {"value": _s(_dec(v.group(1))) if v.group(1) else None, "page": pno}
    return out


def _selling_costs(pages: list[str]) -> list[dict[str, Any]]:
    """The selling shareholders' average cost of acquisition per share: 'Name ... number of shares  average cost'."""
    out: list[dict[str, Any]] = []
    for pno, text in enumerate(pages, start=1):
        low = text.lower()
        at = low.find("average cost of acquisition")
        if at < 0 or "selling shareholder" not in low:
            continue
        lines = text.splitlines()
        start = None
        for i, ln in enumerate(lines):
            l2 = ln.lower()
            if "average cost of acquisition" in l2 and ("selling shareholder" in l2 or "name of the" in l2 or i + 1 < len(lines) and "selling shareholder" in lines[i + 1].lower()):
                start = i
            if start is not None and "name of the" in l2 and "selling shareholder" in l2:
                start = i
                break
        if start is None:
            continue
        rows: list[dict[str, Any]] = []
        body = lines[start + 1:start + 60]
        row_re = re.compile(r"^\s*(?:\d{1,2}\.?\s+)?(.{3,}?)\s+(\d{1,3}(?:,\d{2,3})+|\d{4,})\s+(\d[\d,]*\.\d{1,2}|nil|\d{1,4})\s*$", re.I)

        def as_row(x: str) -> re.Match[str] | None:
            m = row_re.match(x)
            return m if m and re.search(r"[A-Za-z]{3}", m.group(1)) and not re.search(r"number of|average cost|face value", m.group(1), re.I) else None

        def name_part(x: str) -> bool:
            t = x.strip()
            return bool(t) and not re.search(r"\d", t) and len(t) < 60 and not re.search(r"\bshares?\b|acquisition|\(in |number|name of|particulars", t, re.I)
        last, joined, prefix = -2, False, ""
        for k, ln in enumerate(body):
            if rows and (re.match(r"^\s*(?:\*|#|notes?\b|\^)", ln, re.I) or re.match(r"^\s*\d{1,3}\.\s+[A-Z][^\d]*$", ln)):
                break
            m = as_row(ln)
            if m is None:
                if name_part(ln) and k + 1 < len(body) and as_row(body[k + 1]):
                    prefix = ln.strip()                                 # a name wrapped over two lines, its figures on the second
                elif rows and k == last + 1 and not joined and name_part(ln):
                    rows[-1]["name"] = f"{rows[-1]['name']} {ln.strip()}"[:140]       # a name carried onto the next line
                    joined = True
                continue
            name = f"{prefix} {m.group(1).strip()}".strip() if prefix else m.group(1).strip()
            close = name.find(")")
            closes_first = 0 < close and ("(" not in name or close < name.find("("))
            if rows and rows[-1]["name"].count("(") > rows[-1]["name"].count(")") and closes_first:
                rows[-1]["name"] = f"{rows[-1]['name']} {name[:close + 1]}"[:140]     # the end of the previous name, wrapped onto this row: 'Housing / Finance Limited) Kariba'
                name = name[close + 1:].strip()
            last, joined, prefix = k, False, ""
            rows.append({"name": name[:140], "shares": int(m.group(2).replace(",", "")), "avg_cost": _s(_dec(m.group(3))), "page": pno})
        if len(rows) >= 1:
            out = rows
            break
    return out[:20]


# --- facts from sentences ----------------------------------------------------------------------------------------------

def _pre_offer_shares(pages: list[str], sections: dict[str, dict[str, int]]) -> dict[str, Any] | None:
    nos = [p for k in ("the_offer", "offer_summary", "capital_structure") if k in sections
           for p in range(sections[k]["from_page"], min(sections[k]["to_page"], sections[k]["from_page"] + 8) + 1)] or list(range(1, min(len(pages), 60) + 1))
    pat = re.compile(r"equity shares (?:of face value of ₹\s?[\d.]+ each )?(?:outstanding|issued,? subscribed and paid[- ]up) (?:prior to|before) the (?:offer|issue)"
                     r"[^\d\[]{0,60}([\d,]{6,})", re.I)
    before = re.compile(r"([\d,]{6,})\s+equity shares (?:of face value of ₹\s?[\d.]+ each )?(?:outstanding|issued,? subscribed and paid[- ]up) (?:prior to|before) the (?:offer|issue)", re.I)
    for p in nos:
        flat = re.sub(r"\s+", " ", pages[p - 1])
        for m in (pat.search(flat), before.search(flat)):
            if m:
                n = int(m.group(1).replace(",", ""))
                if n >= 100_000:
                    return {"value": n, "page": p}
    return None


def _corporate_actions(pages: list[str], nos: list[int]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in nos:
        flat = re.sub(r"\s+", " ", pages[p - 1])
        for m in re.finditer(r"bonus (?:issue|equity shares|shares)?[^.]{0,80}?(?:in the )?(?:ratio|proportion) of\s*(\d+\s*:\s*\d+)", flat, re.I):
            k = "bonus " + m.group(1).replace(" ", "")
            if k not in seen:
                seen.add(k)
                out.append({"kind": "bonus", "ratio": m.group(1).replace(" ", ""), "page": p})
        for m in re.finditer(r"face value of (?:₹|rs\.?)\s?(\d+)[^.]{0,60}?sub-?divided into[^.]{0,60}?face value of (?:₹|rs\.?)\s?(\d+)", flat, re.I):
            k = f"split {m.group(1)}-{m.group(2)}"
            if k not in seen:
                seen.add(k)
                out.append({"kind": "split", "from": m.group(1), "to": m.group(2), "page": p})
    return out[:4]


_NO_PROMOTER = re.compile(r"(?:do|does) not have (?:an? )?identifiable promoters?|professionally managed company (?:and|with) (?:does not have|no) (?:an? )?promoters?", re.I)


def _no_promoter(pages: list[str]) -> int | None:
    for p, text in enumerate(pages, start=1):
        if _NO_PROMOTER.search(re.sub(r"\s+", " ", text)):
            return p
    return None


_LIT_COLS = [("civil", r"\bmaterial\b|\bcivil\b|other pending"), ("criminal", r"\bcriminal"), ("regulatory", r"\baction|\bstatutory|\bregulatory"),
             ("disciplinary", r"\bdisciplinary"), ("tax", r"\btax"), ("amount", r"\baggregate|\bamount")]
_LIT_ROW = re.compile(r"^\s*(by|against)\b\s*((?:the|our)\b)?\s*(.*)$", re.I)
_LIT_HEAD = re.compile(r"^\s*(?:name of|category of|particulars|nature of|type of|entity|s\.?\s?no)", re.I)
_LIT_VAL = re.compile(r"nil|na|n\.a\.?|-|–|\d[\d,]*(?:\.\d+)?", re.I)


def _lit_columns(head_lines: list[str]) -> list[str]:
    """The table's columns in printed order. Each column is placed where its heading word first appears: on the earliest header line, then by position
    along that line (a header wraps a column's words over lines, but each column's first word sits on the top lines in order)."""
    found: list[tuple[int, int, str]] = []
    for key, pat in _LIT_COLS:
        for li, ln in enumerate(head_lines):
            m = re.search(pat, ln, re.I)
            if m:
                found.append((li, m.start(), key))
                break
    return [k for _li, _pos, k in sorted(found)]


def _litigation(pages: list[str], sections: dict[str, dict[str, int]]) -> dict[str, Any] | None:
    """The summary table of outstanding litigation: one row per 'By/Against our Company (Directors, Promoters, Subsidiaries ...)' with its case counts by
    column and the aggregate amount, in ₹ crore when the header states the unit. The entity a row is about is read from its own label, from the word the
    label wraps onto the next line ('By our' over 'Company'), or from the group heading above it ('Subsidiaries' over its By/Against rows)."""
    nos = [p for k in ("litigation", "offer_summary", "risk_factors") if k in sections
           for p in range(sections[k]["from_page"], min(sections[k]["to_page"], sections[k]["from_page"] + (60 if k == "risk_factors" else 6)) + 1)]
    nos = [p for p in dict.fromkeys(nos) if 1 <= p <= len(pages)]
    nos += [p for p, t in enumerate(pages, start=1) if p not in nos and re.search(r"summary (?:table )?of outstanding litigation", t, re.I)]
    for p in nos:
        lines = pages[p - 1].splitlines()
        rows_at: list[tuple[int, list[str], str, str]] = []           # line, figures, 'By our' / 'Against the', label words
        for i, ln in enumerate(lines):
            m = _LIT_ROW.match(ln)
            if not m:
                continue
            toks = (m.group(3) or "").split()
            vals: list[str] = []
            while toks and _LIT_VAL.fullmatch(toks[-1]):
                vals.insert(0, toks.pop())
            if len(vals) >= 3:
                rows_at.append((i, vals, f"{m.group(1).capitalize()} {(m.group(2) or 'our').lower()}", " ".join(toks)))
        if len(rows_at) < 2:
            continue
        first = rows_at[0][0]
        heads = [i for i in range(max(0, first - 25), first) if _LIT_HEAD.match(lines[i])]
        start = heads[0] if heads else max(0, first - 12)
        head_lines = lines[start:first]
        cols = _lit_columns(head_lines)
        unit = D.page_unit(" ".join(head_lines)) or D.page_unit(pages[p - 1])
        row_lines = {i for i, *_ in rows_at}
        rows: list[dict[str, Any]] = []
        group = ""
        prev_end = first
        for n_row, (i, vals, side, words) in enumerate(rows_at):
            between = [lines[k].strip() for k in range(prev_end, i) if lines[k].strip() and k not in row_lines]
            if between:                                     # a group heading ('Subsidiaries', 'Key Managerial Personnel (KMPs)') above this row
                group = between[-1]
            entity = words
            nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
            nxt_row = rows_at[n_row + 1][0] if n_row + 1 < len(rows_at) else None
            consumed = i + 1
            if not entity and nxt and i + 1 != nxt_row and len(nxt.split()) <= 6 and not re.search(r"\d", nxt) and not nxt.startswith(("*", "^", "#")):
                entity = nxt                                # 'By our' over 'Company'
                consumed = i + 2
            entity = entity or group
            prev_end = consumed
            if not entity and not group:
                continue
            row: dict[str, Any] = {"who": f"{side} {entity}".strip()[:80]}
            if len(vals) == len(cols):
                for k, v in zip(cols, vals):
                    d = _dec(v)
                    if k == "amount":
                        row["amount_cr"] = _s(D.to_crore(d, unit) if d is not None and unit else d) if d is not None else None
                    else:
                        row[k] = int(d) if d is not None else 0
            else:
                row["cases"] = sum(int(_dec(v) or 0) for v in vals[:-1])
            rows.append(row)
        if rows:
            return {"rows": rows, "page": p, "unit": "crore" if unit else None, "columns": [c for c in cols if c != "amount"]}
    return None


_RISK_NUM = re.compile(r"^\s*(\d{1,3})\.\s+([A-Z“\"‘'].+)$")


def _risk_headings(pages: list[str], sections: dict[str, dict[str, int]], *, top: int = 12) -> dict[str, Any] | None:
    """The risk factors in the order the document prints them (ICDR asks for the most material first): numbered headings 1, 2, 3 ... each read to the line
    that ends its sentence."""
    rng = sections.get("risk_factors")
    if not rng:
        return None
    heads: list[dict[str, Any]] = []
    want = 1
    for p in range(rng["from_page"], rng["to_page"] + 1):
        lines = pages[p - 1].splitlines()
        i = 0
        while i < len(lines):
            m = _RISK_NUM.match(lines[i])
            if m and int(m.group(1)) == want:
                text = m.group(2).strip()
                k = i + 1
                while not re.search(r"[.?]\s*$", text) and k < len(lines) and k <= i + 5:
                    text += " " + lines[k].strip()
                    k += 1
                if len(text) >= 25 and len(text.split()) >= 5:
                    if len(heads) < top:
                        heads.append({"n": want, "text": re.sub(r"\s+", " ", text)[:400], "page": p})
                    want += 1
                i = k
                continue
            i += 1
    return {"first": heads, "count": want - 1} if heads else None


_SENTENCE_RULES: list[tuple[str, str, str, str]] = [
    # (key, level, what it is, pattern on one sentence)
    ("regulator_inspection", "amber", "A regulator's inspection found issues",
     r"(?:rbi|reserve bank|sebi|irdai|nhb|pfrda|regulator)[^.]{0,200}inspection[^.]{0,250}(?:observ|deficienc|non-?complian|lapse|shortcoming|irregular|adverse)"
     r"|inspection[^.]{0,120}(?:rbi|reserve bank|sebi|irdai|nhb)[^.]{0,200}(?:observ|deficienc|non-?complian|lapse|shortcoming|irregular|adverse)"),
    ("suspension", "amber", "Trading or a licence was suspended", r"\bsuspended\b[^.]{0,120}(?:by|bse|nse|rbi|sebi|exchange)|(?:bse|nse|rbi|sebi|exchange)[^.]{0,80}\bsuspended\b"),
    ("penalty", "amber", "A penalty or fine was paid", r"(?:penalty|fine|compounding fee)[^.]{0,60}(?:of|amounting to)\s*(?:₹|rs\.?|inr)\s?[\d,.]+"),
    ("show_cause", "amber", "A show cause notice was received", r"show[- ]cause notice"),
    ("default", "red", "A delay or default in repaying borrowings", r"(?:delay(?:s|ed)?|default(?:s|ed)?)\s+(?:in|on)\s+(?:the\s+)?(?:re)?payment of (?:principal|interest|dues|borrowings|loans)"),
    ("auditor", "red", "The auditors' report carries a qualification or remark", r"qualified opinion|adverse opinion|emphasis of matter|disclaimer of opinion"),
    ("fraud", "amber", "Fraud cases are reported", r"(?:\d+|several|certain) (?:instances|cases|incidents) of (?:fraud|frauds)|frauds? (?:amounting|aggregating) to"),
    ("perquisite", "amber", "The company paid tax on someone's behalf", r"perquisite tax"),
    ("negative_cash", "amber", "Cash flow from operations was negative", r"negative (?:net )?cash flows? (?:from|in|used in) operating"),
    ("paid_report", "info", "The industry report was paid for by the company", r"(?:commissioned and paid for|paid for and commissioned|paid for) by (?:our company|the company|us)\b"),
    ("funds_to_subsidiary", "info", "New money goes into a subsidiary",
     r"(?:investment in|infusion of (?:capital|funds) (?:in|into)|augment\w* (?:the )?capital base of|(?:capital|funds) (?:in|into))[^.]{0,60}(?:material )?subsidiar"),
    ("pledge", "red", "Promoters' shares are pledged",
     r"(?:shares?|share capital)\b[^.]{0,200}\b(?:are|is|has been|have been|stand|remain)\s+(?:pledged|encumbered)\b|\b(?:pledged|encumbered)\s+\d{1,3}(?:\.\d+)?\s?%"),
    ("investigation", "amber", "An investigating agency is looking into the company",
     r"(?:economic offences? wing|\beow\b|central bureau of investigation|\bcbi\b|enforcement directorate|serious fraud investigation office|\bsfio\b|"
     r"directorate general of gst intelligence|\bdggi\b|income tax (?:department|authorities)[^.]{0,40}(?:search|survey))[^.]{0,200}"
     r"(?:enquiry|inquiry|investigation|search|survey|summons|\bfir\b|first information report|complaint)"
     r"|(?:enquiry|inquiry|investigation)[^.]{0,30}(?:is|are|was|were|has been) (?:being )?(?:conducted|initiated|launched|ongoing)[^.]{0,60}"
     r"(?:economic offences? wing|\beow\b|\bcbi\b|enforcement directorate|\bsfio\b|police)"),
    ("share_claim", "amber", "A claim could hand part of the company to someone else",
     r"(?:issuance|issue|transfer|allot\w*)\s+(?:or (?:issuance|issue|transfer)\s+)?of\s+up to\s+\d{1,2}(?:\.\d+)?\s?%\s+of\s+(?:our|the company's|its)\s+"
     r"(?:shareholding|share capital|equity)"),
    ("foreign_revenue", "info", "Most revenue comes from outside India",
     r"\b(?:[5-9]\d|100)(?:\.\d+)?\s?%\s+of\s+(?:our\s+)?(?:total\s+)?(?:revenue|income)[^.]{0,80}(?:outside india|international|overseas|foreign|other (?:countries|geographies))"),
    ("related_party_large", "amber", "Large related-party dealings", r"related party transactions[^.]{0,80}\b(?:[2-9]\d|1\d\d)(?:\.\d+)?\s?% of (?:our )?(?:total )?(?:revenue|income|expenses)"),
]
_NEGATED = re.compile(r"\b(?:there (?:is|are|has been|have been|were|was) no|has not been|have not been|no (?:such )?(?:instances?|outstanding|penalt\w*|action|default)|"
                      r"not (?:been )?(?:subject|party) to|none of|did not|does not have any)\b", re.I)
_PLEDGE_NEG = re.compile(r"\b(?:neither|nor|not (?:been )?(?:pledged|encumbered)|free (?:from|of) (?:all )?(?:pledges?|encumbrances?)|no (?:pledge|encumbrance))\b", re.I)


_EVENT_KEYS = {"regulator_inspection", "suspension", "penalty", "show_cause", "default"}
_CONCRETE_KEYS = {"pledge", "investigation"}        # must not be a risk described in general ('any pledge ... could', 'may be subject to an enquiry')
_MAX_PER_KEY = {"pledge": 1}                                       # one fact told twice in a risk factor is one flag
_GENERIC_ONLY = re.compile(r"^\s*(?:any|if|in the event|should)\b|\b(?:could|may|might) be (?:subject|pledged)|\bcannot assure\b", re.I)
_EVENT_MARK = re.compile(r"\b(?:19|20)\d{2}\b|(?:₹|rs\.?\s|inr\s)\s?\d", re.I)       # an event says when or how much
_GENERIC = re.compile(r"\brisks? (?:primarily )?include|\bincluding all outstanding|\bcould (?:subject|result|lead)\b|\bmay (?:subject|result|lead)\b", re.I)


def _sentences(pages: list[str], nos: list[int]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    count: dict[str, int] = {}
    seen: set[str] = set()
    for p in nos:
        flat = re.sub(r"\s+", " ", " ".join(ln for ln in pages[p - 1].splitlines() if _split_row(ln) is None))     # table rows are not sentences
        for sent in re.split(r"(?<=[.;])\s+(?=[A-Z(“])", flat):
            if len(sent) < 30:
                continue
            for key, level, what, pat in _SENTENCE_RULES:
                hit = None if count.get(key, 0) >= _MAX_PER_KEY.get(key, 2) else re.search(pat, sent, re.I)
                if hit is None or _NEGATED.search(sent):
                    continue
                if key in _EVENT_KEYS and (not _EVENT_MARK.search(sent) or _GENERIC.search(sent)):
                    continue                                       # a risk described in general ('could subject us to penalties') is not an event
                if key in _CONCRETE_KEYS and _GENERIC_ONLY.search(sent):
                    continue
                if key == "pledge" and _PLEDGE_NEG.search(sent):
                    continue
                k = re.sub(r"\W+", "", sent.lower())[:120]
                if k in seen:
                    continue
                seen.add(k)
                count[key] = count.get(key, 0) + 1
                q = sent.strip()
                if len(q) > 320:                                   # a long sentence is quoted around what was found
                    a = max(0, hit.start() - 140)
                    part = q[a:a + 310]
                    part = (part.split(" ", 1)[1] if a and " " in part else part).rsplit(" ", 1)[0]
                    q = ("... " if a else "") + part + " ..."
                out.append({"key": key, "level": level, "what": what, "quote": q, "page": p})
    return out


def _doc_year(pages: list[str]) -> int | None:
    """The year the document is dated: the latest year in a date on its first pages."""
    years = [int(m.group(0)[-4:]) for t in pages[:3] for m in D._ANY_DATE.finditer(t)]
    return max(years) if years else None


_DATE_AT_START = re.compile(r"^\s*(?:\d{1,3}\.?\s+)?(" + D._ANY_DATE.pattern + r")", re.I)
_PRICE_AT = re.compile(r"(?:at|price of|issue price of|for)\s*(?:a price of\s*)?(?:₹|rs\.?|inr)\s?(\d+(?:\.\d+)?)\s*(?:each|per)", re.I)


def _cheap_allotments(pages: list[str], sections: dict[str, dict[str, int]]) -> list[dict[str, Any]]:
    """Shares allotted for under ₹1 each in the year before the document (a conversion or allotment at a token price, such as ₹0.01): from rows of the share
    capital history that start with their date, and from sentences that say so. Bonus shares (allotted for nothing) are left out."""
    year = _doc_year(pages)
    if year is None:
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    cap = _pages_of(sections, "capital_structure", 40)
    for p in range(1, len(pages) + 1):
        lines = pages[p - 1].splitlines()
        for i, ln in enumerate(lines):
            if "bonus" in ln.lower():
                continue
            m = _DATE_AT_START.match(ln) if p in cap else None
            if m and int(m.group(1)[-4:]) >= year - 1:
                rest = ln[m.end():].split()
                prices = [d for t in rest if re.fullmatch(r"0\.\d{1,4}", t) and (d := _dec(t)) is not None and d > 0]
                count = next((int(t.replace(",", "")) for t in rest if re.fullmatch(r"\d{1,3}(?:,\d{2,3})+|\d{5,}", t)), None)
                if prices and count:
                    k = f"{m.group(1)}-{count}"
                    if k not in seen:
                        seen.add(k)
                        tail = " ".join(x.strip() for x in lines[i + 1:i + 2] if not _DATE_AT_START.match(x))
                        out.append({"date": m.group(1).strip(), "shares": count, "price": _s(prices[0]), "how": re.sub(r"[\d,.]+", " ", " ".join(rest[-6:]) + " " + tail).strip()[:120],
                                    "page": p})
        flat = re.sub(r"\s+", " ", pages[p - 1])
        for sent in re.split(r"(?<=[.;])\s+(?=[A-Z(“])", flat):
            if "allot" not in sent.lower() or "bonus" in sent.lower():
                continue
            pm = _PRICE_AT.search(sent)
            dm = D._ANY_DATE.search(sent)
            if not pm or not dm or int(dm.group(0)[-4:]) < year - 1:
                continue
            price = _dec(pm.group(1))
            if price is None or not 0 < price < 1:
                continue
            cm = re.search(r"(\d{1,3}(?:,\d{2,3})+|\d{5,})\s+(?:equity )?shares", sent, re.I)
            k = f"{dm.group(0)}-{cm.group(1).replace(',', '') if cm else ''}"
            if any(k.startswith(f"{x['date']}-") and (not cm or k.endswith(str(x['shares']))) for x in out) or k in seen:
                continue
            seen.add(k)
            out.append({"date": dm.group(0), "shares": int(cm.group(1).replace(",", "")) if cm else None, "price": _s(price), "how": sent.strip()[:200], "page": p})
    return out[:6]


_TIER1_SENT = re.compile(r"tier[ -]?(?:i|1)\b(?: capital)?(?: (?:adequacy )?ratio)?[^.%]{0,60}?(\d{1,2}\.\d{1,2})\s?%", re.I)


def _capital_figures(pages: list[str], rows: list[Row]) -> list[dict[str, Any]]:
    """Every tier I capital ratio the document prints for one date, from its tables and its sentences, so that two different figures for the same date show."""
    out: list[dict[str, Any]] = []
    for r in rows:
        if re.search(METRICS["tier1"][0], r.label.lower()) and r.unit == "%":
            for p_, v in zip(r.periods, r.values):
                if v is not None:
                    out.append({"period": p_.key, "label": p_.label, "value": _s(v), "page": r.page})
    for p in range(1, len(pages) + 1):
        flat = re.sub(r"\s+", " ", " ".join(ln for ln in pages[p - 1].splitlines() if _split_row(ln) is None))
        for sent in re.split(r"(?<=[.;])\s+(?=[A-Z(“])", flat):
            hits = list(_TIER1_SENT.finditer(sent))
            if len(hits) != 1:
                continue
            near = sent[max(0, hits[0].start() - 150):hits[0].start()]
            dates = list(D._ANY_DATE.finditer(near))           # the date the sentence gives the figure for: the nearest one before it
            if not dates or re.search(r"\b(?:and|to|between|from)\b", near[dates[-1].end():dates[-1].end() + 6]):
                continue
            d = dates[-1].group(0)
            y = int(d[-4:])
            mon = next((_MON[w[:3].lower()] for w in re.findall(r"[A-Za-z]+", d) if w[:3].lower() in _MON), 0)
            key = f"FY{y}" if mon == 3 else f"{y}-{mon:02d}"
            out.append({"period": key, "label": f"FY{str(y)[2:]}" if mon == 3 else f"{_MON_NAME.get(mon, '')} {y}", "value": _s(_dec(hits[0].group(1))), "page": p})
    return out


# --- putting it together -------------------------------------------------------------------------------------------------

def _pages_of(sections: dict[str, dict[str, int]], key: str, cap: int) -> list[int]:
    r = sections.get(key)
    return list(range(r["from_page"], min(r["to_page"], r["from_page"] + cap) + 1)) if r else []


def _kpi_pages(pages: list[str], sections: dict[str, dict[str, int]]) -> list[int]:
    base = _pages_of(sections, "basis_price", 25)
    hits = [p for p in (base or range(1, len(pages) + 1)) if re.search(r"key performance indicators|\bkpis?\b", pages[p - 1], re.I)]
    out: list[int] = []
    for p in hits:
        for q in (p, p + 1, p + 2):
            if q <= len(pages) and q not in out:
                out.append(q)
    return out[:12]


def read(pages: list[str], sections: dict[str, dict[str, int]] | None = None) -> dict[str, Any]:
    """Everything above, as stored with the document's reading (facts['notes']). Figures are strings (Decimal), money in ₹ crore."""
    sections = sections if sections is not None else D.split_sections(pages)
    kpi_nos = _kpi_pages(pages, sections)
    risk_nos = _pages_of(sections, "risk_factors", 60)
    other_nos = [p for k in ("offer_summary", "summary_financials") for p in _pages_of(sections, k, 15)]
    kpi_rows = table_rows(pages, kpi_nos)
    mdna_nos = _pages_of(sections, "mdna", 40)
    rows = kpi_rows + table_rows(pages, [p for p in dict.fromkeys(risk_nos + other_nos + mdna_nos) if p not in kpi_nos])
    picked = _pick(rows)
    basis = _range_lines(pages, _pages_of(sections, "basis_price", 25) or list(range(1, len(pages) + 1)))
    offer = _range_lines(pages, [p for k in ("offer_summary", "capital_structure") for p in _pages_of(sections, k, 40)])
    waca = _waca(basis)
    for k, v in _waca(offer).items():
        waca.setdefault(k, v)
    sentence_nos = sorted(set(risk_nos + _pages_of(sections, "litigation", 40) + _pages_of(sections, "mdna", 60) + _pages_of(sections, "capital_structure", 40)
                              + _pages_of(sections, "promoters", 15)
                              + _pages_of(sections, "objects", 20) + _pages_of(sections, "industry", 5)))
    return {
        "version": NOTES_VERSION,
        "kpi_table": [r.as_dict() for r in kpi_rows][:40],
        "metrics": {k: {**r.as_dict(), "name": METRICS[k][2]} for k, r in picked.items()},
        **_industry_multiples(basis),
        "nav": _nav(basis),
        "waca": waca,
        "selling_costs": _selling_costs(pages),
        "pre_offer_shares": _pre_offer_shares(pages, sections),
        "corporate_actions": _corporate_actions(pages, sorted(set(_pages_of(sections, "capital_structure", 40) + _pages_of(sections, "basis_price", 25)))),
        "no_promoter_page": _no_promoter(pages),
        "litigation": _litigation(pages, sections),
        "risks": _risk_headings(pages, sections),
        "sentences": _sentences(pages, sentence_nos),
        "cheap_allotments": _cheap_allotments(pages, sections),
        "tier1_figures": _capital_figures(pages, rows),
    }


# --- what it means, worked out on every view from today's price band ------------------------------------------------------

def _row(d: dict[str, Any] | None) -> list[tuple[str, str, Decimal]]:
    """(period key, period label, value) of a stored row, newest first within each kind as printed."""
    return [(v["period"], v["label"], Decimal(v["value"])) for v in (d or {}).get("values") or [] if v.get("value") is not None]


def _fy_part(d: dict[str, Any] | None) -> tuple[list[tuple[str, str, Decimal]], list[tuple[str, str, Decimal]]]:
    vals = _row(d)
    fy = sorted([x for x in vals if x[0].startswith("FY")], reverse=True)
    part = sorted([x for x in vals if not x[0].startswith("FY")], reverse=True)
    return fy, part


def _months_of(key: str) -> int:
    """Months a period covers: 12 for a full year; for a part year ending in month M, the months since April."""
    if key.startswith("FY"):
        return 12
    mon = int(key[5:7]) if len(key) >= 7 and key[5:7].isdigit() else 0
    return (mon - 3) % 12 or 12


def _prev_key(key: str) -> str | None:
    """The balance date a period starts from: the March before it."""
    if key.startswith("FY"):
        return f"FY{int(key[2:]) - 1}"
    y, mon = int(key[:4]), int(key[5:7]) if key[5:7].isdigit() else 0
    return f"FY{y if mon > 3 else y - 1}"


def _annual_series(flow: list[tuple[str, str, Decimal]], stock: list[tuple[str, str, Decimal]]) -> list[tuple[str, Decimal]]:
    """A flow for a period, made a year's worth, over the average of a balance at the period's start and end, in % (newest first)."""
    bal = {k: v for k, _l, v in stock}
    out: list[tuple[str, str, Decimal]] = []
    for k, lbl, v in flow:
        prev = _prev_key(k)
        if k in bal and prev in bal and bal[k] + bal[prev] > 0:
            out.append((k, lbl, v * 12 / _months_of(k) / ((bal[k] + bal[prev]) / 2) * 100))
    out.sort(key=lambda t: (t[0][2:] + "-03") if t[0].startswith("FY") else t[0], reverse=True)
    return [(lbl, x.quantize(Decimal("0.1"))) for _k, lbl, x in out]


def _annual_ratio(flow: list[tuple[str, str, Decimal]], stock: list[tuple[str, str, Decimal]]) -> tuple[str, Decimal] | None:
    got = _annual_series(flow, stock)
    return got[0] if got else None


def kpi_text(v: Decimal, unit: str) -> str:
    return _pct(v) if unit == "%" else _cr(v) if unit == "cr" else f"{v.normalize():f}"


def _pct(x: Decimal) -> str:
    return f"{x.quantize(Decimal('0.01')).normalize():f}%"


def _cr(x: Decimal) -> str:
    q = x.quantize(Decimal("0.1")) if abs(x) < 1000 else x.quantize(Decimal(1))
    return f"₹{q:,f} cr"


def points(notes: dict[str, Any] | None, *, price_high: Decimal | None, fin: dict[str, Any] | None = None, fresh_cr: Decimal | None = None,
           ofs_shares: int | None = None, peers: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The notes turned into what an investor reads: valuation checks against today's price band and red, amber, good and info points, each with its page.
    Nothing here is printed in the document as such: each line says what it was worked out from."""
    if not notes:
        return {"valuation": [], "points": []}
    val: list[dict[str, Any]] = []
    pts: list[dict[str, Any]] = []
    m = notes.get("metrics") or {}

    def add(level: str, key: str, text: str, page: int | None, means: str | None = None) -> None:
        pts.append({"level": level, "key": key, "text": text, "page": page, "means": means or means_of(key, level)})

    ph = price_high if price_high and price_high > 0 else None
    ind = notes.get("industry_pe") or {}
    if ind.get("avg"):
        val.append({"key": "industry_pe", "text": f"Listed peers' P/E: average {ind['avg']}x" + (f", highest {ind['high']}x, lowest {ind['low']}x" if ind.get("high") and ind.get("low") else "") + ".",
                    "page": ind.get("page")})
    _issue_pe(notes, ph, fin or {}, peers, val, add)
    nav = notes.get("nav") or {}
    pb = None
    if nav.get("value") and ph:
        pb = ph / Decimal(nav["value"])
        text = f"Price to book at the upper band: {pb.quantize(Decimal('0.01'))}x (₹{ph.normalize():f} over net asset value ₹{nav['value']} per share as on {nav['as_of']})"
        ipb = notes.get("industry_pb") or {}
        if ipb.get("avg"):
            text += f"; listed peers average {ipb['avg']}x"
        val.append({"key": "pb", "text": text + ".", "page": nav.get("page")})
    shares = (notes.get("pre_offer_shares") or {}).get("value")
    if shares and ph:
        new = (fresh_cr * Decimal(10_000_000) / ph).to_integral_value() if fresh_cr else Decimal(0)
        post = Decimal(shares) + new
        mcap = post * ph / Decimal(10_000_000)
        text = f"Market value at the upper band: about {_cr(mcap)} ({post:,f} shares after the offer"
        text += f", {new:,f} of them new)" if new else ")"
        fin = fin or {}
        prow = (notes.get("metrics") or {}).get("profit")
        pat = [(k, v) for k, _l, v in _fy_part(prow)[0]] if prow else sorted(((k, Decimal(v)) for k, v in ((fin.get("pat") or {}).get("values") or {}).items()
                                                                              if k.startswith("FY")), reverse=True)
        if pat and pat[0][1] > 0:
            text += f"; {(mcap / pat[0][1]).quantize(Decimal('0.1'))}x FY{pat[0][0][4:]} profit after the new shares"
        val.append({"key": "market_cap", "text": text + ".", "page": (notes.get("pre_offer_shares") or {}).get("page")})
    w = notes.get("waca") or {}
    for kind, name in (("secondary", "Recent secondary buyers"), ("primary", "Recent new shares")):
        x = w.get(f"{kind}_waca") or {}
        if x.get("value") and ph and Decimal(x["value"]) > 0:
            v = Decimal(x["value"])
            rel = ph / v
            more = "below" if rel < 1 else "above"
            val.append({"key": f"{kind}_waca", "text": f"{name} paid ₹{x['value']} a share on average; the upper band is {abs((rel - 1) * 100).quantize(Decimal('1'))}% {more} that.",
                        "page": x.get("page")})
            if rel < Decimal("0.9"):
                add("good", f"{kind}_waca_above_band", f"The band is below what {name.lower()} paid (₹{x['value']} a share).", x.get("page"))
    for span, name in (("1y", "last year"), ("18m", "last 18 months"), ("3y", "last three years")):
        x = w.get(f"selling_waca_{span}") or {}
        if x.get("value") and ph and Decimal(x["value"]) > 0:
            val.append({"key": f"selling_waca_{span}", "text": f"Shares changed hands at ₹{x['value']} on average in the {name}; the upper band is {(ph / Decimal(x['value'])).quantize(Decimal('0.01'))}x that.",
                        "page": x.get("page")})
    sellers = notes.get("selling_costs") or []
    costed = [s for s in sellers if s.get("avg_cost") and Decimal(s["avg_cost"]) > 0]
    if costed and ph:
        big = sorted([(ph / Decimal(x["avg_cost"]), x) for x in costed if ph / Decimal(x["avg_cost"]) >= 5], key=lambda t: t[0])
        if big:
            names = ", ".join(f"{x['name']} (cost ₹{x['avg_cost']})" for _m, x in big[:4]) + (f" and {len(big) - 4} more" if len(big) > 4 else "")
            span = f"{big[0][0].quantize(Decimal('1'))}x" if len(big) == 1 else f"{big[0][0].quantize(Decimal('1'))}x to {big[-1][0].quantize(Decimal('1'))}x"
            add("amber", "seller_low_cost", f"Selling shareholders exit at {span} their average cost at the upper band: {names}.", big[0][1].get("page"))
    if notes.get("no_promoter_page"):
        add("info", "no_promoter", "The company has no identifiable promoter; no shares are locked in as promoter's contribution.", notes["no_promoter_page"])
    for a in notes.get("corporate_actions") or []:
        if a["kind"] == "bonus":
            add("info", "bonus", f"Bonus issue in the ratio {a['ratio']} before the offer.", a["page"])
        else:
            add("info", "split", f"Shares split from ₹{a['from']} to ₹{a['to']} face value before the offer.", a["page"])

    # lender and business metrics
    def latest(key: str) -> tuple[str, str, Decimal] | None:
        fy, part = _fy_part(m.get(key))
        return (part or fy or [None])[0]

    gs3, loans = m.get("gs3_amount"), m.get("gross_loans") or m.get("aum")
    if gs3 and loans:
        _, gp = _fy_part(gs3)
        _, lp = _fy_part(loans)
        gfy, _ = _fy_part(gs3)
        lfy, _ = _fy_part(loans)
        if gp and gfy and lp and lfy and gp[0][0][:4] == lfy[0][0][2:6] and gfy[0][2] > 0 and lfy[0][2] > 0:
            g = gp[0][2] / gfy[0][2] - 1
            lg = lp[0][2] / lfy[0][2] - 1
            if g > lg + Decimal("0.1"):
                add("red", "bad_loans_faster", f"Bad loans (gross stage 3) rose {_pct(g * 100)} from {gfy[0][1]} to {gp[0][1]}, while loans rose {_pct(lg * 100)}.", gs3["page"])
    x = latest("gs3_ratio")
    if x:
        y = latest("ns3_ratio")
        z = latest("pcr")
        add("red" if x[2] >= 5 else "amber" if x[2] >= 3 else "info", "gs3_ratio",
            f"Gross stage 3 (bad loans) {_pct(x[2])} at {x[1]}" + (f", net {_pct(y[2])}" if y else "") + (f", provision cover {_pct(z[2])}" if z else "") + ".", m["gs3_ratio"]["page"])
    x, page, how = latest("unsecured_share"), (m.get("unsecured_share") or {}).get("page"), ""
    if x is None and latest("secured_share"):
        sx = latest("secured_share")
        x, page, how = (sx[0], sx[1], 100 - sx[2]), m["secured_share"]["page"], f", as 100% less the {_pct(sx[2])} secured"   # type: ignore[index]
    if x and x[2] >= 50:
        add("red" if x[2] >= 90 else "amber" if x[2] >= 75 else "info", "unsecured", f"{_pct(x[2])} of the loan book is unsecured ({x[1]}{how}); such books suffer first in a slowdown.", page)
    x, page, how = latest("offbook_share"), (m.get("offbook_share") or {}).get("page"), ""
    if x is None and latest("onbook_share"):
        ox = latest("onbook_share")
        x, page, how = (ox[0], ox[1], 100 - ox[2]), m["onbook_share"]["page"], f", as 100% less the {_pct(ox[2])} on its books"   # type: ignore[index]
    if x and x[2] >= 20:
        add("info", "offbook", f"{_pct(x[2])} of AUM sits off the balance sheet with partner lenders ({x[1]}{how}).", page)
    gl = m.get("guarantee_losses")
    if gl:
        fy, part = _fy_part(gl)
        patv = ({k: v for k, _l, v in _row(m["profit"])} if m.get("profit") else
                dict((k, Decimal(v)) for k, v in (((fin or {}).get("pat") or {}).get("values") or {}).items()))
        worst = next(((k, lbl, v) for k, lbl, v in fy if patv.get(k) is not None and patv[k] > 0 and v > patv[k]), None)
        if worst:
            add("red", "guarantee_losses", f"Losses paid on default guarantees were {_cr(worst[2])} in {worst[1]}, more than that year's profit of {_cr(patv[worst[0]])}.", gl["page"])
        elif fy or part:
            v = (part or fy)[0]
            add("amber", "guarantee_losses", f"Losses paid on default guarantees: {_cr(v[2])} in {v[1]}.", gl["page"])
    nim = m.get("nim")
    if nim:
        fy, _ = _fy_part(nim)
        if len(fy) >= 2 and fy[0][2] < fy[-1][2] - Decimal("1"):
            add("amber", "nim_falling", f"Net interest margin fell from {_pct(fy[-1][2])} in {fy[-1][1]} to {_pct(fy[0][2])} in {fy[0][1]}.", nim["page"])
    x = latest("credit_cost")
    if x and x[0].startswith("FY") and x[2] >= 3:
        add("amber" if x[2] < 6 else "red", "credit_cost", f"Credit cost {_pct(x[2])} in {x[1]}.", m["credit_cost"]["page"])
    book = m.get("aum") or m.get("gross_loans")
    if not latest("credit_cost") and m.get("impairment") and book:
        cc = _annual_ratio(_row(m["impairment"]), _row(book))
        if cc:
            lvl = "red" if cc[1] >= 5 else "amber" if cc[1] >= 3 else None
            if lvl:
                add(lvl, "credit_cost", f"Credit cost about {_pct(cc[1])} a year in {cc[0]}: impairment on loans over the average {'AUM' if m.get('aum') else 'loan book'}, worked out by code.",
                    m["impairment"]["page"])
    if not nim and m.get("interest_income") and m.get("finance_costs") and m.get("gross_loans"):
        fc = {k: v for k, _l, v in _row(m["finance_costs"])}
        net = [(k, lbl, v - fc[k]) for k, lbl, v in _row(m["interest_income"]) if k in fc]
        nims = _annual_series(net, _row(m["gross_loans"]))
        if len(nims) >= 2 and nims[0][1] < nims[-1][1] - 1:
            add("amber", "nim_falling", f"Margin on loans fell from about {_pct(nims[-1][1])} in {nims[-1][0]} to {_pct(nims[0][1])} in {nims[0][0]} (interest on loans less finance costs, over the average "
                f"loan book, worked out by code).", m["interest_income"]["page"])
    cac = m.get("acquisition_cost")
    if cac:
        fy, part = _fy_part(cac)
        pair = part if len(part) >= 2 else fy
        if len(pair) >= 2 and pair[1][2] > 0 and pair[0][2] / pair[1][2] >= Decimal("1.2"):
            add("amber", "acquisition_cost_up", f"Customer acquisition cost rose from {kpi_text(pair[1][2], cac['unit'])} ({pair[1][1]}) to {kpi_text(pair[0][2], cac['unit'])} ({pair[0][1]}).", cac["page"])
    t1 = notes.get("tier1_figures") or []
    by: dict[str, list[dict[str, Any]]] = {}
    for f in t1:
        by.setdefault(f["period"], []).append(f)
    for per, fs in by.items():
        vals = sorted({Decimal(f["value"]) for f in fs if f.get("value")})
        if len(vals) >= 2 and vals[-1] - vals[0] > Decimal("0.3"):
            a_, b_ = next(f for f in fs if Decimal(f["value"]) == vals[-1]), next(f for f in fs if Decimal(f["value"]) == vals[0])
            add("amber", "tier1_mismatch", f"Two different tier I capital ratios for {a_['label']}: {_pct(vals[-1])} (p.{a_['page']}) and {_pct(vals[0])} (p.{b_['page']}).", b_["page"])
            break
    for c in notes.get("cheap_allotments") or []:
        if ph and Decimal(c["price"]) < ph / 10:
            who = f"{c['shares']:,} shares" if c.get("shares") else "Shares"
            add("red", "cheap_allotment", f"{who} were allotted at ₹{c['price']} each on {c['date']}, against an upper band of ₹{ph.normalize():f}.", c["page"])
    crar, tier1 = latest("crar"), latest("tier1")
    if crar:
        add("amber" if crar[2] < 18 else "good", "crar", f"Capital adequacy {_pct(crar[2])} at {crar[1]}" + (f" (tier I {_pct(tier1[2])})" if tier1 else "") + ".", m["crar"]["page"])
    for key, name in (("subsidiary_revenue_share", "revenue"), ("subsidiary_profit_share", "profit")):
        x = latest(key)
        if x and x[2] >= 75:
            add("amber", key, f"One subsidiary brings {_pct(x[2])} of {name} ({x[1]}).", m[key]["page"])
    x = latest("current_borrowings_share")
    if x and x[2] >= 50:
        add("amber", "short_borrowings", f"{_pct(x[2])} of borrowings are due within a year ({x[1]}).", m["current_borrowings_share"]["page"])
    x = latest("attrition")
    if x and x[2] >= 25:
        add("amber", "attrition", f"Employee attrition {_pct(x[2])} ({x[1]}).", m["attrition"]["page"])
    x = latest("top_customers")
    if x and x[2] >= 50:
        add("amber", "top_customers", f"Top customers bring {_pct(x[2])} of revenue ({x[1]}).", m["top_customers"]["page"])
    x = latest("top_suppliers")
    if x and x[2] >= 50:
        add("amber", "top_suppliers", f"Top suppliers provide {_pct(x[2])} of purchases ({x[1]}).", m["top_suppliers"]["page"])
    for key, name in (("marketing", "Advertising and marketing"), ("finance_costs", "Finance costs")):
        r = m.get(key)
        g = None
        if r:
            fy, part = _fy_part(r)
            pair = part if len(part) >= 2 else fy
            if len(pair) >= 2 and pair[1][2] > 0:
                g = (pair[0], pair[1], pair[0][2] / pair[1][2] - 1)
        if g and g[2] >= Decimal("0.5"):
            add("amber", f"{key}_up", f"{name} rose {_pct(g[2] * 100)}, from {_cr(g[1][2])} ({g[1][1]}) to {_cr(g[0][2])} ({g[0][1]}).", r["page"])  # type: ignore[index]
    ex = m.get("exceptional")
    if ex:
        nz = [x for x in _row(ex) if x[2] != 0]
        if nz:
            listed = " and ".join(f"{_cr(abs(v))} in {lbl}" for _k, lbl, v in nz[:3])
            add("amber", "exceptional", f"Exceptional (one-off) items of {listed}; profit in {'that period' if len(nz) == 1 else 'those periods'} includes items that "
                f"will not repeat.", ex["page"])

    _growth_and_returns(notes, m, fin or {}, add)

    lit = notes.get("litigation") or {}
    against_bad = False
    for r in lit.get("rows") or []:
        n = sum(int(r.get(k) or 0) for k in ("criminal", "tax", "regulatory", "disciplinary", "civil")) + int(r.get("cases") or 0)
        if not n:
            continue
        who = r["who"]
        parts = [f"{r[k]} {name}" for k, name in (("criminal", "criminal"), ("regulatory", "regulatory"), ("disciplinary", "disciplinary"), ("tax", "tax"),
                                                     ("civil", "civil")) if r.get(k)]
        if not parts:
            parts = [f"{n} cases"]
        amount = f", ₹{Decimal(r['amount_cr']).quantize(Decimal('0.01'))} cr involved" if r.get("amount_cr") else ""
        lvl = "red" if who.lower().startswith("against") and (r.get("criminal") or r.get("regulatory")) else "info"
        against_bad = against_bad or lvl == "red"
        add(lvl, "litigation", f"{who}: {', '.join(parts)}{amount}.", lit.get("page"))
    rows_against = [r for r in lit.get("rows") or [] if str(r.get("who", "")).lower().startswith("against")]
    if rows_against and not against_bad and any(k in r for r in rows_against for k in ("criminal", "regulatory")):
        add("good", "litigation_clean", "No criminal or regulatory case against the company, its promoters or directors in the offer document's litigation summary.",
            lit.get("page"))
    lender_cash = False
    for s in notes.get("sentences") or []:
        if s["key"] == "negative_cash" and is_lender(notes):
            if not lender_cash:                            # lending out money counts as an operating outflow: normal for a growing lender, so information only
                add("info", "negative_cash", f"{s['what']}: “{s['quote']}”", s["page"],
                    "For a growing lender this is normal: money lent out counts as cash used in operations and is funded by borrowing. Judge it on bad loans and capital.")
            lender_cash = True
            continue
        add(s["level"], s["key"], f"{s['what']}: “{s['quote']}”", s["page"])
    order = {"red": 0, "amber": 1, "good": 2, "info": 3}
    pts.sort(key=lambda p: order.get(p["level"], 4))
    _ = (ofs_shares, pb)
    return {"valuation": val, "points": pts}


# What each point means for someone deciding whether to apply: the consequence, not the figure. Keyed by 'key:level' first, then 'key'.
MEANS: dict[str, str] = {
    # valuation
    "pe_vs_peers:good": "You pay less for each rupee of profit than the market pays for listed peers, which leaves room for the price to rise after listing if growth holds.",
    "pe_vs_peers:amber": "You pay more for each rupee of profit than for listed peers; the price already assumes strong growth, so a slip in results can hit the share hard.",
    "pe_vs_peers": "Priced roughly in line with listed peers, so gains after listing depend on demand and results rather than a valuation gap.",
    "secondary_waca_above_band": "Recent buyers paid more than you will, so the offer is priced below a recent private deal; that cushions the downside.",
    "primary_waca_above_band": "New shares were issued recently at a higher price than this band, so the offer is not marked up on recent fund raises.",
    "seller_low_cost": "The sellers make many times their money at this price, so they gain from a high price more than you do; check that the valuation still holds without them.",
    "cheap_allotment:red": "Insiders got shares at a token price just before the offer; at listing they are sitting on huge gains at your cost, and the share count you pay for is diluted.",
    "cheap_allotment": "Shares were issued well below the band shortly before the offer; insiders' cost is far below yours.",
    "no_promoter": "No promoter's shares are locked in, so no single owner is tied to the company after listing and large holders can sell when their lock-in ends.",
    "bonus": "A bonus issue raises the share count without new money; per-share figures before it are not comparable.",
    "split": "A split changes the share count only; compare per-share figures after adjusting for it.",
    # lenders
    "bad_loans_faster": "Bad loans are growing faster than the book, so credit quality is getting worse; expect higher provisions to eat into profit.",
    "gs3_ratio:red": "A large slice of loans has gone bad; profits are exposed to write-offs and the lender may need more capital.",
    "gs3_ratio:amber": "Bad loans are above what strong lenders carry; watch whether they rise further in the next results.",
    "gs3_ratio": "Bad loans are at a level most investors find comfortable.",
    "asset_quality": "Few loans have gone bad after provisions, and most of the bad ones are already provided for, so future write-offs should hurt profit less.",
    "unsecured:red": "Almost nothing backs the loans if borrowers stop paying, so in a downturn losses come straight off profit.",
    "unsecured:amber": "Most loans have no collateral, so losses in a downturn would be steep.",
    "unsecured": "A good part of the loans has no collateral behind it.",
    "offbook": "Part of the business sits with partner lenders; if those partnerships end or the rules change, growth and fee income can drop quickly.",
    "guarantee_losses:red": "Payouts on guarantees given to partner lenders exceeded a year's profit; the off-book business can wipe out earnings.",
    "guarantee_losses": "The company pays partner lenders when borrowers default; these payouts are a cost to watch alongside bad loans on its own book.",
    "nim_falling": "The lender earns less on each rupee lent than before; unless it grows faster or cuts costs, profit growth slows.",
    "credit_cost:red": "A large share of the book is being lost to bad loans each year; one bad year could wipe out profit.",
    "credit_cost": "Losses on loans are a heavy annual cost; profit depends on keeping them in check.",
    "crar:good": "The lender holds well over the regulator's 15% minimum capital, so it can grow for a while without raising more money.",
    "crar": "Capital is close to the regulator's minimum, so the lender may need to raise money again soon, which would dilute your shares.",
    "tier1_mismatch": "The document gives two different figures for the same capital ratio; ask which is right before relying on either.",
    "book_growth:good": "The loan book is growing fast, which drives future income; fast growth in unsecured lending can also hide bad loans for a while.",
    "book_growth:amber": "The loan book shrank, so income will fall unless margins rise.",
    "book_growth": "The loan book is growing at a moderate pace.",
    "roa:good": "The lender earns well on its assets, so it can fund growth from its own profit.",
    "roa:amber": "The lender earns little on its assets, leaving a thin buffer against bad loans.",
    # growth and returns
    "revenue_growth:good": "Sales are growing fast; if this continues, earnings and the share price can grow into the valuation.",
    "revenue_growth": "Sales growth is modest; the valuation needs to be judged on profit and margins rather than growth.",
    "profit_growth:good": "Profit is growing fast, which supports the price you pay; check that it comes from the business and not one-off items.",
    "profit_growth": "Profit growth is modest.",
    "profit_fell": "Profit fell in the latest year; the price you pay rests on a recovery.",
    "roe:good": "The company earns a high return on shareholders' money, which lets it grow without asking for more capital.",
    "roe:amber": "Returns on shareholders' money are low, so growth needs more capital or debt, and a high price to book is hard to justify.",
    "roe": "Returns on shareholders' money are middling.",
    "margin_falling": "Each rupee of sales brings in less profit than before; if this continues, profit grows slower than sales.",
    "margin_rising": "Each rupee of sales brings in more profit than before.",
    "debt_equity": "How much the company leans on borrowed money; more debt means more risk if business slows or interest rates rise.",
    # concentration and costs
    "subsidiary_revenue_share": "Most of the business sits in one subsidiary; its licence, management and rules decide the group's fate.",
    "subsidiary_profit_share": "Most of the profit comes from one subsidiary; what happens there decides the group's results.",
    "short_borrowings": "Much of the debt has to be repaid or rolled over within a year; if lenders get cautious, the company has to slow down.",
    "attrition": "Many staff leave each year, which raises hiring and training costs and can hurt service.",
    "top_customers": "Losing one or two large customers would cut revenue sharply.",
    "top_suppliers": "Trouble at one or two suppliers can stop production or raise costs.",
    "marketing_up": "Spending to win customers is growing fast; if it doesn't bring lasting customers, it eats into profit.",
    "finance_costs_up": "Interest costs are growing fast and take a bigger share of income.",
    "acquisition_cost_up": "Each new customer costs more to win, so growth gets more expensive.",
    "exceptional": "A one-off item moved profit; judge the business on profit without it.",
    # litigation and what the document says in words
    "litigation:red": "Criminal or regulatory cases against the company or its leaders can bring penalties, restrictions or reputational damage.",
    "litigation": "Cases are listed in the offer document; size them against net worth.",
    "litigation_clean": "No criminal or regulatory case is pending against the company or its leaders, which lowers the risk of a sudden penalty or ban.",
    "regulator_inspection": "The regulator found issues in an inspection; repeat findings can lead to penalties or limits on the business.",
    "suspension": "Trading in its listed debt was suspended at some point; check why and whether it was resolved.",
    "penalty": "A regulator or authority has penalised the company; repeated penalties point to weak compliance.",
    "show_cause": "A regulator has asked the company to explain itself; it may end in a penalty.",
    "default": "The company has defaulted on a payment, which weakens trust with lenders and raises borrowing costs.",
    "auditor": "The auditors flagged a concern, so the reported figures carry less weight.",
    "fraud": "Fraud has been reported; check how large it was and how controls were fixed.",
    "perquisite": "Founders or staff were given shares as a benefit; the tax and cost of that show up in the accounts.",
    "negative_cash": "Cash from the business itself was negative in a period, so the company relied on outside money.",
    "paid_report": "The industry report quoted in the document was paid for by the company; read its market figures as the company's case, not an independent view.",
    "funds_to_subsidiary": "Part of the money raised goes into a subsidiary rather than the company itself.",
    "related_party_large": "Large dealings with related parties can move money away from minority shareholders.",
    # flags read from the financial statements by documents.py
    "loss_latest_year": "The company lost money in the latest year; the price rests entirely on future profits.",
    "loss_earlier_year": "The company made a loss in an earlier year; profits have not been steady.",
    "revenue_fell": "Sales fell in the latest year; ask whether it was one-off or a trend.",
    "profit_not_cash_backed": "Reported profit is not turning into cash, which can point to slow collections or aggressive accounting.",
    "high_debt": "Borrowings are high against net worth; a slowdown or rate rise would squeeze profit.",
    "low_debt": "Almost no debt, so the company is not exposed to lenders or rate rises.",
    "growth_profitable": "Sales have grown fast while staying profitable every year shown, a sign of a real business rather than bought growth.",
    "high_roe": "The company earns a high return on shareholders' money.",
    "litigation_vs_networth": "Outstanding cases are large against net worth; an adverse ruling would dent the company's capital.",
    "ofs_only": "All the money goes to selling shareholders; the company gets nothing to grow with.",
    "mostly_ofs": "Most of the money goes to selling shareholders rather than the company.",
    "negative_operating_cash_flow": "Cash from the business itself was negative in a period, so the company relied on outside money.",
    "auditor_remarks": "The auditors flagged a concern, so the reported figures carry less weight.",
    "criminal_or_regulatory_against_promoters": "Criminal or regulatory cases against the company or its leaders can bring penalties, restrictions or reputational damage.",
    "customer_concentration": "Losing one or two large customers would cut revenue sharply.",
    "promoter_pledge": "Pledged promoter shares can be sold by lenders if the price falls, which can push it down further.",
    "recent_allotment_below_price": "Insiders' cost is well below yours.",
    "loan_repayment_main_object": "The new money mainly repays loans, which cuts interest but doesn't fund growth.",
    "supplier_concentration": "Trouble at one or two suppliers can stop production or raise costs.",
    "pending_approvals": "Licences the business needs are still pending; a delay or refusal could hold it back.",
    "promoter_experience": "Experienced promoters lower the risk of running the business badly.",
    "order_book_disclosed": "Disclosed orders make near-term revenue easier to see.",
    "core_loss_latest": "Strip out one-off items and tax credits and the business lost money; the profit shown will not repeat on its own.",
    "core_loss_earlier": "The business itself lost money in those years; the profit shown came from items that do not repeat, so the earnings record is shorter than it looks.",
    "profit_from_tax_credit:red": "Most of the profit is an accounting tax credit (usually past losses recognised as an asset), not cash earned; it will not repeat, so the P/E "
                                  "on this profit makes the share look cheaper than the business is.",
    "profit_from_tax_credit": "A large part of the profit is a tax credit that will not repeat; judge the price on profit before tax.",
    # sentences and balance sheet checks added for every document
    "pledge": "Shares held by or behind a promoter are pledged to a lender; if the loan goes bad the lender can take or sell them, which can change who controls "
              "the company and weigh on the share price.",
    "investigation": "An investigating agency is looking into the company; a finding against it can bring penalties, prosecution or damage to its name.",
    "share_claim": "A legal claim could force the company or its owners to hand over part of the shares, which would dilute what you buy.",
    "foreign_revenue": "Most revenue is earned outside India, so currency moves and foreign rules and demand matter as much as the Indian market.",
    "intangibles_over_networth": "If those acquisitions or brands are written down, net worth would shrink sharply; there are few hard assets behind the book value.",
}

# A note's point left out of the flags when the reading's own flag already counts the same finding.
_COVERED: dict[str, set[str]] = {
    "note_roe": {"high_roe"},
    "note_revenue_growth": {"growth_profitable"},
    "note_litigation_clean": {"criminal_or_regulatory_against_promoters", "litigation_vs_networth"},
}


def means_of(key: str, level: str) -> str | None:
    """What a point or flag means for the investor, by its key ('note_' prefix and numbering dropped)."""
    k = re.sub(r"^note_", "", key)
    k = re.sub(r"_\d+$", "", k)
    return MEANS.get(f"{k}:{level}") or MEANS.get(k)


_MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _fin_vals(fin: dict[str, Any], key: str) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for k, v in ((fin.get(key) or {}).get("values") or {}).items():
        try:
            out[k] = Decimal(str(v))
        except Exception:
            continue
    return out


def _fin_fy(fin: dict[str, Any], key: str) -> list[tuple[str, Decimal]]:
    return sorted(((k, v) for k, v in _fin_vals(fin, key).items() if k.startswith("FY")), reverse=True)


def _stub_periods(notes: dict[str, Any]) -> tuple[str, str | None] | None:
    """The part-year periods the notes' tables name (newest, and the same months a year before if shown). The financial summary's part-year columns are
    taken to be these two, newest first."""
    keys: set[str] = set()
    for r in list((notes.get("metrics") or {}).values()) + list(notes.get("kpi_table") or []):
        for v in r.get("values") or []:
            k = v.get("period") or ""
            if k and not k.startswith("FY") and len(k) >= 7 and k[:4].isdigit():
                keys.add(k)
    if not keys:
        return None
    top = max(keys)
    prior = f"{int(top[:4]) - 1}{top[4:]}"
    return top, prior if prior in keys else None


def _part_label(key: str) -> str:
    mon = int(key[5:7]) if key[5:7].isdigit() else 0
    return f"{_months_of(key)} months to {_MONTH_NAMES[mon - 1]} {key[:4]}" if 1 <= mon <= 12 else key


def _issue_pe(notes: dict[str, Any], ph: Decimal | None, fin: dict[str, Any], peers: list[dict[str, Any]] | None, val: list[dict[str, Any]], add: Any) -> None:
    """P/E at the upper band on the latest full year's diluted EPS (else the company's own row of the peer table), the part year's EPS made a year's worth, and
    how it compares with listed peers."""
    if not ph:
        return
    eps = _fin_fy(fin, "eps_diluted")
    e: Decimal | None = None
    basis, page = "", None
    if eps and eps[0][1] > 0:
        e, basis, page = eps[0][1], f"FY{eps[0][0][4:]} diluted EPS", (fin.get("eps_diluted") or {}).get("page")
    else:
        own = next((r for r in peers or [] if r.get("is_company") and r.get("eps_diluted")), None)
        try:
            e = Decimal(str(own["eps_diluted"])) if own else None
        except Exception:
            e = None
        if e is not None and e > 0:
            basis, page = "diluted EPS in the document's peer table", own.get("page")   # type: ignore[union-attr]
        else:
            e = None
    if e is None:
        return
    pe = ph / e
    text = f"P/E at the upper band: {pe.quantize(Decimal('0.1'))}x (₹{ph.normalize():f} over {basis} of ₹{e.normalize():f})"
    sp = _stub_periods(notes)
    stub = _fin_vals(fin, "eps_diluted").get("stub")
    full = eps[0][1] if eps else None
    if sp and stub is not None and stub > 0 and _months_of(sp[0]) < 12 and full is not None and stub < full * 2:
        mo = _months_of(sp[0])
        ann = stub * 12 / mo
        text += (f"; on the {_part_label(sp[0])} (EPS ₹{stub.normalize():f}, about ₹{ann.quantize(Decimal('0.01'))} made a year's worth by code) it is about "
                 f"{(ph / ann).quantize(Decimal('0.1'))}x")
    val.append({"key": "issue_pe", "text": text + ".", "page": page})
    ind = notes.get("industry_pe") or {}
    avg = None
    try:
        avg = Decimal(str(ind["avg"])) if ind.get("avg") else None
    except Exception:
        avg = None
    pes = sorted(Decimal(str(r["pe"])) for r in peers or [] if not r.get("is_company") and r.get("pe") and _positive(r["pe"]))
    med = None
    if pes:
        mid = len(pes) // 2
        med = pes[mid] if len(pes) % 2 else (pes[mid - 1] + pes[mid]) / 2
    ref, refname = (med, "median") if med else (avg, "average")
    if not ref or ref <= 0:
        return
    rel = pe / ref
    word = "below" if rel < Decimal("0.95") else "above" if rel > Decimal("1.05") else "close to"
    cmp = ", ".join(x for x in ((f"average {avg.normalize():f}x" if avg else ""), (f"median {med.quantize(Decimal('0.1'))}x" if med else "")) if x)
    how = f"{abs((rel - 1) * 100).quantize(Decimal('1'))}% {word}" if word != "close to" else "close to"
    add("good" if rel <= Decimal("0.8") else "amber" if rel >= Decimal("1.25") else "info", "pe_vs_peers",
        f"The P/E of {pe.quantize(Decimal('0.1'))}x is {how} listed peers' {refname} ({cmp}).", ind.get("page") or page)


def _positive(v: Any) -> bool:
    try:
        return Decimal(str(v)) > 0
    except Exception:
        return False


def _yoy(r: dict[str, Any] | None) -> tuple[tuple[str, str, Decimal], tuple[str, str, Decimal], Decimal] | None:
    """The newest value against the same period a year before (part year against part year first, then full year against full year)."""
    if not r:
        return None
    fy, part = _fy_part(r)
    for a in part:
        prior = f"{int(a[0][:4]) - 1}{a[0][4:]}"
        b = next((x for x in part if x[0] == prior), None)
        if b and b[2] > 0:
            return a, b, a[2] / b[2] - 1
        break
    if len(fy) >= 2 and fy[1][0] == f"FY{int(fy[0][0][2:]) - 1}" and fy[1][2] > 0:
        return fy[0], fy[1], fy[0][2] / fy[1][2] - 1
    return None


def _series(row: dict[str, Any] | None, fin: dict[str, Any], fkey: str, sp: tuple[str, str | None] | None
            ) -> tuple[list[tuple[str, str, Decimal]], list[tuple[str, str, Decimal]], int | None]:
    """Full-year and part-year values of a figure, newest first: from the document's own KPI or summary table when the notes found it there, else from the
    restated financial summary (its part-year columns taken to be the periods the notes' tables name)."""
    if row and row.get("unit") == "cr":
        fy, part = _fy_part(row)
        return fy, part, row.get("page")
    if (fin.get(fkey) or {}).get("unit") not in (None, "crore"):
        return [], [], None
    fy = [(k, f"FY{k[4:]}", v) for k, v in _fin_fy(fin, fkey)]
    part: list[tuple[str, str, Decimal]] = []
    v = _fin_vals(fin, fkey)
    if sp and sp[1] and v.get("stub") is not None and v.get("stub_2") is not None:
        part = [(sp[0], sp[0], v["stub"]), (sp[1], sp[1], v["stub_2"])]
    return fy, part, (fin.get(fkey) or {}).get("page")


def _growth_and_returns(notes: dict[str, Any], m: dict[str, Any], fin: dict[str, Any], add: Any) -> None:
    """The good points as well as the weak ones: book, sales and profit growth, returns, asset quality, margins and leverage."""
    lender = is_lender(notes)
    key = "aum" if m.get("aum") else "gross_loans"
    g = _yoy(m.get(key))
    if g:
        name = "AUM" if key == "aum" else "The loan book"
        add("good" if g[2] >= Decimal("0.3") else "amber" if g[2] < 0 else "info", "book_growth",
            f"{name} {'grew' if g[2] >= 0 else 'shrank'} {_pct(abs(g[2]) * 100)} in a year, from {_cr(g[1][2])} ({g[1][1]}) to {_cr(g[0][2])} ({g[0][1]}).", m[key]["page"])
    sp = _stub_periods(notes)
    for mkey, fkey, name, gkey, good_at in (("revenue", "revenue", "Revenue", "revenue_growth", Decimal("0.25")),
                                            ("profit", "pat", "Profit after tax", "profit_growth", Decimal("0.3"))):
        fy, part, page = _series(m.get(mkey), fin, fkey, sp)
        fyg = None
        if len(fy) >= 2 and fy[1][0] == f"FY{int(fy[0][0][2:]) - 1}" and fy[1][2] > 0 and fy[0][2] > 0:
            fyg = fy[0][2] / fy[1][2] - 1
        pg = None
        if len(part) >= 2 and part[1][0] == f"{int(part[0][0][:4]) - 1}{part[0][0][4:]}" and part[1][2] > 0 and part[0][2] > 0:
            pg = part[0][2] / part[1][2] - 1
        if fyg is None and pg is None:
            continue
        bits = []
        if fyg is not None:
            bits.append(f"{_cr(fy[0][2])} in {fy[0][1]} against {_cr(fy[1][2])} in {fy[1][1]} ({'+' if fyg >= 0 else '−'}{_pct(abs(fyg) * 100)})")
        if pg is not None:
            bits.append(f"{_cr(part[0][2])} in the {_part_label(part[0][0])} against {_cr(part[1][2])} a year earlier ({'+' if pg >= 0 else '−'}{_pct(abs(pg) * 100)})")
        g = fyg if fyg is not None else pg
        text = f"{name}: {'; '.join(bits)}."
        if mkey == "profit" and fy and _not_from_business(fin, fy[0][0]):
            add("info", gkey, text[:-1] + "; but most of it is a tax credit or one-off, not the business's own earnings.", page)
            continue
        if g is not None and g >= good_at and (pg is None or pg >= 0):
            add("good", gkey, text, page)
        elif g is not None and g < 0 and mkey == "profit":
            add("amber", "profit_fell", text, page)
        else:
            add("info", gkey, text, page)
    r = m.get("roe")
    if r:
        fy, part = _fy_part(r)
        unit_ok = r.get("unit") == "%"
        if unit_ok and (fy or part):
            bits, judge = [], None
            if part:
                k, lbl, v = part[0]
                mo = _months_of(k)
                annualised = "annuali" in str(r.get("label", "")).lower()
                if mo < 12 and not annualised:
                    judge = v * 12 / mo
                    bits.append(f"{_pct(v)} for {lbl}, about {_pct(judge)} a year made a year's worth by code")
                else:
                    judge = v
                    bits.append(f"{_pct(v)} for {lbl}")
            if fy:
                bits.append(f"{_pct(fy[0][2])} in {fy[0][1]}")
                judge = fy[0][2] if judge is None else judge
            if judge is not None:
                add("good" if judge >= 15 else "amber" if judge < 10 else "info", "roe", f"Return on equity {'; '.join(bits)}.", r["page"])
    ns3, pcr = None, None
    if m.get("ns3_ratio"):
        f_, p_ = _fy_part(m["ns3_ratio"])
        ns3 = (p_ or f_ or [None])[0]
    if m.get("pcr"):
        f_, p_ = _fy_part(m["pcr"])
        pcr = (p_ or f_ or [None])[0]
    if ns3 and pcr and ns3[2] < 1 and pcr[2] >= 70:
        add("good", "asset_quality", f"Net stage 3 (bad loans after provisions) is {_pct(ns3[2])} and provision cover {_pct(pcr[2])} ({ns3[1]}).", m["ns3_ratio"]["page"])
    if lender and m.get("roa"):
        f_, p_ = _fy_part(m["roa"])
        x = (f_ or [None])[0]
        if x and m["roa"].get("unit") == "%":
            if x[2] >= 3:
                add("good", "roa", f"Return on assets {_pct(x[2])} in {x[1]}.", m["roa"]["page"])
            elif x[2] < 1:
                add("amber", "roa", f"Return on assets {_pct(x[2])} in {x[1]}.", m["roa"]["page"])
    for mk in ("ebitda_margin", "pat_margin"):
        r = m.get(mk)
        if not r or r.get("unit") != "%":
            continue
        fy, _ = _fy_part(r)
        if len(fy) >= 2:
            name = "EBITDA margin" if mk == "ebitda_margin" else "Profit margin"
            if fy[0][2] < fy[1][2] - 3:
                add("amber", "margin_falling", f"{name} fell from {_pct(fy[1][2])} in {fy[1][1]} to {_pct(fy[0][2])} in {fy[0][1]}.", r["page"])
            elif fy[0][2] > fy[1][2] + 3:
                add("good", "margin_rising", f"{name} rose from {_pct(fy[1][2])} in {fy[1][1]} to {_pct(fy[0][2])} in {fy[0][1]}.", r["page"])
            break
    de = None
    if m.get("debt_equity"):
        f_, p_ = _fy_part(m["debt_equity"])
        x = (p_ or f_ or [None])[0]
        if x:
            de = (f"{x[2].normalize():f}x", x[1], m["debt_equity"]["page"])
    if de is None:
        b, n = _fin_fy(fin, "borrowings"), _fin_fy(fin, "net_worth")
        if b and n and b[0][0] == n[0][0] and n[0][1] > 0:
            de = (f"{(b[0][1] / n[0][1]).quantize(Decimal('0.01'))}x", f"FY{b[0][0][4:]}", (fin.get("borrowings") or {}).get("page"))
    if de:
        tail = "; for a lender this is the money it lends out" if lender else ""
        add("info", "debt_equity", f"Debt to equity {de[0]} ({de[1]}){tail}.", de[2])
    gw, ia, nw = m.get("goodwill"), m.get("intangibles"), dict(_fin_fy(fin, "net_worth"))
    soft: dict[str, Decimal] = {}
    for r in (gw, ia):
        for k, _lbl, v in _row(r):
            if k.startswith("FY"):
                soft[k] = soft.get(k, Decimal(0)) + v
    yrs = sorted((k for k in soft if k in nw and nw[k] > 0), reverse=True)
    if yrs and (gw or ia):
        y = yrs[0]
        what = " and ".join(x for x, r in (("goodwill", gw), ("intangible assets", ia)) if r)
        if soft[y] > nw[y]:
            add("amber", "intangibles_over_networth", f"{what.capitalize()} of {_cr(soft[y])} are more than the net worth of {_cr(nw[y])} (FY{y[4:]}): "
                f"most of the book value rests on past acquisitions and brands, not hard assets.", (gw or ia or {}).get("page"))


def _not_from_business(fin: dict[str, Any], fy_key: str) -> bool:
    """True when a year's profit after tax is mostly not the business's own: a loss before one-off items and tax, or a tax credit of 30% of the profit or more."""
    pat = _fin_vals(fin, "pat").get(fy_key)
    core = _fin_vals(fin, "pbt_core").get(fy_key)
    tax = _fin_vals(fin, "tax_total").get(fy_key)
    if pat is None or pat <= 0:
        return False
    return (core is not None and core < 0) or (tax is not None and tax < 0 and -tax >= pat * Decimal("0.3"))


def is_lender(notes: dict[str, Any] | None) -> bool:
    m = (notes or {}).get("metrics") or {}
    return any(k in m for k in ("gs3_ratio", "gs3_amount", "ns3_ratio", "crar", "pcr"))


def merge_flags(flags: list[dict[str, Any]] | None, notes: dict[str, Any] | None, worked: dict[str, Any]) -> list[dict[str, Any]]:
    """The reading's flags with the notes' red, amber and good points counted among them (codes 'note_...'), replacing those of an earlier merge. For a lender,
    'profit not backed by operating cash flow' is left out: money lent out counts as an operating outflow, so it says nothing about a lender's profit; the
    lender's own figures (bad loans, credit cost, margin, capital) are judged instead."""
    keep = [f for f in flags or [] if not str(f.get("code", "")).startswith("note_")]
    if is_lender(notes):
        keep = [f for f in keep if f.get("code") != "profit_not_cash_backed"]
    seen: set[str] = set()
    codes = {str(f.get("code", "")) for f in keep}
    for p in worked.get("points") or []:
        if p["level"] not in {"red", "amber", "good"}:
            continue
        code, n = f"note_{p['key']}", 2
        if code in seen and p["key"] not in {"litigation", "cheap_allotment", "regulator_inspection", "suspension", "penalty", "show_cause", "default", "auditor", "fraud"}:
            continue
        while code in seen:
            code, n = f"note_{p['key']}_{n}", n + 1
        if code in _COVERED and _COVERED[code] & codes:
            continue
        seen.add(code)
        keep.append({"level": p["level"], "code": code, "text": p["text"], "page": p.get("page"), "means": p.get("means")})
    for f in keep:
        if not f.get("means"):
            f["means"] = means_of(str(f.get("code", "")), str(f.get("level", "")))
    return keep
