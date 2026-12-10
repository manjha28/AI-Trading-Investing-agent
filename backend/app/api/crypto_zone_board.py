"""Crypto order-block zone board API (Delta Exchange perpetuals, top 20 by liquidity). Read-only: authenticated + email-verified,
no mutations, nothing stored beyond candle history already cached by app.crypto_delta.candles. See services/crypto_zone_board.py
for the disclaimer and the (crypto-specific, NOT the equity defaults) mechanism this reuses the detection core from."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.crypto_delta import require_verified_session
from app.db import get_db
from app.models import UserSession
from app.services import crypto_zone_board as czb

router = APIRouter(prefix="/crypto-zone-board", tags=["crypto-zone-board"])


@router.get("")
def board(show_untradeable: bool = Query(default=False), active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    b = czb.get_crypto_board(db)

    def visible(cards: list[dict[str, Any]], direction: str) -> list[dict[str, Any]]:
        out = [c for c in cards if show_untradeable or c["zones"][direction].get("tradeable", True)]
        return out[: czb.CFG.top_n]

    bull_visible = visible(b["bullish"], "bullish")
    bear_visible = visible(b["bearish"], "bearish")
    return {
        "label": b["label"], "built_at": b["built_at"], "universe_size": b["universe_size"], "resolution": b["resolution"],
        "lookback_days": b["lookback_days"], "params": b["params"], "ranking_rule": b["ranking_rule"], "show_untradeable": show_untradeable,
        "bullish": [_card(c) for c in bull_visible], "bullish_total": len(b["bullish"]),
        "bullish_untradeable_hidden": sum(1 for c in b["bullish"] if not c["zones"]["bullish"].get("tradeable", True)),
        "bearish": [_card(c) for c in bear_visible], "bearish_total": len(b["bearish"]),
        "bearish_untradeable_hidden": sum(1 for c in b["bearish"] if not c["zones"]["bearish"].get("tradeable", True)),
        "leaders": [_flow_card(c) for c in b["leaders"]], "laggards": [_flow_card(c) for c in b["laggards"]],
        "coverage": {"universe_size": b["universe_size"], "shown": len(b["coins"]), "skipped": len(b["skipped"])},
        "skipped": b["skipped"][:12],
    }


@router.get("/coins/{symbol}")
def coin(symbol: str, active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    b = czb.get_crypto_board(db)
    sym = symbol.upper()
    c = b["coins"].get(sym)
    if c is None:
        why = next((s for s in b["skipped"] if s["symbol"].upper() == sym), None)
        return {"label": b["label"], "found": False, "symbol": sym, "reason": why["detail"] if why else f"{sym} is not in the current top-{b['universe_size']}-liquidity universe."}
    # c is the SAME dict object cached in the board - never mutate it (.pop would corrupt the cache for every
    # later reader). Build a new dict instead: everything except _detail, then _detail's own keys merged in.
    without_detail = {k: v for k, v in c.items() if k != "_detail"}
    return {"label": b["label"], "found": True, **without_detail, **c.get("_detail", {})}


def _card(c: dict[str, Any]) -> dict[str, Any]:
    return {"symbol": c["symbol"], "last": c["last"], "vwap": c["vwap"], "turnover_usd": c["turnover_usd"],
            "spread_bps": c["spread_bps"], "funding_rate": c["funding_rate"], "zones": c["zones"], "change_24h_pct": c.get("change_24h_pct")}


def _flow_card(c: dict[str, Any]) -> dict[str, Any]:
    return {"symbol": c["symbol"], "change_24h_pct": c.get("change_24h_pct"), "path": c.get("path_24h", [])}
