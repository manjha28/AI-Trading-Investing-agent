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
    if not re.fullmatch(r"-?\d+(\.\d+)?", s):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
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
            for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                try:
                    return datetime.strptime(v.strip().split(" IST")[0], fmt)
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
