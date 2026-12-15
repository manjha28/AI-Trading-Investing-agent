"""Pure parsers for what the exchanges return about public issues. They never guess: a value the text does not hold is None, and a shape they do not recognise raises
``FormatUnrecognised`` (the caller records it and shows the data as missing). Money is Decimal built from strings, never from floats."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

CATEGORIES = ("anchor", "qib", "nii", "bnii", "snii", "retail", "employee", "shareholder", "policyholder", "total")


class FormatUnrecognised(ValueError):
    """The source answered, but not in a shape this code knows. The raw answer is kept for checking."""


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}


def parse_date(text: Any) -> date | None:
    """'26-Mar-2024', '22-MAR-2024', '26 Mar 2024', '2024-03-26', '26/03/2024'. Anything else is None."""
    if text is None:
        return None
    if isinstance(text, datetime):
        return text.date()
    if isinstance(text, date):
        return text
    s = str(text).strip()
    if not s or s in {"-", "NA", "N.A.", "null", "None"}:
        return None
    m = re.match(r"^(\d{1,2})[-\s/]([A-Za-z]{3})[A-Za-z]*[-\s/,]+(\d{4})", s)
    if m and m.group(2).lower() in _MONTHS:
        try:
            return date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
        except ValueError:
            return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def parse_decimal(text: Any) -> Decimal | None:
    """'1,23,456.50' -> Decimal('123456.50'). Indian digit grouping is accepted. '-', '', 'NA' and anything non-numeric are None. Floats are converted via str()."""
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, Decimal):
        return text
    if isinstance(text, (int, float)):
        text = str(text)
    s = str(text).strip().replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip()
    if not s or s in {"-", "--", "NA", "N.A.", "nil", "Nil"}:
        return None
    if re.fullmatch(r"-?\d+(\.\d+)?", s):
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    if re.fullmatch(r"-?\d+(\.\d+)?[eE][+-]?\d{1,2}", s):      # NSE writes share counts as '5.7736392E7'
        try:
            return Decimal(s).quantize(Decimal(1)) if Decimal(s) == Decimal(s).to_integral_value() else Decimal(s)
        except InvalidOperation:
            return None
    return None


def parse_int(text: Any) -> int | None:
    d = parse_decimal(text)
    if d is None or d != d.to_integral_value():
        return None
    return int(d)


def parse_price_band(text: Any) -> tuple[Decimal | None, Decimal | None]:
    """'Rs.200 to Rs.210', '₹200 - ₹210', '200.00-210.00', 'Rs.210' (fixed price). Returns (low, high); (None, None) when the text holds no price."""
    if text is None:
        return None, None
    nums = re.findall(r"\d[\d,]*(?:\.\d+)?", str(text))
    vals = [parse_decimal(n) for n in nums]
    vals = [v for v in vals if v is not None and v > 0]
    if not vals:
        return None, None
    if len(vals) == 1:
        return vals[0], vals[0]
    lo, hi = vals[0], vals[1]
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi


def canon_category(name: Any) -> str | None:
    """Maps an exchange's category label to one of CATEGORIES. Sub-rows that split a category further (mutual funds inside QIB, FPIs ...) map to None and are skipped."""
    if not isinstance(name, str):
        return None
    s = re.sub(r"\s+", " ", name.lower()).strip()
    if not s:
        return None
    if "anchor" in s and not re.search(r"excl|ex-anchor|ex anchor|other than anchor|non-anchor", s):
        return "anchor"
    if s.startswith("total") or s in {"total", "grand total", "overall"}:
        return "total"
    if "employee" in s:
        return "employee"
    if "shareholder" in s:
        return "shareholder"
    if "policy" in s:
        return "policyholder"
    if "non institutional" in s or "non-institutional" in s or re.search(r"\b(nii|bnii|snii|nib|hni)s?\b", s):
        if re.search(r"\bsnii\b", s):
            return "snii"
        if re.search(r"\bbnii\b", s):
            return "bnii"
        if re.search(r"upto|up to|not more than|not exceeding|below|less than", s):
            return "snii"
        if re.search(r"more than|above|exceeding|> ?(rs\.? ?|₹ ?)?10", s):
            return "bnii"
        return "nii"
    if "qualified institution" in s or re.search(r"\bqibs?\b", s):
        return "qib"
    if "retail" in s or re.search(r"\b(rii|ribs?)\b", s) or s.startswith("individual investor"):
        return "retail"
    return None


