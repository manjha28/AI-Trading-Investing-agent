"""Order-block zone board API. Read-only: authenticated + email-verified, no mutations, nothing stored. Market data is shared; only the "held" flag and the holdings universe are per user
(the caller's own open positions). Zones are context, not signals or orders (see services/zone_board.py). Decision support, not investment advice."""
from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.crypto_delta import require_verified_session
from app.db import get_db
from app.models import Instrument, Portfolio, PortfolioTransaction, UserSession
from app.services import zone_board as zb
from app.services import zone_chart as zch
from app.services import zone_context as zc

router = APIRouter(prefix="/zone-board", tags=["zone-board"])
Universe = Literal["all", "fno", "held"]
HIDDEN_EXAMPLES = 12
GRID = [f"{(555 + i) // 60:02d}:{(555 + i) % 60:02d}" for i in range(zb.SESSION_SLOTS)]


def held_symbols(db: Session, user_id: UUID) -> set[str]:
    """Symbols of the caller's own open positions: net quantity above zero in any of their portfolios, plus the latest synced Dhan holdings
    (holdings that exist only at Dhan used to leave "My holdings" empty)."""
    from app.api.portfolio_transactions import calculate_portfolio_ledger
    from app.models import BrokerMirror
    out: set[str] = {m.symbol.strip().upper().removesuffix("-EQ") for m in db.scalars(select(BrokerMirror).where(
        BrokerMirror.user_id == user_id, BrokerMirror.broker == "dhan", BrokerMirror.kind == "holding")) if m.quantity and m.quantity > 0}
    for pid in db.scalars(select(Portfolio.id).where(Portfolio.user_id == user_id)):
        open_symbols = {sym for sym, pos in calculate_portfolio_ledger(db, user_id, pid).positions.items() if pos.quantity > 0}
        if not open_symbols:
            continue
        ids = {r for r in db.scalars(select(PortfolioTransaction.instrument_id).where(PortfolioTransaction.portfolio_id == pid, PortfolioTransaction.symbol.in_(open_symbols),
                                                                                    PortfolioTransaction.instrument_id.is_not(None)))}
        out |= {s for s in db.scalars(select(Instrument.symbol).where(Instrument.id.in_(ids)))}
    return out


def _session(b: dict[str, Any]):
    from datetime import date
    d = b["state"].get("session_date")
    return date.fromisoformat(d) if d else None


def _card(s: dict[str, Any], direction: str, held: set[str], ctx: dict[str, Any] | None = None, flow: dict[str, int | None] | None = None) -> dict[str, Any]:
    z = s["zones"][direction]
    prof = (s.get("_detail") or {}).get("profile")
    return {"symbol": s["symbol"], "instrument_id": s["instrument_id"], "name": s["name"], "sector": s["sector"], "fno": s["fno"], "held": s["symbol"] in held, "last": s["last"], "change_pct": s["change_pct"],
            "day_change_pct": s.get("day_change_pct"), "prev_close": s.get("prev_close"), "vwap": s["vwap"], "zone": z, "profile": prof, "context": (ctx or {}).get(s["symbol"]),
            "buy_share": s.get("buy_share"), "vwap_gap_pct": s.get("vwap_gap_pct"), "flow_strength": (flow or {}).get(s["symbol"])}


