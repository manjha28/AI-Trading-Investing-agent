"""Every company listed on NSE and BSE, for the nightly stock research and the multibagger screen (owner's ask, 14 Dec 2026: "performed daily on every stock listed in NSE and BSE").

Source: the Dhan instrument master already held in memory (the warm loop downloads it; nothing is downloaded here). A row counts as a listed stock when it is an NSE or BSE
cash-segment equity whose ISIN is a company's equity share (INE + issuer + security type 01). That one rule keeps out mutual funds and ETFs (INF...), REITs/InvITs, partly paid shares,
rights entitlements and debt, whatever series or BSE group code the exchange uses. One instrument per company (ISIN): the NSE listing when the company trades on NSE, the BSE listing
only for companies listed on BSE alone, so a dual-listed company is researched once. Missing rows are created as ordinary Dhan-mapped instruments (the same shape a Market watch
search creates); nothing else about an existing instrument is changed except a NULL ``instrument_kind`` becoming 'stock'."""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Instrument, InstrumentProviderIdentifier

logger = logging.getLogger(__name__)

EQUITY_SHARE_ISIN = re.compile(r"^INE[A-Z0-9]{4}01[A-Z0-9]{2}[0-9]$")
SERIES_RANK = {"EQ": 0, "BE": 1, "BZ": 2, "SM": 3, "ST": 4}          # NSE: normal market first, then trade-for-trade and SME; BSE group codes all rank after
_lock = threading.Lock()
_cache: dict[str, Any] = {"stamp": None, "ids": None, "counts": None}


def listed_rows(rows: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    """One master row per company (ISIN), NSE preferred, sorted NSE first then by symbol. Pure: tests pass fixture rows."""
    best: dict[str, tuple[tuple[int, int, str], dict[str, str]]] = {}
    for r in rows:
        exch = (r.get("EXCH_ID") or "").strip().upper()
        if exch not in ("NSE", "BSE") or (r.get("SEGMENT") or "").strip().upper() != "E" or (r.get("INSTRUMENT") or "").strip().upper() != "EQUITY":
            continue
        sid = (r.get("SECURITY_ID") or "").strip()
        isin = (r.get("ISIN") or "").strip().upper()
        if not sid.isdigit() or not EQUITY_SHARE_ISIN.match(isin) or not symbol_of(r):
            continue
        key = (0 if exch == "NSE" else 1, SERIES_RANK.get((r.get("SERIES") or "").strip().upper(), 9), sid)
        if isin not in best or key < best[isin][0]:
            best[isin] = (key, r)
    out = [r for _k, r in best.values()]
    out.sort(key=lambda r: (0 if r["EXCH_ID"].strip().upper() == "NSE" else 1, symbol_of(r)))
    return out


def symbol_of(row: dict[str, str]) -> str:
    """The same symbol rule as the Dhan market-data candidate (underlying symbol first)."""
    return ((row.get("UNDERLYING_SYMBOL") or "").strip() or (row.get("SYMBOL_NAME") or "").strip().removesuffix("-EQ")).upper()[:64]


def _candidate(row: dict[str, str]) -> Any:
    from app.provider_adapters import candidate_for_instrument, dhan_provider_instrument_id
    exch = row["EXCH_ID"].strip().upper()
    segment = "NSE_EQ" if exch == "NSE" else "BSE_EQ"
    sym = symbol_of(row)
    name = ((row.get("DISPLAY_NAME") or "").strip() or sym)[:160]
    return candidate_for_instrument("dhan", dhan_provider_instrument_id(row["SECURITY_ID"].strip(), segment), sym, symbol=sym, display_name=name, asset_class="equity",
                                    venue=exch, currency="INR", country="IN", timezone_name="Asia/Kolkata").model_copy(update={"is_verified": True})


def ensure_instruments(db: Session, rows: list[dict[str, str]], *, now: datetime | None = None, batch: int = 200) -> list[Any]:
    """Instrument ids for ``rows`` (in order), creating any that are missing. Existing Dhan mappings are found in one query; only new rows go through the
    race-safe upsert. Commits in batches. A row that cannot be stored is skipped and counted in the log, never invented."""
    from app.api.market_data import _upsert_provider_instrument
    from app.provider_adapters import dhan_provider_instrument_id
    now = now or datetime.now(timezone.utc)
    known: dict[str, Any] = {}
    for pid, known_id in db.execute(select(InstrumentProviderIdentifier.provider_instrument_id, InstrumentProviderIdentifier.instrument_id).where(
            InstrumentProviderIdentifier.provider == "dhan")):
        known[pid] = known_id
    ids: list[Any] = []
    created = failed = 0
    for n, row in enumerate(rows, 1):
        sid = row["SECURITY_ID"].strip()
        seg = "NSE_EQ" if row["EXCH_ID"].strip().upper() == "NSE" else "BSE_EQ"
        iid = known.get(dhan_provider_instrument_id(sid, seg))
        if iid is None:
            try:
                inst = _upsert_provider_instrument(db, _candidate(row), now)
                if inst.instrument_kind is None:
                    inst.instrument_kind = "stock"          # the row passed the equity-share ISIN rule
                iid = inst.id
                created += 1
            except Exception as exc:  # noqa: BLE001 - one bad master row must not stop the rest
                db.rollback()
                failed += 1
                logger.warning("listed_universe_row_failed symbol=%s error_class=%s", symbol_of(row), type(exc).__name__)
                continue
            if created % batch == 0:
                db.commit()
        ids.append(iid)
    db.commit()
    if created or failed:
        logger.info("listed_universe_instruments created=%d failed=%d total=%d", created, failed, len(ids))
    return ids


def listed_instrument_ids(db: Session, *, rows: list[dict[str, str]] | None = None) -> list[Any]:
    """Instrument ids of every listed company, NSE first. Rebuilt once per downloaded master (cached by its timestamp); empty when no master is loaded yet
    (the caller then keeps its own universe: nothing is guessed)."""
    stamp: Any = "fixture"
    if rows is None:
        from app.broker_adapters import DhanAdapter
        cached = DhanAdapter._scrip_master_cache
        if cached is None:
            return []
        stamp, rows = cached[0], cached[1]
    with _lock:
        if _cache["stamp"] == stamp and _cache["ids"] is not None and stamp != "fixture":
            return list(_cache["ids"])
        chosen = listed_rows(rows)
        ids = ensure_instruments(db, chosen)
        nse = sum(1 for r in chosen if r["EXCH_ID"].strip().upper() == "NSE")
        counts = {"listed_companies": len(chosen), "nse": nse, "bse_only": len(chosen) - nse, "stored": len(ids)}
        _cache.update(stamp=stamp, ids=ids, counts=counts)
        logger.info("listed_universe %s", counts)
        return list(ids)


def counts() -> dict[str, int] | None:
    return _cache.get("counts")


def listed_instruments(db: Session, *, rows: list[dict[str, str]] | None = None) -> list[Instrument]:
    ids = listed_instrument_ids(db, rows=rows)
    if not ids:
        return []
    by_id: dict[Any, Instrument] = {}
    for i in range(0, len(ids), 1000):
        for inst in db.scalars(select(Instrument).where(Instrument.id.in_(ids[i:i + 1000]), Instrument.is_synthetic.is_(False))):
            by_id[inst.id] = inst
    return [by_id[i] for i in ids if i in by_id]