_TIMES_KEYS = ("noofTotalMeant", "nooftime", "noOfTimes", "times", "subscription", "subscriptiontimes", "noOfTime", "noofTotalMeant")
_OFFERED_KEYS = ("noOfShareOffered", "noOfSharesOffered", "sharesOffered", "offered", "shares_offered")
_BID_KEYS = ("noOfSharesBid", "noOfShareBid", "sharesBid", "bid", "shares_bid", "noofsharesbid")
_APPS_KEYS = ("noOfApplications", "applications", "noofapplication", "noOfApplication")


def _pick(row: dict[str, Any], keys: Iterable[str]) -> Any:
    low = {k.lower(): v for k, v in row.items()}
    for k in keys:
        if k.lower() in low and low[k.lower()] not in (None, ""):
            return low[k.lower()]
    return None


def _category_label(row: dict[str, Any]) -> str | None:
    for k, v in row.items():
        if "categor" in k.lower() and isinstance(v, str):
            return v
    return None


def category_row(row: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """One exchange row -> (canonical category, values). Times subscribed is taken from the row when given; otherwise bid / offered, computed here. None when not a known category."""
    cat = canon_category(_category_label(row))
    if cat is None:
        return None
    offered, bid = parse_int(_pick(row, _OFFERED_KEYS)), parse_int(_pick(row, _BID_KEYS))
    times_d = parse_decimal(_pick(row, _TIMES_KEYS))
    times = float(times_d) if times_d is not None else None
    if times is None and offered and bid is not None:
        times = round(bid / offered, 4)
    return cat, {"times": times, "offered": offered, "bid": bid, "applications": parse_int(_pick(row, _APPS_KEYS))}


def categories_from_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Keeps the first row of each category (the exchange lists the category before its sub-rows). Raises FormatUnrecognised if no row is a known category."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        got = category_row(row)
        if got is None:
            continue
        cat, vals = got
        if cat not in out:
            out[cat] = vals
    if not out:
        raise FormatUnrecognised("no row with a known bidder category")
    if "nii" not in out and ("bnii" in out or "snii" in out):
        b, s = out.get("bnii"), out.get("snii")
        if b and s and b.get("offered") and s.get("offered") and b.get("bid") is not None and s.get("bid") is not None:
            off, bid = b["offered"] + s["offered"], b["bid"] + s["bid"]
            out["nii"] = {"times": round(bid / off, 4), "offered": off, "bid": bid, "applications": None}
    return out


def find_category_table(obj: Any) -> list[dict[str, Any]] | None:
    """Walks any JSON answer for the list of rows that looks most like a category table (most rows with a known category). None when there is none."""
    best: list[dict[str, Any]] | None = None
    best_n = 0

    def walk(node: Any) -> None:
        nonlocal best, best_n
        if isinstance(node, list):
            dicts = [x for x in node if isinstance(x, dict)]
            n = sum(1 for d in dicts if canon_category(_category_label(d)))
            if n >= 2 and n > best_n:
                best, best_n = dicts, n
            for x in node:
                walk(x)
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
    walk(obj)
    return best


def update_time(obj: Any) -> datetime | None:
    """The exchange's own 'updated at' stamp, e.g. '13-Dec-2026 15:00:00'. None when absent or unreadable (the caller then uses its fetch time)."""
    if not isinstance(obj, dict):
        return None
    for k, v in obj.items():
        if "update" in k.lower() and isinstance(v, str):
            m = re.search(r"\d{1,2}-[A-Za-z]{3}-\d{4} \d{1,2}:\d{2}(?::\d{2})?|\d{1,2}-\d{2}-\d{4} \d{1,2}:\d{2}:\d{2}|\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}:\d{2}", v)
            text = m.group(0) if m else v.strip()      # NSE writes 'Updated as on 11-Dec-2026 17:03:00'
            for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                try:
                    return datetime.strptime(text, fmt)
                except ValueError:
                    continue
    return None


def board_of(row: dict[str, Any]) -> str:
    """'sme' when the exchange marks the issue SME (security type or the SM/ST series), else 'mainboard'."""
    sec = str(row.get("securityType") or row.get("security_type") or row.get("issueType") or "").lower()
    series = str(row.get("series") or "").upper()
    if "sme" in sec or series in {"SM", "ST", "SME"} or row.get("isSme") in (True, "Y", "Yes", "yes"):
        return "sme"
    return "mainboard"


def slug(name: str) -> str:
    s = re.sub(r"\b(limited|ltd|private|pvt)\b\.?", "", name.lower())
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:96] or "unknown"


