"""Live-trading gate (feature review fix 1, owner's go on 13 Dec 2026): a strategy may be switched to live orders only after its own paper
record, after charges, shows an edge.

The rule, applied when a Dhan forward test, a Delta forward test or a Delta scanner is switched live (and for scanners again before each order):
- at least MIN_PAPER_TRADES closed paper trades, counted after charges and slippage;
- total net P&L of those trades above zero.

The record is the same strategy run on paper: for a Dhan test, any of the owner's forward tests with the same strategy and the same definition;
for a Delta test, any of the owner's Delta forward tests with the same candle size and the same parameters; for a scanner, its own paper run.
A missing or unreadable record blocks (fail closed). Switching live OFF is never gated.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

MIN_PAPER_TRADES = 100
RULE = (f"Live orders need a paper record of at least {MIN_PAPER_TRADES} closed trades for this strategy, "
        "with total net P&L after charges above zero.")


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def record_block(trades: int | None, net: Any, unit: str = "") -> str | None:
    """Why a paper record is not enough for live orders, or None when it is."""
    net_value = _decimal(net)
    if not trades or net_value is None:
        return f"No paper record yet. {RULE}"
    if trades < MIN_PAPER_TRADES:
        return f"Only {trades} closed paper trades so far. {RULE}"
    if net_value <= 0:
        return f"The paper record loses money after charges ({trades} trades, net {unit}{net_value.normalize():f}). {RULE}"
    return None


def _best(records: list[tuple[int | None, Any]], unit: str) -> str | None:
    """None if any record passes; otherwise the reason for the record with the most trades."""
    if not records:
        return record_block(None, None, unit)
    reasons = [record_block(t, n, unit) for t, n in records]
    if any(r is None for r in reasons):
        return None
    most = max(range(len(records)), key=lambda i: records[i][0] or 0)
    return reasons[most]


def _summary_record(snapshot: dict[str, Any] | None) -> tuple[int | None, Any]:
    summary = (snapshot or {}).get("summary") or {}
    return summary.get("closed_trades"), summary.get("net_pnl")


def dhan_test_block(db: Session, user_id: UUID, strategy_key: str, definition_hash: str) -> str | None:
    from app.models import ForwardTest
    rows = db.scalars(select(ForwardTest).where(ForwardTest.user_id == user_id, ForwardTest.strategy_key == strategy_key,
                                                ForwardTest.definition_hash == definition_hash)).all()
    return _best([_summary_record(r.snapshot) for r in rows], "₹")


def _delta_params(params: dict[str, Any] | None) -> tuple[str, ...]:
    p = params or {}
    return tuple(str(_decimal(p.get(k, d))) for k, d in (("ema", 5), ("rr", 3), ("direction", -1), ("stop_buffer_pct", 0)))


def delta_test_block(db: Session, user_id: UUID, resolution: str, params: dict[str, Any] | None) -> str | None:
    from app.models.crypto_delta import CryptoForwardTest
    rows = db.scalars(select(CryptoForwardTest).where(CryptoForwardTest.user_id == user_id, CryptoForwardTest.resolution == resolution)).all()
    wanted = _delta_params(params)
    return _best([_summary_record(r.snapshot) for r in rows if _delta_params(r.params) == wanted], "$")


def scanner_block(snapshot: dict[str, Any] | None) -> str | None:
    snap = snapshot or {}
    trades = snap.get("trades")
    return record_block(len(trades) if isinstance(trades, list) else None, snap.get("total_net_pnl"), "$")
