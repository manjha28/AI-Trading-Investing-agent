"""Fetching from the exchanges, politely and with every answer kept on disk (app.services.nse_data.PoliteNse: one request every 2.2 s or more, stops after 5 failures in a
row, a 404 is 'not available' rather than a failure). Only public pages; no sign-in, no terms accepted, nothing submitted.

The endpoints below were taken from the NSE IPO pages' own calls and could not be opened from where this code was written, so every answer is stored raw and the parsers
refuse shapes they do not know (``probe`` reports what each endpoint returned)."""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.services.nse_data import NseBlocked, NseDocumentUnavailable, PoliteNse

logger = logging.getLogger(__name__)

NSE_API = "https://www.nseindia.in/api"
ENDPOINTS = {
    "current": NSE_API + "/ipo-current-issue",
    "upcoming": NSE_API + "/all-upcoming-issues?category=ipo",
    "past": NSE_API + "/public-past-issues",
    "active_category": NSE_API + "/ipo-active-category",
    "detail": NSE_API + "/ipo-detail",
    "offer_docs": NSE_API + "/corporates/offerdocs",
}


class IpoSourceOff(RuntimeError):
    """IPO_NSE_ENABLED is false: nothing may call NSE for IPO data."""


def client(raw_dir: str | Path | None = None, budget: int | None = None) -> PoliteNse:
    if not settings.ipo_nse_enabled:
        raise IpoSourceOff("IPO_NSE_ENABLED is off, so NSE's IPO pages are not fetched.")
    return PoliteNse(raw_dir or settings.ipo_raw_dir, min_interval=max(2.2, settings.nse_min_interval_seconds), budget=budget)


def _get(c: PoliteNse, url: str, params: dict[str, Any] | None = None) -> Any:
    def fn() -> Any:
        return c._api()._transport.request(url, params=params).json()
    return fn


def current(c: PoliteNse, *, ttl_hours: float = 0.4) -> list[dict[str, Any]]:
    data = c.json_call("ipo_current", _get(c, ENDPOINTS["current"]), ttl_hours=ttl_hours)
    return data if isinstance(data, list) else []


def upcoming(c: PoliteNse, *, ttl_hours: float = 6.0) -> list[dict[str, Any]]:
    data = c.json_call("ipo_upcoming", _get(c, ENDPOINTS["upcoming"]), ttl_hours=ttl_hours)
    return data if isinstance(data, list) else []


def past(c: PoliteNse, start: date, end: date, *, security_type: str = "equity") -> list[dict[str, Any]]:
    """Past issues between two dates. A finished year never changes, so its answer is kept for a long time."""
    ttl = 24 * 365.0 if end.year < datetime.now(timezone.utc).year else 20.0
    params = {"from_date": start.strftime("%d-%m-%Y"), "to_date": end.strftime("%d-%m-%Y"), "security_type": security_type}
    data = c.json_call(f"ipo_past_{security_type}_{start:%Y%m%d}_{end:%Y%m%d}", _get(c, ENDPOINTS["past"], params), ttl_hours=ttl)
    return data if isinstance(data, list) else []


def active_category(c: PoliteNse, symbol: str, *, now: datetime | None = None, ttl_hours: float = 0.4) -> Any:
    """Category-wise bids of an open issue. Cached per half hour so each snapshot is a separate file."""
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d_%H") + ("00" if now.minute < 30 else "30")
    return c.json_call(f"ipo_cat_{symbol}_{stamp}", _get(c, ENDPOINTS["active_category"], {"symbol": symbol}), ttl_hours=ttl_hours, now=now)


def detail(c: PoliteNse, symbol: str, series: str | None, *, ttl_hours: float = 20.0) -> Any:
    params = {"symbol": symbol, "series": series or "EQ"}
    return c.json_call(f"ipo_detail_{symbol}_{series or 'EQ'}", _get(c, ENDPOINTS["detail"], params), ttl_hours=ttl_hours)


def offer_documents(c: PoliteNse, *, ttl_hours: float = 20.0) -> Any:
    return c.json_call("ipo_offer_docs", _get(c, ENDPOINTS["offer_docs"], {"index": "equities"}), ttl_hours=ttl_hours)


ZIP_MAX_PDF_BYTES = 300 * 1024 * 1024        # an offer document is tens of MB; anything far larger inside a zip is refused, not unpacked