def issue_fields(row: dict[str, Any], status: str) -> dict[str, Any]:
    """An NSE issue-list row (current, upcoming or past) -> our issue fields. Raises FormatUnrecognised when it has no company name."""
    name = row.get("companyName") or row.get("company") or row.get("company_name")
    if not isinstance(name, str) or not name.strip():
        raise FormatUnrecognised("issue row without a company name")
    symbol = row.get("symbol") if isinstance(row.get("symbol"), str) and row.get("symbol", "").strip() else None
    lo, hi = parse_price_band(row.get("issuePrice") if row.get("priceRange") in (None, "") else row.get("priceRange"))
    fixed = parse_decimal(row.get("issuePrice")) if row.get("priceRange") not in (None, "") else None
    out = {
        "issue_key": (symbol or slug(name)).strip().upper() if symbol else slug(name),
        "symbol": symbol.strip().upper() if symbol else None,
        "company_name": name.strip()[:255],
        "series": (str(row.get("series")).strip()[:8] if row.get("series") else None),
        "board": board_of(row),
        "status": status,
        "open_date": parse_date(row.get("issueStartDate") or row.get("ipoStartDate")),
        "close_date": parse_date(row.get("issueEndDate") or row.get("ipoEndDate")),
        "listing_date": parse_date(row.get("listingDate")),
        "price_low": lo,
        "price_high": hi,
        "issue_price": fixed,                         # past issues: the final price NSE lists; current issues: unknown until fixed
        "shares_offered": parse_int(row.get("noOfSharesOffered")),
    }
    return out


# --- the NSE issue page (api/ipo-detail) -------------------------------------------------------------------------------

_DOC_TITLES = (("draft red herring", "drhp"), ("red herring", "rhp"), ("basis of allotment", "allotment_notice"), ("prospectus", "prospectus"))


def _info_rows(data: Any) -> list[tuple[str, str]]:
    info = data.get("issueInfo") if isinstance(data, dict) else None
    rows = info.get("dataList") if isinstance(info, dict) else None
    out: list[tuple[str, str]] = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and isinstance(r.get("title"), str) and isinstance(r.get("value"), str):
            out.append((r["title"].strip(), r["value"].strip().strip('"').strip()))
    return out


def _amount_cr(text: str) -> Decimal | None:
    """'Rs. 4,250 million' -> 425 (crore); 'Rs. 1,500 crore' / '₹ 1,500 crores' -> 1500. None when no amount with a unit is written."""
    m = re.search(r"(?:rs\.?|₹|inr)\s*([\d,]+(?:\.\d+)?)\s*(million|mn|crores?|cr|lakhs?|billion)\b", text, flags=re.I)
    if not m:
        return None
    v = parse_decimal(m.group(1))
    if v is None:
        return None
    unit = m.group(2).lower()
    factor = {"million": Decimal("0.1"), "mn": Decimal("0.1"), "billion": Decimal(100), "lakh": Decimal("0.01"), "lakhs": Decimal("0.01")}.get(unit, Decimal(1))
    return (v * factor).quantize(Decimal("0.01"))


def _shares_after(text: str, pattern: str) -> int | None:
    m = re.search(pattern + r"[^\d]{0,40}?([\d,]{4,})\s*equity shares", text, flags=re.I)
    return parse_int(m.group(1)) if m else None


