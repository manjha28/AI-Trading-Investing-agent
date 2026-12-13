"""Sectors for IPOs, so "similar past issues" compares like with like.

A listed company's sector is the classification its data provider reports (Dhan Company Info first, then the stored instrument snapshot), read from the app's
own tables; nothing is guessed from the company's name. An issue that has not listed yet takes the sector most of its listed peers share, where the peers are the
companies its offer document names in the comparison with listed industry peers (the reader's checked answer). No peers matched: the sector stays unknown.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Instrument, InstrumentSnapshot, ValuationProviderInput

PROVIDER_ORDER = ("dhan", "screener", "yahoo")
_DROP = {"limited", "ltd", "the", "india", "pvt", "private", "co", "company", "and"}
MIN_NAME = 6          # a normalised peer name shorter than this ("abc") would match too much text


def _norm(text: str) -> str:
    words = re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split()
    return " ".join(w for w in words if w not in _DROP)


def _clean(v: str | None) -> str | None:
    v = (v or "").strip()
    return v or None


def classify(db: Session, symbols: set[str]) -> dict[str, dict[str, str | None]]:
    """Upper-case NSE symbol -> {"sector", "industry"} for the symbols the app holds a classification for."""
    syms = {s.upper() for s in symbols if s}
    if not syms:
        return {}
    insts = {i.id: i.symbol.upper() for i in db.scalars(select(Instrument).where(func.upper(Instrument.symbol).in_(syms), Instrument.venue == "NSE",
                                                                                Instrument.asset_class == "equity", Instrument.is_synthetic.is_(False)))}
    if not insts:
        return {}
    found: dict[str, dict[str, tuple[int, str]]] = {}
    for row in db.scalars(select(ValuationProviderInput).where(ValuationProviderInput.instrument_id.in_(insts), ValuationProviderInput.metric.in_(("sector", "industry")))):
        text = _clean(row.text_value)
        if text is None:
            continue
        rank = PROVIDER_ORDER.index(row.provider) if row.provider in PROVIDER_ORDER else len(PROVIDER_ORDER)
        slot = found.setdefault(insts[row.instrument_id], {})
        if row.metric not in slot or rank < slot[row.metric][0]:
            slot[row.metric] = (rank, text)
    for snap in db.scalars(select(InstrumentSnapshot).where(InstrumentSnapshot.instrument_id.in_(insts))):
        slot = found.setdefault(insts[snap.instrument_id], {})
        for metric in ("sector", "industry"):
            text = _clean(getattr(snap, metric))
            if text is not None and metric not in slot:
                slot[metric] = (99, text)
    return {sym: {"sector": v.get("sector", (0, None))[1], "industry": v.get("industry", (0, None))[1]} for sym, v in found.items() if v}


def peers_named(db: Session, text: str) -> list[str]:
    """NSE symbols of classified listed companies whose names appear in the document's peer comparison text."""
    hay = f" {_norm(text)} "
    if len(hay.strip()) < MIN_NAME:
        return []
    rows = db.execute(select(Instrument.symbol, Instrument.display_name).join(ValuationProviderInput, ValuationProviderInput.instrument_id == Instrument.id)
                      .where(Instrument.venue == "NSE", Instrument.asset_class == "equity", Instrument.is_synthetic.is_(False),
                             ValuationProviderInput.metric == "sector").distinct()).all()
    out: list[str] = []
    for symbol, name in rows:
        n = _norm(name or "")
        if len(n) >= MIN_NAME and f" {n} " in hay and symbol.upper() not in out:
            out.append(symbol.upper())
    return out


def issue_sector(db: Session, symbol: str | None, status: str, answers: dict[str, Any] | None, facts: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """{"sector", "industry", "basis": "listed" | "peers", "peers": [symbols]} or None when the sector is not known. The peers are matched in the reader's checked
    answer and in the peer-comparison pages the code kept from the document (documents.peer_text)."""
    if symbol and status == "listed":
        own = classify(db, {symbol}).get(symbol.upper())
        if own and own.get("sector"):
            return {**own, "basis": "listed", "peers": []}
    a = (answers or {}).get("peer_pe") or {}
    text = f"{a.get('summary') or ''} {a.get('quote') or ''}" if a.get("verified") else ""
    text += " " + str(((facts or {}).get("peers") or {}).get("text") or "")
    if not text.strip():
        return None
    peers = [p for p in peers_named(db, text) if not symbol or p != symbol.upper()]
    known = classify(db, set(peers))
    votes = Counter(v["sector"] for v in known.values() if v.get("sector"))
    if not votes:
        return None
    sector, _ = votes.most_common(1)[0]
    industries = Counter(v["industry"] for v in known.values() if v.get("sector") == sector and v.get("industry"))
    return {"sector": sector, "industry": industries.most_common(1)[0][0] if industries else None, "basis": "peers",
            "peers": [p for p in peers if (known.get(p) or {}).get("sector") == sector]}


def peer_pe(db: Session, symbols: list[str]) -> tuple[float | None, int]:
    """Median trailing P/E of the given listed peers from the app's stored valuations (Dhan first, then Screener, then Yahoo), and how many had one. Loss-makers
    (no positive P/E) are left out."""
    syms = {s.upper() for s in symbols if s}
    if not syms:
        return None, 0
    insts = {i.id: i.symbol.upper() for i in db.scalars(select(Instrument).where(func.upper(Instrument.symbol).in_(syms), Instrument.venue == "NSE",
                                                                                Instrument.asset_class == "equity", Instrument.is_synthetic.is_(False)))}
    if not insts:
        return None, 0
    best: dict[str, tuple[int, float]] = {}
    for row in db.scalars(select(ValuationProviderInput).where(ValuationProviderInput.instrument_id.in_(insts), ValuationProviderInput.metric == "pe")):
        if row.value is None or row.value <= 0:
            continue
        rank = PROVIDER_ORDER.index(row.provider) if row.provider in PROVIDER_ORDER else len(PROVIDER_ORDER)
        sym = insts[row.instrument_id]
        if sym not in best or rank < best[sym][0]:
            best[sym] = (rank, float(row.value))
    vals = sorted(v for _r, v in best.values())
    if not vals:
        return None, 0
    n = len(vals)
    med = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2
    return med, n
