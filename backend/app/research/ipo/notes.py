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

NOTES_VERSION = "ipo-notes-2"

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


def _periods_of(block: list[str], n: int) -> list[Period] | None:
    """The ``n`` columns a header block names, in printed order; None when they cannot be told one to one."""
    text = " ".join(x.strip() for x in block)
    if not text:
        return None
    fy: list[int] = []
    for m in D._FISCAL_TOKEN.finditer(text):
        y = m.group(1)
        fy.append(2000 + int(y) if len(y) == 2 else int(y))
    fy += [int(m.group(1) or m.group(2)) for m in D._MARCH_DATE.finditer(text)]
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
                if not nxt or len(nxt) > 70 or re.search(r"\d[\d,]*\.\d", nxt):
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
    "debt_equity": (r"debt[ -]?(?:to[ -]?)?equity|debt ?/ ?equity|gearing", "", "Debt to equity"),
    "working_capital_days": (r"working capital (?:days|cycle)|cash conversion cycle|net working capital days", "", "Working capital days"),
    "exceptional": (r"^exceptional items?", "cr", "Exceptional items"),
    "secured_share": (r"(?<!un)secured loans?\b.*(?:%|aum|book)|(?<!un)secured (?:share|portion)", "%", "Secured share of the book"),
    "onbook_share": (r"on-?book.*(?:percentage|% of|of total aum)", "%", "On-book share of AUM"),
    "impairment": (r"^impairment (?:on|of) financial|^impairment (?:losses|allowance)|^provisions? (?:and|&) write-?offs|^(?:expected )?credit (?:loss|impairment)", "cr",
                   "Impairment on loans"),
    "interest_income": (r"^interest (?:income )?on loans|^interest income(?: on loans)?$", "cr", "Interest on loans"),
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


def _litigation(pages: list[str], sections: dict[str, dict[str, int]]) -> dict[str, Any] | None:
    """The summary table of outstanding litigation: one row per 'By/Against the Company (Directors, Promoters, Subsidiaries ...)' with its case counts by
    column and the aggregate amount, in ₹ crore when the header states the unit."""
    nos = [p for k in ("litigation", "offer_summary") if k in sections for p in range(sections[k]["from_page"], min(sections[k]["to_page"], sections[k]["from_page"] + 6) + 1)]
    nos += [p for p, t in enumerate(pages, start=1) if p not in nos and re.search(r"summary (?:table )?of outstanding litigation", t, re.I)]
    cols_pat = [("criminal", r"criminal"), ("tax", r"tax"), ("regulatory", r"statutory|regulatory"), ("disciplinary", r"disciplinary"),
                ("civil", r"material civil|civil litigation|other pending"), ("amount", r"aggregate|amount")]
    for p in nos:
        lines = pages[p - 1].splitlines()
        rows_at = [i for i, ln in enumerate(lines) if re.match(r"^\s*(?:by|against)\s+(?:the|our)\s+\w", ln, re.I)]
        if len(rows_at) < 2:
            continue
        head = " ".join(lines[max(0, rows_at[0] - 12):rows_at[0]]).lower()
        cols = [k for k, pat in cols_pat if re.search(pat, head)]       # the columns ICDR prescribes, in its order (a wrapped header scrambles their positions)
        unit = D.page_unit(head) or D.page_unit(pages[p - 1])
        rows: list[dict[str, Any]] = []
        for i in rows_at:
            ln = lines[i].strip()
            toks = ln.split()
            vals: list[str] = []
            while toks and re.fullmatch(r"nil|na|n\.a\.|-|–|\d[\d,]*(?:\.\d+)?", toks[-1], re.I):
                vals.insert(0, toks.pop())
            if not vals:
                continue
            who = " ".join(toks)
            row: dict[str, Any] = {"who": who[:80]}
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
            return {"rows": rows, "page": p, "unit": "crore" if unit else None}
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
    ("related_party_large", "amber", "Large related-party dealings", r"related party transactions[^.]{0,80}\b(?:[2-9]\d|1\d\d)(?:\.\d+)?\s?% of (?:our )?(?:total )?(?:revenue|income|expenses)"),
]
_NEGATED = re.compile(r"\b(?:there (?:is|are|has been|have been|were|was) no|has not been|have not been|no (?:such )?(?:instances?|outstanding|penalt\w*|action|default)|"
                      r"not (?:been )?(?:subject|party) to|none of|did not|does not have any)\b", re.I)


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
                hit = None if count.get(key, 0) >= 2 else re.search(pat, sent, re.I)
                if hit is None or _NEGATED.search(sent):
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
           ofs_shares: int | None = None) -> dict[str, Any]:
    """The notes turned into what an investor reads: valuation checks against today's price band and red, amber, good and info points, each with its page.
    Nothing here is printed in the document as such: each line says what it was worked out from."""
    if not notes:
        return {"valuation": [], "points": []}
    val: list[dict[str, Any]] = []
    pts: list[dict[str, Any]] = []
    m = notes.get("metrics") or {}

    def add(level: str, key: str, text: str, page: int | None) -> None:
        pts.append({"level": level, "key": key, "text": text, "page": page})

    ph = price_high if price_high and price_high > 0 else None
    ind = notes.get("industry_pe") or {}
    if ind.get("avg"):
        val.append({"key": "industry_pe", "text": f"Listed peers' P/E: average {ind['avg']}x" + (f", highest {ind['high']}x, lowest {ind['low']}x" if ind.get("high") and ind.get("low") else "") + ".",
                    "page": ind.get("page")})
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
        pat = sorted(((k, Decimal(v)) for k, v in ((fin.get("pat") or {}).get("values") or {}).items() if k.startswith("FY")), reverse=True)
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
        patv = dict((k, Decimal(v)) for k, v in (((fin or {}).get("pat") or {}).get("values") or {}).items())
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
            add("amber", "exceptional", f"Exceptional item of {_cr(abs(nz[0][2]))} in {nz[0][1]}.", ex["page"])

    lit = notes.get("litigation") or {}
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
        add(lvl, "litigation", f"{who}: {', '.join(parts)}{amount}.", lit.get("page"))
    for s in notes.get("sentences") or []:
        add(s["level"], s["key"], f"{s['what']}: “{s['quote']}”", s["page"])
    order = {"red": 0, "amber": 1, "good": 2, "info": 3}
    pts.sort(key=lambda p: order.get(p["level"], 4))
    _ = (ofs_shares, pb)
    return {"valuation": val, "points": pts}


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
    for p in worked.get("points") or []:
        if p["level"] not in {"red", "amber", "good"}:
            continue
        code, n = f"note_{p['key']}", 2
        if code in seen and p["key"] not in {"litigation", "cheap_allotment", "regulator_inspection", "suspension", "penalty", "show_cause", "default", "auditor", "fraud"}:
            continue
        while code in seen:
            code, n = f"note_{p['key']}_{n}", n + 1
        seen.add(code)
        keep.append({"level": p["level"], "code": code, "text": p["text"], "page": p.get("page")})
    return keep