def detail_fields(data: Any) -> dict[str, Any]:
    """What the NSE issue page states about an issue: bid lot, price band, the fresh-issue amount, the shares on sale by existing holders, the anchor portion in shares,
    and its offer documents by their own titles. A value the page does not state is None (or absent)."""
    rows = _info_rows(data)
    out: dict[str, Any] = {"lot_size": None, "price_low": None, "price_high": None, "fresh_cr": None, "ofs_shares": None, "ofs_cr": None, "anchor_shares": None,
                           "offered_shares": None, "documents": []}
    for title, value in rows:
        t = title.lower()
        if t == "bid lot" or (out["lot_size"] is None and t.startswith("minimum order")):
            m = re.match(r"([\d,]+)\s*equity shares", value, flags=re.I)
            if m:
                out["lot_size"] = parse_int(m.group(1))
        elif t == "price range":
            out["price_low"], out["price_high"] = parse_price_band(value.split("per")[0])
        elif t == "issue size":
            fresh = re.search(r"fresh issue[^.;]*?(?:rs\.?|₹|inr)\s*[\d,.]+\s*(?:million|mn|crores?|cr|lakhs?|billion)", value, flags=re.I)
            out["fresh_cr"] = _amount_cr(fresh.group(0)) if fresh else None
            # the sale by existing holders is written either in shares ('Offer for Sale (of) up to 3,73,40,400 Equity Shares') or in rupees ('Offer for Sale
            # aggregating upto Rs. 2,870 million'); the anchor part as 'Anchor reservation/allocation portion of N Equity Shares'
            ofs = re.search(r"offer for sale(?P<rest>[^;()]*?)(?=\(|$|;|\band\b anchor)", value, flags=re.I)
            ofs_text = ofs.group("rest") if ofs else ""
            out["ofs_shares"] = _shares_after(ofs_text, r"^") if ofs_text else None
            out["ofs_cr"] = _amount_cr(ofs_text) if ofs_text and out["ofs_shares"] is None else None
            out["anchor_shares"] = _shares_after(value, r"anchor (?:investor )?(?:reservation |allocation )?portion of (?:up ?to)?")
        for needle, kind in _DOC_TITLES:
            if needle in t and re.match(r"^https://", value):
                out["documents"].append((kind, value))
                break
    table, _ = detail_categories(data)
    if table:
        try:
            total = categories_from_rows(table).get("total") or {}
        except FormatUnrecognised:
            total = {}
        if total.get("offered"):
            out["offered_shares"] = int(total["offered"])      # shares open to bids, without the anchor part
    return out


# --- BSE's public IPO pages (app.research.ipo.sources.bse_issues / bse_detail / bse_demand) ---------------------------

def bse_board_of(row: dict[str, Any]) -> str | None:
    """'sme' for BSE's SME Segment, 'mainboard' for its Main Board. None for anything else (a row with no platform at all, e.g. a buyback), so the caller skips it."""
    plat = re.sub(r"\s+", "", str(row.get("eXCHANGE_PLATFORM") or "")).lower()
    if plat == "sme":
        return "sme"
    if plat == "mainboard":
        return "mainboard"
    return None


def bse_issue_fields(row: dict[str, Any]) -> dict[str, Any]:
    """One row of BSE's GetPublicIssue_par_updated answer -> our issue fields. Raises FormatUnrecognised for a row without a company name, one that is not a
    fresh issue (OFS/BuyBack/Rights/etc. are not IPOs), or one that names no exchange platform. BSE gives no symbol (only an internal scrip code) and no lot
    size or document link at this level; those are None here and filled from bse_detail_fields when the issue's own detail page is read."""
    if not isinstance(row, dict):
        raise FormatUnrecognised("BSE issue row is not an object")
    name = row.get("Scrip_Name") or row.get("LONG_NAME")
    if not isinstance(name, str) or not name.strip():
        raise FormatUnrecognised("BSE issue row without a company name")
    if str(row.get("IR_flag") or "").upper() not in {"IPO", "FPO"}:
        raise FormatUnrecognised("not a fresh-issue row (OFS/BuyBack/Rights/etc.)")
    board = bse_board_of(row)
    if board is None:
        raise FormatUnrecognised("BSE issue row names no exchange platform")
    lo, hi = parse_price_band(row.get("Price_Band"))
    return {
        "company_name": name.strip()[:255],
        "board": board,
        "open_date": parse_date(row.get("Start_Dt")),
        "close_date": parse_date(row.get("End_Dt")),
        "price_low": lo,
        "price_high": hi,
        "issue_price": lo if lo is not None and lo == hi else None,
        "shares_offered": parse_int(row.get("IssueSize")),
    }


