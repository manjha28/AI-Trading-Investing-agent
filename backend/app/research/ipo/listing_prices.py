"""Listing prices as they traded, from NSE's own daily price file (the equity bhavcopy) for that date.

Dhan's daily history, which the app uses for everything else, is adjusted for later splits and bonuses: a stock that split 1:5 years after listing shows its
listing day at a fifth of the price it actually traded at, which reads as a large listing loss. Dhan cannot give the price as traded, so for the listing day and
the day-30 close the price comes from NSE's file for that date. Each day's file is kept on disk (only the open and close of company shares), so it is fetched once."""
from __future__ import annotations

import csv
import io
import logging
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.services.nse_data import NseBlocked, NseDocumentUnavailable, PoliteNse

logger = logging.getLogger(__name__)
KEEP_SERIES = ("EQ", "BE", "BZ")          # mainboard equity series; EQ is preferred when a symbol trades in more than one


def _dec(v: Any) -> Decimal | None:
    try:
        d = Decimal(str(v).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() and d > 0 else None


def parse_day(text: str) -> dict[str, tuple[Decimal | None, Decimal]]:
    """{symbol: (open, close)} of company shares from one day's bhavcopy, legacy (before July 2024) or UDIFF format."""
    out: dict[str, tuple[Decimal | None, Decimal, int]] = {}
    for raw in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        r = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
        if "TCKRSYMB" in r:                                                       # UDIFF
            if r.get("FININSTRMTP", "STK") != "STK":
                continue
            sym, series, op, cl = r.get("TCKRSYMB"), r.get("SCTYSRS"), r.get("OPNPRIC"), r.get("CLSPRIC")
        else:                                                                     # legacy
            sym, series, op, cl = r.get("SYMBOL"), r.get("SERIES"), r.get("OPEN"), r.get("CLOSE")
        series = (series or "").upper()
        close = _dec(cl)
        if not sym or series not in KEEP_SERIES or close is None:
            continue
        rank = KEEP_SERIES.index(series)
        sym = sym.upper()
        if sym not in out or rank < out[sym][2]:
            out[sym] = (_dec(op), close, rank)
    return {k: (v[0], v[1]) for k, v in out.items()}


def _cache(c: PoliteNse) -> Path:
    p = Path(c.raw_dir) / "bhav_ipo"
    p.mkdir(parents=True, exist_ok=True)
    return p


def day_prices(c: PoliteNse, day: date) -> dict[str, tuple[Decimal | None, Decimal]] | None:
    """One trading day's open and close per symbol as traded, from the cache or NSE. None when NSE has no file for the date or cannot be reached now
    (a missing reference is never a reason to stop; the outcome then stays on Dhan's prices, unchecked)."""
    folder = _cache(c)
    path, none = folder / f"{day:%Y%m%d}.csv", folder / f"{day:%Y%m%d}.none"
    if none.exists():
        return None
    if path.exists():
        with path.open(newline="") as fh:
            return {r["symbol"]: (_dec(r["open"]), Decimal(r["close"])) for r in csv.DictReader(fh)}

    def get() -> str:
        p = Path(c._api().equity_bhavcopy(day))
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        finally:
            p.unlink(missing_ok=True)
    try:
        text = c._guarded(get)
    except NseDocumentUnavailable:
        none.touch()
        return None
    except NseBlocked as exc:
        logger.info("ipo_listing_prices_unavailable day=%s reason=%s", day, str(exc)[:80])
        return None
    rows = parse_day(text)
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(("symbol", "open", "close"))
        for sym, (op, cl) in sorted(rows.items()):
            w.writerow((sym, "" if op is None else str(op), str(cl)))
    return rows


def price_on(c: PoliteNse, symbol: str, day: date) -> tuple[Decimal | None, Decimal] | None:
    rows = day_prices(c, day)
    return None if rows is None else rows.get(symbol.upper())
