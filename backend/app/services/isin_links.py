"""Matching exchange filings to companies by ISIN, so a filing stays with its company after a symbol change (renames) or a share split (which changes the
ISIN's last digits but not the issuer part).

An Indian company's equity-share ISIN is INE + a 4-character issuer code + security type 01 + a serial + a check digit. The first nine characters
(INE + issuer + 01) are the same for the company's equity before and after a split, so filings are matched on that issuer key. Any other ISIN is matched
exactly. Instruments get their ISIN from the Dhan master through their Dhan security id; nothing is guessed."""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable

logger = logging.getLogger(__name__)

ISIN = re.compile(r"^IN[A-Z0-9]{9}[0-9]$")
_EQUITY_KEY = re.compile(r"^INE[A-Z0-9]{4}01")


def clean_isin(value: Any) -> str | None:
    s = str(value or "").strip().upper()
    return s if ISIN.match(s) else None


def payload_isin(data: dict[str, Any]) -> str | None:
    """The filing company's ISIN as NSE sends it (announcements and board meetings: sm_isin; results and corporate actions: isin)."""
    return clean_isin(data.get("sm_isin") or data.get("isin"))


def issuer_key(isin: str | None) -> str | None:
    if not isin:
        return None
    m = _EQUITY_KEY.match(isin)
    return m.group(0) if m else isin


def key_bounds(key: str) -> tuple[str, str]:
    """ISINs sharing this key lie in [low, high] (ISIN characters are 0-9 and A-Z, so padding with Z is the top)."""
    return key, key + "Z" * (12 - len(key))


def sync_instrument_isins(db: Any, rows: Iterable[dict[str, str]] | None = None) -> dict[str, int]:
    """Store the Dhan master's ISIN on every NSE/BSE cash-equity instrument mapped to a Dhan security id, then unlink NSE filings that an earlier symbol
    match tied to a company with a different ISIN (they are matched again by ISIN on the next pass). Returns counts."""
    from sqlalchemy import select

    from app.models import Instrument, InstrumentProviderIdentifier
    from app.provider_adapters import dhan_provider_instrument_id
    if rows is None:
        from app.broker_adapters import DhanAdapter
        cached = DhanAdapter._scrip_master_cache
        if cached is None:
            return {"updated": 0, "skipped_no_master": 1}
        rows = cached[1]
    by_pid: dict[str, str] = {}
    for r in rows:
        exch = (r.get("EXCH_ID") or "").strip().upper()
        if exch not in ("NSE", "BSE") or (r.get("SEGMENT") or "").strip().upper() != "E":
            continue
        isin, sid = clean_isin(r.get("ISIN")), (r.get("SECURITY_ID") or "").strip()
        if isin and sid:
            by_pid[dhan_provider_instrument_id(sid, "NSE_EQ" if exch == "NSE" else "BSE_EQ")] = isin
    updated = 0
    pairs = db.execute(select(InstrumentProviderIdentifier.instrument_id, InstrumentProviderIdentifier.provider_instrument_id).where(
        InstrumentProviderIdentifier.provider == "dhan")).all()
    isin_of = {iid: by_pid[pid] for iid, pid in pairs if pid in by_pid}
    for k in range(0, len(isin_of), 1000):
        chunk = list(isin_of)[k:k + 1000]
        for inst in db.scalars(select(Instrument).where(Instrument.id.in_(chunk))):
            if inst.isin != isin_of[inst.id]:
                inst.isin = isin_of[inst.id]
                updated += 1
    db.commit()
    unlinked = unlink_mismatched(db)
    return {"updated": updated, "known": len(isin_of), "filings_unlinked": unlinked}


def unlink_mismatched(db: Any) -> int:
    """NSE filings linked to an instrument whose ISIN has a different issuer key are unlinked (a reused symbol tied them to the wrong company)."""
    from sqlalchemy import func, select, update

    from app.models import Instrument, NewsItem
    bad = []
    rows = db.execute(select(NewsItem.id, NewsItem.isin, Instrument.isin).join(Instrument, Instrument.id == NewsItem.instrument_id).where(
        NewsItem.source == "nse", NewsItem.isin.is_not(None), Instrument.isin.is_not(None),
        func.substr(NewsItem.isin, 1, 9) != func.substr(Instrument.isin, 1, 9))).all()
    for nid, a, b in rows:
        if issuer_key(a) != issuer_key(b):
            bad.append(nid)
    for k in range(0, len(bad), 1000):
        db.execute(update(NewsItem).where(NewsItem.id.in_(bad[k:k + 1000])).values(instrument_id=None))
    db.commit()
    if bad:
        logger.info("nse_filings_unlinked_isin_mismatch count=%d", len(bad))
    return len(bad)


def unresolved(db: Any, since: Any) -> tuple[set[str], set[str]]:
    """Unlinked NSE filings published on or after ``since`` (a timezone-aware datetime): their issuer keys, and the symbols of those without an ISIN.
    A company whose key or symbol is in here may have filings that are not matched to it."""
    from sqlalchemy import select

    from app.models import NewsItem
    keys: set[str] = set()
    symbols: set[str] = set()
    for isin, sym in db.execute(select(NewsItem.isin, NewsItem.symbol_raw).where(
            NewsItem.source == "nse", NewsItem.instrument_id.is_(None), NewsItem.published_at >= since).distinct()):
        if isin:
            keys.add(issuer_key(isin))
        elif sym:
            symbols.add(sym.strip().upper())
    return keys, symbols