def bse_detail_rows(data: Any) -> dict[str, str]:
    """BSE's ipo_details_ng answer (a list of label/value rows) as label -> value text. Raises FormatUnrecognised when the shape is not the one known."""
    rows = data.get("TableRows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise FormatUnrecognised("BSE ipo_details_ng answer has no TableRows")
    out: dict[str, str] = {}
    for r in rows:
        if isinstance(r, dict) and isinstance(r.get("Label"), str) and isinstance(r.get("Value"), str):
            out[r["Label"]] = r["Value"]
    if not out:
        raise FormatUnrecognised("BSE ipo_details_ng answer has no usable label/value rows")
    return out


def bse_detail_fields(data: Any) -> dict[str, Any]:
    """Lot size, minimum bid quantity and the offer document link (RHP/prospectus, as BSE zips it) from BSE's issue detail answer. A value BSE does not
    state is None."""
    rows = bse_detail_rows(data)
    doc_url = None
    for label in ("Prospectus & GID", "Prospectus and GID", "Prospectus&GID"):
        v = rows.get(label)
        if isinstance(v, str) and re.match(r"^https?://", v.strip()):
            doc_url = v.strip().replace("http://", "https://")
            break
    return {"lot_size": parse_int(rows.get("Market Lot")), "min_bid_quantity": parse_int(rows.get("Minimum Bid Quantity")), "document_url": doc_url}


def bse_demand_curve(data: Any) -> list[dict[str, Any]]:
    """The price-wise cumulative demand curve from BSE's GetMkt_ISSUE_BBS_IPO answer: [{"price": Decimal, "quantity": int}, ...]. BSE's public pages do not
    give a category-wise (QIB/NII/retail/market-maker) split anywhere, only this price-wise one; a value it does not give (such as that split) stays absent
    rather than guessed. Raises FormatUnrecognised when none of the answer's arrays holds price/quantity rows."""
    if not isinstance(data, dict):
        raise FormatUnrecognised("BSE GetMkt_ISSUE_BBS_IPO answer is not an object")
    rows = None
    for key in sorted((k for k in data if k.startswith("IPONO_")), key=lambda k: int(k.split("_")[1]) if k.split("_")[-1].isdigit() else 0):
        v = data[key]
        if isinstance(v, list) and v and isinstance(v[0], dict) and "Price" in v[0] and "Quantity" in v[0]:
            rows = v
            break
    if rows is None:
        raise FormatUnrecognised("BSE GetMkt_ISSUE_BBS_IPO answer has no price/quantity rows")
    out = []
    for r in rows:
        price, qty = parse_decimal(r.get("Price")), parse_int(r.get("Quantity"))
        if price is not None and qty is not None:
            out.append({"price": price, "quantity": qty})
    if not out:
        raise FormatUnrecognised("BSE demand curve rows had no usable price/quantity pair")
    return out


def detail_categories(data: Any) -> tuple[list[dict[str, Any]] | None, datetime | None]:
    """The consolidated (all exchanges) category table on the NSE issue page and its own update time. The page also holds an NSE-only table ('bidDetails'), which is
    not used when the consolidated one is there, because the published subscription figures are the consolidated ones."""
    if isinstance(data, dict) and isinstance(data.get("activeCat"), dict):
        table = find_category_table(data["activeCat"])
        if table:
            return table, update_time(data["activeCat"])
    return find_category_table(data), update_time(data) if isinstance(data, dict) else None