def pdf(c: PoliteNse, url: str) -> bytes:
    """A document on an exchange or SEBI page. Immutable once filed, so it is kept forever. NSE publishes offer documents of current issues as a zip holding the PDF:
    the largest PDF inside is used (the offer document itself; a zip may also hold an addendum)."""
    if not re.match(r"^https://([a-z0-9-]+\.)*(nseindia\.com|nseindia\.in|bseindia\.com|sebi\.gov\.in)/", url):
        raise NseDocumentUnavailable("not an exchange or SEBI address")
    content = c.document(url)
    if content[:4] == b"PK\x03\x04":         # the download helper unpacks a zip's first file itself; a zip that is still a zip is unpacked here
        return pdf_from_zip(content)
    if b"%PDF" not in content[:1024]:
        raise NseDocumentUnavailable("the download is not a PDF")
    return content


def pdf_from_zip(content: bytes) -> bytes:
    import io
    import zipfile
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise NseDocumentUnavailable("the zip file could not be opened") from exc
    pdfs = [i for i in zf.infolist() if i.filename.lower().endswith(".pdf") and not i.is_dir()]
    if not pdfs:
        raise NseDocumentUnavailable("the zip file holds no PDF")
    best = max(pdfs, key=lambda i: i.file_size)
    if best.file_size > ZIP_MAX_PDF_BYTES:
        raise NseDocumentUnavailable("the PDF inside the zip is too large to read")
    with zf.open(best) as fh:
        data = fh.read(ZIP_MAX_PDF_BYTES + 1)
    if len(data) > ZIP_MAX_PDF_BYTES:
        raise NseDocumentUnavailable("the PDF inside the zip is too large to read")
    return data


_EXCHANGE_HOST = re.compile(r"^https://([a-z0-9-]+\.)*(nseindia\.com|nseindia\.in|bseindia\.com|sebi\.gov\.in)/")


def document_url(value: Any) -> str | None:
    """One offer-document address (a PDF, or the zip NSE wraps it in) on an exchange or SEBI host, as https. None for anything else."""
    if not isinstance(value, str):
        return None
    u = value.strip().replace("http://", "https://")
    if not _EXCHANGE_HOST.match(u) or not re.search(r"\.(pdf|zip)$", u, flags=re.I):
        return None
    return u


def pdf_links(obj: Any) -> list[str]:
    """Every PDF address an answer holds, in order, without duplicates. Only exchange and SEBI hosts are kept."""
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str):
            for u in re.findall(r"https?://[^\s\"'<>]+?\.pdf", node, flags=re.I):
                u = u.replace("http://", "https://")
                if _EXCHANGE_HOST.match(u) and u not in found:
                    found.append(u)
    walk(obj)
    return found


def document_kind(text: str) -> str | None:
    """Which offer document a label or address names. None when it does not say."""
    t = text.lower()
    if "draft" in t or "drhp" in t:
        return "drhp"
    if "red herring" in t or re.search(r"\brhp\b", t):
        return "rhp"
    if "basis of allotment" in t or "/adv_" in t or "allotment" in t:
        return "allotment_notice"
    if "prospectus" in t:
        return "prospectus"
    return None


def probe(c: PoliteNse, symbol: str | None = None) -> dict[str, Any]:
    """One call to each endpoint, reporting the shape of each answer (top-level type, keys, row count). Used by the history script's --probe on the server."""
    from app.research.ipo import parse as P
    report: dict[str, Any] = {}
    calls: list[tuple[str, Any]] = [("current", lambda: current(c, ttl_hours=0)), ("upcoming", lambda: upcoming(c, ttl_hours=0)),
                                    ("past", lambda: past(c, date(date.today().year, 1, 1), date.today()))]
    if symbol:
        calls += [("active_category", lambda: active_category(c, symbol, ttl_hours=0)), ("detail", lambda: detail(c, symbol, "EQ", ttl_hours=0))]
    calls.append(("offer_docs", lambda: offer_documents(c, ttl_hours=0)))
    for name, fn in calls:
        try:
            data = fn()
        except (NseBlocked, NseDocumentUnavailable) as exc:
            report[name] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            continue
        except Exception as exc:  # noqa: BLE001 - a probe reports every failure instead of stopping
            report[name] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            continue
        entry: dict[str, Any] = {"ok": True, "type": type(data).__name__}
        if isinstance(data, list):
            entry["rows"] = len(data)
            entry["keys"] = sorted(data[0].keys()) if data and isinstance(data[0], dict) else []
        elif isinstance(data, dict):
            entry["keys"] = sorted(data.keys())[:40]
        table = P.find_category_table(data)
        entry["category_rows"] = len(table) if table else 0
        entry["pdf_links"] = len(pdf_links(data))
        report[name] = entry
    return report
