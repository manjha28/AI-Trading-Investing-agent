"""Crypto order-block zone board API (Delta Exchange perpetuals, top 20 by liquidity). Read-only: authenticated + email-verified,
no mutations, nothing stored beyond candle history already cached by app.crypto_delta.candles. See services/crypto_zone_board.py
for the disclaimer and the (unvalidated-for-crypto) mechanism this reuses from the NSE equity zone board."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.crypto_delta import require_verified_session
from app.db import get_db
from app.models import UserSession
from app.services import crypto_zone_board as czb

router = APIRouter(prefix="/crypto-zone-board", tags=["crypto-zone-board"])


@router.get("")
def board(active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    b = czb.get_crypto_board(db)
    return {
        "label": b["label"], "built_at": b["built_at"], "universe_size": b["universe_size"], "resolution": b["resolution"],
        "lookback_days": b["lookback_days"], "params": b["params"],
        "bullish": [_card(b["coins"][c["symbol"]]) for c in b["bullish"]], "bearish": [_card(b["coins"][c["symbol"]]) for c in b["bearish"]],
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
    return {"label": b["label"], "found": True, **c}


def _card(c: dict[str, Any]) -> dict[str, Any]:
    return {"symbol": c["symbol"], "last": c["last"], "vwap": c["vwap"], "turnover_usd": c["turnover_usd"],
            "spread_bps": c["spread_bps"], "funding_rate": c["funding_rate"], "zones": c["zones"]}