@router.get("")
def board(universe: Universe = Query(default="all"), show_untradeable: bool = Query(default=False),
          bullish_offset: int = Query(default=0, ge=0), bearish_offset: int = Query(default=0, ge=0),
          active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    b = zb.get_board(db)
    held = held_symbols(db, active_session.user_id)
    stocks = b["stocks"]
    counts = {"all": len(stocks), "fno": sum(1 for s in stocks.values() if s["fno"]), "held": sum(1 for s in stocks.values() if s["symbol"] in held)}
    ranked = {d: zb.rank(b, d, universe, held, show_untradeable=show_untradeable) for d in ("bullish", "bearish")}
    untradeable_hidden = {d: zb.untradeable_count(b, d, universe, held) for d in ("bullish", "bearish")}
    offsets = {"bullish": bullish_offset, "bearish": bearish_offset}
    page = {d: ranked[d][offsets[d]:offsets[d] + zb.CFG.top_n] for d in ("bullish", "bearish")}
    reasons: dict[str, int] = {}
    for h in b["hidden"]:
        reasons[h["reason"]] = reasons.get(h["reason"], 0) + 1
    known = sum(1 for s in stocks.values() if s["sector"])
    shown = {s["symbol"] for d in ("bullish", "bearish") for s in page[d]}
    ctx = zc.attach(db, sorted(shown), _session(b), {x["symbol"] for x in stocks.values() if x["fno"]})
    # Flow replay only needs a bounded set of paths, not the whole 300+-stock universe: every stock with a
    # live zone right now, plus the top/bottom 30 movers by change from open (covers the faint "market
    # texture" background lines without sending/rendering paths for stocks nobody is looking at). Sending
    # the full universe here is what made the equity flow animation far slower than crypto's (a ~20-coin
    # universe can afford to send everything; ~300-400 stocks cannot).
    path_candidates = [s for s in stocks.values() if zb._in_universe(s, universe, held) and s.get("change_pct") is not None]
    top_up = sorted((s for s in path_candidates if s["change_pct"] >= 0), key=lambda s: s["change_pct"], reverse=True)[:30]
    top_down = sorted((s for s in path_candidates if s["change_pct"] < 0), key=lambda s: s["change_pct"])[:30]
    path_syms = {s["symbol"] for s in top_up + top_down} | {s["symbol"] for s in path_candidates if s.get("zones")}
    sb = zb.strength_board_cached(db, b, universe, held)
    atr = {r["symbol"]: r["daily_atr_pct"] for r in sb["bullish"] + sb["bearish"]}
    flow = {d: zb.flow_strength(ranked[d], d, atr) for d in ("bullish", "bearish")}
    return {
        "label": zb.DISCLAIMER, "state": b["state"], "built_at": b["built_at"], "params": b["params"],
        "universe": {"selected": universe, "counts": counts, "held_total": len(held), "note": "Tracked NSE equities with stored 1-minute bars; this is not an index constituent list."},
        "pulse": zb.pulse(b, universe, held),
        "strength_board": sb,
        "bullish": [_card(s, "bullish", held, ctx, flow["bullish"]) for s in page["bullish"]], "bullish_total": len(ranked["bullish"]), "bullish_untradeable_hidden": untradeable_hidden["bullish"], "bullish_offset": bullish_offset,
        "bearish": [_card(s, "bearish", held, ctx, flow["bearish"]) for s in page["bearish"]], "bearish_total": len(ranked["bearish"]), "bearish_untradeable_hidden": untradeable_hidden["bearish"], "bearish_offset": bearish_offset,
        "show_untradeable": show_untradeable,
        "grid": GRID,
        "paths": [{"symbol": s["symbol"], "p": s["path"]} for s in stocks.values() if s["symbol"] in path_syms],
        "hidden": {"total": len(b["hidden"]), "by_reason": reasons, "examples": b["hidden"][:HIDDEN_EXAMPLES]},
        "coverage": {"stocks_shown": len(stocks), "stocks_hidden": len(b["hidden"]), "sector_known_share": round(known / len(stocks), 3) if stocks else None,
                     "volume_note": "Volume at price is built from 1-minute bars (an approximation).",
                     "delivery_latest": (lambda r: r.isoformat() if r else None)(db.scalar(select(func.max(zc.DeliveryPercentage.session_date)))), "oi_latest": (lambda r: r.isoformat() if r else None)(zc.newest_oi_day(db)),
                     "depth_latest": (lambda r: r.isoformat() if r else None)(db.scalar(select(func.max(zc.QuoteDepth.captured_at)))),
                     "live_latest": (lambda r: r.isoformat() if r else None)(db.scalar(select(func.max(zc.LiveQuote.received_at))))},
    }


@router.get("/stocks/{symbol}")
def stock(symbol: str, active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    b = zb.get_board(db)
    sym = symbol.upper()
    s = b["stocks"].get(sym)
    if s is None:
        why = next((h for h in b["hidden"] if h["symbol"].upper() == sym), None)
        raise HTTPException(status_code=404, detail=f"{sym} is hidden by data checks: {why['detail']}" if why else f"{sym} is not on the zone board.")
    held = held_symbols(db, active_session.user_id)
    d = s["_detail"]
    return {"label": zb.DISCLAIMER, "state": b["state"], "params": b["params"], "symbol": s["symbol"], "instrument_id": s["instrument_id"], "name": s["name"], "sector": s["sector"], "fno": s["fno"], "held": sym in held,
            "last": s["last"], "day_open": s["day_open"], "change_pct": s["change_pct"], "day_change_pct": s.get("day_change_pct"), "prev_close": s.get("prev_close"),
            "vwap_last": s["vwap"], "live_zones": s["zones"], "context": zc.attach(db, [s["symbol"]], _session(b), {s["symbol"]} if s["fno"] else set())[s["symbol"]], **d}


def _stock_or_404(b: dict[str, Any], sym: str) -> dict[str, Any]:
    s = b["stocks"].get(sym)
    if s is None:
        why = next((h for h in b["hidden"] if h["symbol"].upper() == sym), None)
        raise HTTPException(status_code=404, detail=f"{sym} is hidden by data checks: {why['detail']}" if why else f"{sym} is not on the zone board.")
    return s


@router.get("/stocks/{symbol}/chart")
def stock_chart(symbol: str, tf: Literal["5m", "15m", "1h", "1d"] = Query(default="5m"), direction: Literal["bullish", "bearish"] = Query(default="bullish"),
                active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Candles of one size (5m, 15m, 1h, 1 day) with session VWAP, anchored VWAP and futures build-up per candle, for the movable zone chart."""
    b = zb.get_board(db)
    sym = symbol.upper()
    s = _stock_or_404(b, sym)
    z = s["zones"].get(direction)
    return {"label": zb.DISCLAIMER, **zch.chart(db, sym, tf, direction, z["zone_time"] if z else None)}


@router.get("/stocks/{symbol}/book")
def stock_book(symbol: str, active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The newest bid/ask (five levels when the live feed is up) and last price for one stock, for the stock panel's once-a-second refresh. Two primary-key reads;
    no provider call. Absent fields mean nothing was received (never zero)."""
    sym = symbol.upper()
    return {"label": zb.DISCLAIMER, "symbol": sym, "depth": zc.depth(db, [sym]).get(sym), "live": zc.live(db, [sym]).get(sym)}


@router.get("/stocks/{symbol}/signals")
def stock_signals(symbol: str, active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Option walls (nearest expiry), the eight-signal radar, the six-signal score, conviction and the expected range for one stock."""
    b = zb.get_board(db)
    sym = symbol.upper()
    s = _stock_or_404(b, sym)
    chain = zch.option_walls(db, sym, float(s["last"]), bool(b["state"].get("market_open"))) if s["fno"] else {"available": False, "note": "Not an F&O stock, so it has no options."}
    ctx = zc.attach(db, [sym], _session(b), {sym} if s["fno"] else set())[sym]
    return {"label": zb.DISCLAIMER, "symbol": sym, "options": chain, **zch.signals(db, s, ctx, chain, _session(b))}


@router.get("/patterns")
def patterns(active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Pattern monitor results (delivery %, futures OI change, volatility, latest result kind versus the price afterwards, swing and positional). Hypothetical research on stored data, shared market data,
    never part of a portfolio figure. Read-only. Decision support, not investment advice."""
    from app.services import pattern_monitor as pm
    s = pm.summary(db)
    reads = pm.todays_reads(db)
    live = {(x["horizon"], tuple((p["factor"], p["level"]) for p in x["pattern"])) for x in s["patterns"] if x["status"] == "validated"}
    matches = []
    for r in reads["stocks"]:
        for h, key in live:
            if all(r.get(f) == lv for f, lv in key):
                matches.append({"symbol": r["symbol"], "horizon": h, "pattern": [f"{f}={lv}" for f, lv in key]})
    return {"disclaimer": zb.DISCLAIMER, **s, "as_of": reads["as_of"], "matches": matches[:50]}
