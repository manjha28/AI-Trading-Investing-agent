"""Live-order orchestration: guard-rail context, audit, place / block, kill switch, reconcile. Every decision is written to the audit trail."""
from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto_delta.candles import RESOLUTION_SECONDS, Candle
from app.crypto_delta.forward import Spec
from app.delta_execution import policy
from app.delta_execution.client import BrokerReply, DeltaOrderClient, ExecutionBlocked, round_tick
from app.delta_execution.guardrails import Decision, LiveContext, OpenPosition, evaluate
from app.delta_execution.intent import DeltaOrderIntent, client_order_id
from app.models.crypto_delta import CryptoForwardTest, DeltaLiveOrder, DeltaLiveState
from app.models.delta_scanner import DeltaScanner
from app.models.execution import ExecutionAuditEvent
from app.services import live_gate, telegram

logger = logging.getLogger("delta_execution")
ClientFactory = Callable[[], DeltaOrderClient]
Source = CryptoForwardTest | DeltaScanner          # what produced the signal: the live forward test, or a scanner with its own Live switch
OPEN = ("placed", "filled")
VENUE = "delta_exchange_india"
_ORDER_LOCK = threading.Lock()          # the fast live loop and a manual "run now" must never send the same signal twice
PROTECT_TRIES = 6                       # reads, one second apart, right after sending
PROTECT_MISSING_BEFORE_CLOSE = 3        # consecutive reads of a filled position without both stop and target before it is closed
STOP_ENTRY_MISSING_BEFORE_CLOSE = 5     # a stop entry gets its stop and target AFTER the fill: about five seconds to read them back
BRACKET_ATTEMPTS = 3                    # Delta may not show the new position for a moment
ACTIVE_ORDERS = "?states=open,pending&page_size=50"     # untriggered stops (a waiting entry, a position's stop and target) are "pending", not "open"
_sleep = time.sleep
STRATEGY_KEY = "five_ema_alert"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def audit(db: Session, user_id: UUID, kind: str, correlation: UUID, client_id: str, symbol: str, payload: dict[str, Any], now: datetime) -> None:
    db.add(ExecutionAuditEvent(user_id=user_id, created_at=now, event_type=kind, mode="live", correlation_id=correlation, client_order_id=client_id,
                               venue=VENUE, symbol=symbol, hypothetical=False, payload=payload))


def get_state(db: Session, user_id: UUID) -> DeltaLiveState:
    row = db.get(DeltaLiveState, user_id)
    if row is None:
        row = DeltaLiveState(user_id=user_id, armed=False, max_daily_loss_usd=Decimal("25"), max_trades_per_day=6, max_open_positions=2,
                             max_notional_usd=Decimal("2000"), updated_at=_now())
        db.add(row)
        db.flush()
    return row


def day_start_utc(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def build_context(db: Session, user_id: UUID, ft: Source, spec: Spec, cid: str, *, now: datetime, last_close: datetime | None, last_price: Decimal | None) -> LiveContext:
    state = get_state(db, user_id)
    rows = list(db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.user_id == user_id, DeltaLiveOrder.created_at >= day_start_utc(now),
                                                         DeltaLiveOrder.status.in_(("placed", "filled", "closed")))))
    maximum = int(Decimal(100) / spec.initial_margin_pct) if spec.initial_margin_pct and spec.initial_margin_pct > 0 else None
    return LiveContext(
        now=now, deployment_enabled=policy.deployment_enabled(), credentials_present=policy.credentials_present(), environment_block=policy.environment_block(),
        armed=state.armed, test_executes_live=ft.execute_live, max_daily_loss_usd=state.max_daily_loss_usd, max_trades_per_day=state.max_trades_per_day,
        max_open_positions=state.max_open_positions, max_notional_usd=state.max_notional_usd, contract_value=spec.contract_value, exchange_max_leverage=maximum, maintenance_margin_pct=spec.maintenance_margin_pct,
        last_candle_close=last_close, last_price=last_price, orders_today=len(rows), open_positions=sum(1 for r in rows if r.status in OPEN),
        realized_pnl_today=Decimal(0),     # realised P&L is not derivable from the order reply alone; the daily loss cap is enforced through the risk-per-trade and trade-count caps
        contract_has_open_order=any(r.symbol == spec.symbol and r.status in OPEN for r in rows),
        duplicate_signal=db.scalar(select(func.count()).select_from(DeltaLiveOrder).where(DeltaLiveOrder.client_order_id == cid)) > 0,
        signal_max_age_seconds=RESOLUTION_SECONDS.get(ft.resolution),
    )


def attempt_order(db: Session, ft: Source, spec: Spec, intent: DeltaOrderIntent, *, now: datetime, last_close: datetime | None, last_price: Decimal | None,
                  client_factory: ClientFactory = DeltaOrderClient) -> DeltaLiveOrder | None:
    with _ORDER_LOCK:
        row = _attempt_order(db, ft, spec, intent, now=now, last_close=last_close, last_price=last_price, client_factory=client_factory)
    if row is not None and (row.response or {}).get("protection") == "pending":
        confirm_protection(db, row, client_factory)
    return row


def _attempt_order(db: Session, ft: Source, spec: Spec, intent: DeltaOrderIntent, *, now: datetime, last_close: datetime | None, last_price: Decimal | None,
                   client_factory: ClientFactory) -> DeltaLiveOrder | None:
    """Run the guard-rails on one intent and, only if EVERY check passes, set the leverage and place it. Idempotent per signal."""
    db.refresh(ft)                                  # the Live switch is read from the database at the moment of sending, never from a copy loaded earlier in the pass
    now = max(now, _now())                          # the gate judges freshness at the moment of sending: a pass that started minutes ago must not make a stale signal look fresh
    user_id = ft.user_id
    cid = client_order_id(intent, user_id)
    existing = db.scalar(select(DeltaLiveOrder).where(DeltaLiveOrder.client_order_id == cid))
    if existing is not None:
        return existing
    correlation = uuid4()
    ctx = build_context(db, user_id, ft, spec, cid, now=now, last_close=last_close, last_price=last_price)
    with ThreadPoolExecutor(max_workers=3) as pool:                      # three independent Delta reads at once: every second here moves the price
        balances = pool.submit(read_balances, client_factory)            # used for leverage and liquidation sizing, not as a gate
        realized_f = pool.submit(read_realized_today, client_factory, now)
        state_f = pool.submit(read_open_state, client_factory, intent.product_id)
        (_available, wallet), realized, (open_positions, product_busy) = balances.result(), realized_f.result(), state_f.result()
    if open_positions is not None:                                       # Delta's own state wins over our ledger, whose rows can lag behind (a closed order still marked placed)
        ctx = replace(ctx, open_positions=open_positions, contract_has_open_order=bool(product_busy))
    if ctx.open_positions > 0:                                           # several positions at once: the portfolio checks need each open position's size and our stop
        ctx = replace(ctx, other_positions=read_other_positions(db, user_id, client_factory, intent.product_id))
    if isinstance(ft, DeltaScanner):
        ctx = replace(ctx, total_risk_cap_pct=Decimal(ft.total_risk_cap_pct))
    ctx = replace(ctx, wallet_balance_usd=wallet, realized_pnl_today=realized or Decimal(0), realized_pnl_known=realized is not None)
    decision: Decision = evaluate(intent, ctx)
    audit(db, user_id, "intent", correlation, cid, intent.symbol, intent.canonical(), now)
    audit(db, user_id, "decision", correlation, cid, intent.symbol, decision.as_dict(), now)
    row = DeltaLiveOrder(user_id=user_id, forward_test_id=ft.id if isinstance(ft, CryptoForwardTest) else None, scanner_id=ft.id if isinstance(ft, DeltaScanner) else None, strategy_key=intent.strategy_key, symbol=intent.symbol, product_id=intent.product_id, side=intent.side,
                         contracts=intent.contracts, leverage=intent.leverage, signal_time=intent.signal_time, reference_price=intent.reference_price,
                         stop_price=intent.stop_price, target_price=intent.target_price, client_order_id=cid, status="blocked",
                         block_reason=(decision.reason or "")[:300] or None, created_at=now, updated_at=now)
    db.add(row)
    if decision.allowed:
        try:
            client = client_factory()
            lev = client.set_leverage(intent.product_id, intent.leverage)
            if not lev.ok:
                row.status, row.block_reason = "rejected", rejection_reason(lev, f"leverage change to {intent.leverage}x")[:300]
                row.response = {"leverage": {"http_status": lev.status_code, "body": lev.body, "error": lev.error}}
            elif (moved := price_moved(client, intent)) is not None:
                row.status, row.block_reason = "blocked", moved[:300]
            else:
                reply = client.place_bracket(intent, cid, spec.tick_size)
                row.request = {"client_order_id": cid, "side": intent.side, "contracts": intent.contracts, "leverage": intent.leverage, "reference_price": str(intent.reference_price),
                               "stop": str(intent.stop_price), "target": str(intent.target_price), "product_id": intent.product_id}
                row.response = {"http_status": reply.status_code, "body": reply.body, "error": reply.error}
                row.delta_order_id = reply.order_id
                row.status = "placed" if reply.ok and reply.order_id else "rejected"
                row.block_reason = None if row.status == "placed" else rejection_reason(reply)[:300]
                if row.status == "placed":
                    row.response = {**row.response, "protection": "pending"}      # until Delta is seen holding BOTH the stop and the target
        except ExecutionBlocked as error:
            row.status, row.block_reason = "blocked", str(error)[:300]
        except Exception as error:  # noqa: BLE001 - recorded, never raised into the scheduler
            row.status, row.block_reason = "error", f"{type(error).__name__}"[:300]
        audit(db, user_id, "broker_reply", correlation, cid, intent.symbol, {"status": row.status, "order_id": row.delta_order_id, "response": row.response, "reason": row.block_reason}, now)
    row.updated_at = now
    db.commit()
    return row


def price_moved(client: DeltaOrderClient, intent: DeltaOrderIntent) -> str | None:
    """The last traded price at the moment of sending must still sit between the stop and the target. Delta drops a bracket whose stop is already passed
    and still fills the entry (30 Nov 2026), leaving the position unprotected. An unreadable price refuses the order."""
    reply = client.ticker(intent.symbol)
    try:
        price = Decimal(str(reply.body["result"]["close"])) if reply.ok else None
    except (KeyError, TypeError, ArithmeticError):
        price = None
    if price is None or not price > 0:
        return "live_price: the current price could not be read from Delta just before sending"
    low, high = sorted((intent.stop_price, intent.target_price))
    if not low < price < high:
        return f"live_price: price is {price} at the moment of sending, already past the stop {intent.stop_price} or the target {intent.target_price}"
    return None


def protection_state(client: DeltaOrderClient, row: DeltaLiveOrder) -> tuple[str, int]:
    """What Delta holds for this order's position now: ('protected'|'unprotected'|'unfilled'|'gone'|'unknown', signed position size)."""
    positions = client._request("GET", "/v2/positions/margined")
    orders = client._request("GET", "/v2/orders", query=ACTIVE_ORDERS)
    entry = client.get_order(row.delta_order_id or "0")
    pos, opn, ent = positions.body.get("result"), orders.body.get("result"), entry.body.get("result")
    if not (positions.ok and orders.ok and entry.ok and isinstance(pos, list) and isinstance(opn, list) and isinstance(ent, dict)):
        return "unknown", 0
    size = int(sum((Decimal(str(p.get("size") or 0)) for p in pos if str(p.get("product_id")) == str(row.product_id)), Decimal(0)))
    if str(ent.get("unfilled_size")) == str(ent.get("size")):                # nothing filled yet (or cancelled unfilled)
        return ("gone" if str(ent.get("state")).lower() in ("cancelled", "closed") else "unfilled"), 0
    if size == 0 or (size > 0) != (row.side == "buy"):
        return "gone", 0
    legs = {o.get("stop_order_type") for o in opn if str(o.get("product_id")) == str(row.product_id) and o.get("reduce_only")}
    return ("protected" if {"stop_loss_order", "take_profit_order"} <= legs else "unprotected"), size


def confirm_protection(db: Session, row: DeltaLiveOrder, client_factory: ClientFactory = DeltaOrderClient, *, tries: int | None = None,
                       limit: int = PROTECT_MISSING_BEFORE_CLOSE, why: str = "Filled without a stop and target on Delta") -> str:
    """Owner approval 30 Nov 2026: if a filled position of this app has no stop or no target on Delta, close it at once (reduce-only market).
    Acts only until the position has once been seen protected; an unreadable Delta never triggers a close."""
    missing, state, size = 0, "unknown", 0
    try:
        client = client_factory()
        for attempt in range(tries or PROTECT_TRIES):
            if attempt:
                _sleep(1)
            state, size = protection_state(client, row)
            missing = missing + 1 if state == "unprotected" else 0
            if state in ("protected", "gone") or missing >= limit:
                break
        if missing >= limit:
            reply = client.close_position(int(row.product_id), size)
            state = "closed_unprotected" if reply.ok else "close_failed"
            row.block_reason = (f"{why}: the app closed the position" if reply.ok else
                                "UNPROTECTED POSITION and closing it failed, close it on Delta now. " + rejection_reason(reply, "close"))[:300]
            audit(db, row.user_id, "broker_reply", uuid4(), row.client_order_id, row.symbol,
                  {"event": "close unprotected position (reduce-only market)", "ok": reply.ok, "http_status": reply.status_code, "response": reply.body}, _now())
            logger.warning("delta_unprotected_position symbol=%s closed=%s", row.symbol, reply.ok)
            telegram.send(f"Nexus ALERT: {row.side} {row.symbol} filled WITHOUT stop/target on Delta (wanted stop {row.stop_price.normalize():f}, target {row.target_price.normalize():f}). "
                          + ("The app closed the position." if reply.ok else "CLOSING FAILED: the position is open and unprotected. Close it on Delta now."))
    except Exception as error:  # noqa: BLE001 - left pending, so the protection pass tries again
        logger.warning("delta_protection_check_failed error_class=%s", type(error).__name__)
        return "pending"
    final = state in ("protected", "gone", "closed_unprotected")
    row.response = {**(row.response or {}), "protection": state if final else "pending"}
    row.updated_at = _now()
    db.commit()
    return state


def protect_filled(db: Session, row: DeltaLiveOrder, client_factory: ClientFactory = DeltaOrderClient) -> str:
    """A filled order's protection. A stop entry carries no bracket, so first add the stop and target to the position (once), then read them back from Delta;
    if they are not there in about five seconds the position is closed and the trade record says why. Other orders are only read back."""
    if not (row.request or {}).get("stop_order_type"):
        return confirm_protection(db, row, client_factory)
    with _ORDER_LOCK:
        db.refresh(row)
        bracket = (row.response or {}).get("bracket")
        if bracket is None:
            bracket = _add_bracket(db, row, client_factory)
            if bracket is None:
                return "pending"                                # nothing was sent: the protection pass tries again
            row.response = {**(row.response or {}), "bracket": bracket}
            db.commit()
    limit = STOP_ENTRY_MISSING_BEFORE_CLOSE if bracket["ok"] else 2
    why = "Filled, but the stop and target did not appear on Delta" if bracket["ok"] else f"Filled, but Delta refused the stop and target ({bracket['error']})"
    return confirm_protection(db, row, client_factory, tries=limit + 2, limit=limit, why=why[:200])


def _add_bracket(db: Session, row: DeltaLiveOrder, client_factory: ClientFactory) -> dict[str, Any] | None:
    try:
        client = client_factory()
        state, _size = protection_state(client, row)
        if state in ("unknown", "unfilled"):
            return None
        if state in ("gone", "protected"):
            return {"ok": True, "error": None, "note": f"nothing sent: position {state}"}
        tick = Decimal(str((row.request or {}).get("tick") or 0)) or None
        for attempt in range(BRACKET_ATTEMPTS):
            if attempt:
                _sleep(1)
            reply = client.add_position_bracket(int(row.product_id), Decimal(row.stop_price), Decimal(row.target_price), tick)
            if reply.ok:
                break
        audit(db, row.user_id, "broker_reply", uuid4(), row.client_order_id, row.symbol,
              {"event": "add stop and target to the position", "ok": reply.ok, "http_status": reply.status_code, "response": reply.body}, _now())
        return {"ok": reply.ok, "error": None if reply.ok else (reply.error or "refused"), "http_status": reply.status_code}
    except ExecutionBlocked as error:
        return {"ok": False, "error": str(error)[:150]}
    except Exception as error:  # noqa: BLE001 - tried again by the protection pass
        logger.warning("delta_add_bracket_failed error_class=%s", type(error).__name__)
        return None


# ── resting stop entry (owner approval 30 Nov 2026) ──
def settle_resting(db: Session, row: DeltaLiveOrder, client: DeltaOrderClient) -> str:
    """What Delta says about a waiting entry: 'resting' | 'filled' (now a placed order whose protection must be confirmed) | 'gone' | 'unknown'."""
    reply = client.get_order(row.delta_order_id or "0")
    got = reply.body.get("result") if reply.ok else None
    if not isinstance(got, dict):
        return "unknown"
    if str(got.get("unfilled_size")) != str(got.get("size")):
        row.status, row.updated_at = "placed", _now()
        db.commit()
        return "filled"
    if str(got.get("state")).lower() in ("cancelled", "closed"):
        row.status, row.updated_at = "withdrawn", _now()
        db.commit()
        return "gone"
    return "resting"


def withdraw(db: Session, row: DeltaLiveOrder, client: DeltaOrderClient, why: str) -> bool:
    """Cancel a waiting entry. False (and the row stays 'resting') if Delta did not confirm, so nothing new is placed on top of it."""
    reply = client.cancel_order(row.delta_order_id or "0", row.product_id)
    audit(db, row.user_id, "broker_reply", uuid4(), row.client_order_id, row.symbol, {"event": "cancel waiting entry", "why": why, "ok": reply.ok, "response": reply.body}, _now())
    if reply.ok:
        row.status, row.updated_at = "withdrawn", _now()
    db.commit()
    return reply.ok


def resting_intent(ft: Source, spec: Spec, alerts: dict[str, Any], price: Decimal) -> DeltaOrderIntent | None:
    """The entry that should be waiting now: the newest alert candle whose level the price has not crossed yet. Same levels as the paper test."""
    params = ft.params or {}
    rr, buf, direction = Decimal(str(params.get("rr", 3))), Decimal(str(params.get("stop_buffer_pct", 0))) / 100, int(params.get("direction", -1))
    found = []
    for side, alert in alerts.items():
        if alert is None or (side == "sell" and direction > 0) or (side == "buy" and direction < 0):
            continue
        level, extreme, alert_time = alert
        stop = extreme * (1 + buf) if side == "sell" else extreme * (1 - buf)
        waiting = level < price < stop if side == "sell" else stop < price < level
        if waiting:
            found.append((alert_time, side, level, stop, level - rr * (stop - level) if side == "sell" else level + rr * (level - stop)))
    if not found or spec.product_id is None:
        return None
    alert_time, side, level, stop, target = max(found, key=lambda x: x[0])
    try:
        return DeltaOrderIntent(symbol=ft.symbol, product_id=spec.product_id, side=side, contracts=1, leverage=policy.effective_leverage(spec.initial_margin_pct) or 1,
                                strategy_key=STRATEGY_KEY, signal_id=f"{ft.id}:{alert_time.isoformat()}:{side}:stop", signal_time=alert_time,
                                reference_price=level, stop_price=stop, target_price=target)
    except ValidationError:
        return None


def sync_resting(db: Session, ft: CryptoForwardTest, spec: Spec, alerts: dict[str, Any], candles: list[Candle], now: datetime,
                 client_factory: ClientFactory = DeltaOrderClient) -> DeltaLiveOrder | None:
    """After a candle close: make the ONE waiting entry on Delta match the strategy's current alert (keep, replace or withdraw it)."""
    db.refresh(ft)
    waiting = list(db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.forward_test_id == ft.id, DeltaLiveOrder.status == "resting")))
    if not waiting and (not ft.execute_live or not candles):
        return None                                     # a paper test never builds the order client
    filled: DeltaLiveOrder | None = None
    with _ORDER_LOCK:
        client = client_factory()
        still = []
        for row in waiting:
            state = settle_resting(db, row, client)
            if state == "unknown":
                return None
            if state == "filled":
                filled = row
            elif state == "resting":
                still.append(row)
        if filled is None:
            filled_or_new = _replace_resting(db, ft, spec, alerts, candles, now, client_factory, client, still)
    if filled is not None:
        protect_filled(db, filled, client_factory)
        return filled
    return filled_or_new


def _replace_resting(db: Session, ft: CryptoForwardTest, spec: Spec, alerts: dict[str, Any], candles: list[Candle], now: datetime,
                     client_factory: ClientFactory, client: DeltaOrderClient, still: list[DeltaLiveOrder]) -> DeltaLiveOrder | None:
    def drop(why: str) -> bool:
        return all([withdraw(db, row, client, why) for row in still])

    if not ft.execute_live or ft.status != "active" or not candles:
        drop("the test is no longer live")
        return None
    reply = client.ticker(ft.symbol)
    positions = client._request("GET", "/v2/positions/margined")
    try:
        price = Decimal(str(reply.body["result"]["close"]))
        held = any(str(p.get("product_id")) == str(spec.product_id) and Decimal(str(p.get("size") or 0)) != 0 for p in positions.body["result"])
    except (KeyError, TypeError, ArithmeticError):
        return None                                     # Delta unreadable: change nothing
    intent = None if held else resting_intent(ft, spec, alerts, price)
    if intent is None:
        drop("a position is already open" if held else "no alert level is waiting to be crossed")
        return None
    now = max(now, _now())
    user_id, cid = ft.user_id, client_order_id(intent, ft.user_id)
    state = get_state(db, user_id)
    if any(row.client_order_id == cid for row in still):
        realized = read_realized_today(client_factory, now)
        today = db.scalar(select(func.count()).select_from(DeltaLiveOrder).where(DeltaLiveOrder.user_id == user_id, DeltaLiveOrder.created_at >= day_start_utc(now),
                                                                                  DeltaLiveOrder.status.in_(("placed", "filled", "closed"))))
        if not state.armed or not policy.deployment_enabled() or realized is None or realized <= -state.max_daily_loss_usd or today >= state.max_trades_per_day:
            drop("not armed, or a daily cap is reached")
        return None
    if not drop("the alert level changed"):
        return None
    if db.scalar(select(DeltaLiveOrder).where(DeltaLiveOrder.client_order_id == cid)) is not None:
        return None                                     # this alert was already sent once
    close_time = candles[-1].open_time + timedelta(seconds=RESOLUTION_SECONDS[ft.resolution])
    ctx = build_context(db, user_id, ft, spec, cid, now=now, last_close=close_time, last_price=price)
    _available, wallet = read_balances(client_factory)
    realized = read_realized_today(client_factory, now)
    open_positions, product_busy = read_open_state(client_factory, intent.product_id)
    if open_positions is not None:
        ctx = replace(ctx, open_positions=open_positions, contract_has_open_order=bool(product_busy))
    if ctx.open_positions > 0:
        ctx = replace(ctx, other_positions=read_other_positions(db, user_id, client_factory, intent.product_id))
    ctx = replace(ctx, wallet_balance_usd=wallet, realized_pnl_today=realized or Decimal(0), realized_pnl_known=realized is not None)
    decision = evaluate(intent, ctx)
    correlation = uuid4()
    audit(db, user_id, "intent", correlation, cid, intent.symbol, intent.canonical(), now)
    audit(db, user_id, "decision", correlation, cid, intent.symbol, decision.as_dict(), now)
    if not decision.allowed:
        db.commit()                                     # no ledger row: the same alert is judged again at the next close
        return None
    row = DeltaLiveOrder(user_id=user_id, forward_test_id=ft.id, strategy_key=intent.strategy_key, symbol=intent.symbol, product_id=intent.product_id, side=intent.side,
                         contracts=intent.contracts, leverage=intent.leverage, signal_time=intent.signal_time, reference_price=intent.reference_price,
                         stop_price=intent.stop_price, target_price=intent.target_price, client_order_id=cid, status="rejected", created_at=now, updated_at=now)
    db.add(row)
    try:
        lev = client.set_leverage(intent.product_id, intent.leverage)
        if not lev.ok:
            row.block_reason = rejection_reason(lev, f"leverage change to {intent.leverage}x")[:300]
        else:
            if (passed := trigger_passed(client, intent, spec.tick_size)) is not None:
                row.status, row.block_reason = "blocked", passed[:300]              # skipped: never chased with a market order
                logger.info("delta_stop_entry_skipped symbol=%s reason=%s", intent.symbol, passed)
            else:
                sent = client.place_stop_entry(intent, cid, spec.tick_size)
                row.request = client.build_stop_entry(intent, cid, spec.tick_size)
                row.response = {"http_status": sent.status_code, "body": sent.body, "error": sent.error}
                row.delta_order_id = sent.order_id
                if sent.ok and sent.order_id:
                    row.status, row.response = "resting", {**row.response, "protection": "pending"}
                    row.request = {**row.request, "tick": str(spec.tick_size)} if spec.tick_size else row.request
                elif sent.error == "immediate_execution_stop_order":
                    row.status, row.block_reason = "blocked", f"trigger already passed: Delta refused the stop entry at {intent.reference_price} as immediately executable"
                else:
                    row.block_reason = rejection_reason(sent)[:300]
    except ExecutionBlocked as error:
        row.status, row.block_reason = "blocked", str(error)[:300]
    except Exception as error:  # noqa: BLE001 - recorded, never raised into the scheduler
        row.status, row.block_reason = "error", f"{type(error).__name__}"[:300]
    audit(db, user_id, "broker_reply", correlation, cid, intent.symbol, {"status": row.status, "order_id": row.delta_order_id, "response": row.response, "reason": row.block_reason}, now)
    db.commit()
    return row


def trigger_passed(client: DeltaOrderClient, intent: DeltaOrderIntent, tick: Decimal | None) -> str | None:
    """Read the last traded price (the price Delta triggers on) immediately before sending. A buy trigger must still be above it, a sell trigger below."""
    reply = client.ticker(intent.symbol)
    try:
        price = Decimal(str(reply.body["result"]["close"])) if reply.ok else None
    except (KeyError, TypeError, ArithmeticError):
        price = None
    if price is None or not price > 0:
        return "live_price: the current price could not be read from Delta just before sending"
    level = round_tick(intent.reference_price, tick)
    if (price >= level) if intent.side == "buy" else (price <= level):
        return f"trigger already passed: price is {price} at the moment of sending, the {intent.side} trigger is {level}"
    return None


def watch_resting(db: Session, client_factory: ClientFactory = DeltaOrderClient) -> None:
    """Every second: a waiting entry that filled gets its stop and target added at once; one that must no longer wait (disarmed, switched off) is cancelled."""
    for row in list(db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.status == "resting"))):
        try:
            filled = False
            with _ORDER_LOCK:
                db.refresh(row)
                if row.status != "resting":
                    continue
                client = client_factory()
                state_now = settle_resting(db, row, client)
                filled = state_now == "filled"
                if state_now == "resting":
                    ft = db.get(CryptoForwardTest, row.forward_test_id) if row.forward_test_id else None
                    if ft is not None:
                        db.refresh(ft)
                    state = get_state(db, row.user_id)
                    db.refresh(state)
                    if ft is None or not ft.execute_live or ft.status != "active" or not state.armed or not policy.deployment_enabled():
                        withdraw(db, row, client, "disarmed, switched off or the test is gone")
            if filled:
                protect_filled(db, row, client_factory)         # outside the lock: it takes it again
        except Exception as error:  # noqa: BLE001 - tried again on the next pass
            db.rollback()
            logger.warning("delta_resting_watch_failed error_class=%s", type(error).__name__)


def protection_pass(db: Session, client_factory: ClientFactory = DeltaOrderClient) -> int:
    """Keep checking orders not yet seen protected (an entry that had not filled, a failed close, an unreadable Delta)."""
    watch_resting(db, client_factory)
    rows = [r for r in db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.status == "placed", DeltaLiveOrder.updated_at >= _now() - timedelta(days=1)))   # updated: an entry may have waited long before filling
            if (r.response or {}).get("protection") == "pending"]
    for row in rows:
        protect_filled(db, row, client_factory)
    return len(rows)


def read_balances(client_factory: ClientFactory = DeltaOrderClient) -> tuple[Decimal | None, Decimal | None]:
    """(available, total wallet) in USD from Delta's wallet endpoint, or (None, None) when it cannot be read (the order is then refused)."""
    try:
        reply = client_factory().balances()
    except (ExecutionBlocked, ValueError):
        return None, None
    rows = reply.body.get("result") if reply.ok else None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and str(row.get("asset_symbol", "")).upper() in ("USD", "USDT"):
            try:
                return Decimal(str(row["available_balance"])), Decimal(str(row["balance"]))
            except (KeyError, ArithmeticError):
                return None, None
    return None, None


def read_open_state(client_factory: ClientFactory, product_id: int) -> tuple[int | None, bool | None]:
    """(open positions in total, whether THIS contract has an open position or a live entry order) read from Delta right now; (None, None) if unreadable, when the ledger is used instead."""
    try:
        client = client_factory()
        positions = client._request("GET", "/v2/positions/margined")
        orders = client._request("GET", "/v2/orders", query=ACTIVE_ORDERS)
    except (ExecutionBlocked, ValueError):
        return None, None
    pos, opn = positions.body.get("result") if positions.ok else None, orders.body.get("result") if orders.ok else None
    if not isinstance(pos, list) or not isinstance(opn, list):
        return None, None
    held = [p for p in pos if Decimal(str(p.get("size") or 0)) != 0]
    busy = any(p.get("product_id") == product_id for p in held) or any(o.get("product_id") == product_id and not o.get("reduce_only") for o in opn)
    return len(held), busy


def read_other_positions(db: Session, user_id: UUID, client_factory: ClientFactory, exclude_product: int,
                         spec_lookup: Callable[[str], Spec] | None = None) -> tuple[OpenPosition, ...] | None:
    """Every position open on Delta (other than this contract) with the stop this app attached to it. None if Delta cannot be read, or if any open position
    was not opened by this app or has no known stop: its risk is then unknown and the portfolio checks fail closed."""
    if spec_lookup is None:
        from app.crypto_delta.forward import fetch_spec as spec_lookup  # noqa: N813
    try:
        reply = client_factory()._request("GET", "/v2/positions/margined")
    except (ExecutionBlocked, ValueError):
        return None
    rows = reply.body.get("result") if reply.ok else None
    if not isinstance(rows, list):
        return None
    out = []
    for p in rows:
        try:
            size = Decimal(str(p.get("size") or 0))
        except ArithmeticError:
            return None
        if size == 0 or p.get("product_id") == exclude_product:
            continue
        mine = db.scalar(select(DeltaLiveOrder).where(DeltaLiveOrder.user_id == user_id, DeltaLiveOrder.product_id == p.get("product_id"), DeltaLiveOrder.status.in_(("placed", "filled", "closed")),
                                                      DeltaLiveOrder.stop_price.is_not(None)).order_by(DeltaLiveOrder.created_at.desc()))
        if mine is None:
            return None
        try:
            spec = spec_lookup(mine.symbol)
            entry = Decimal(str(p.get("entry_price") or mine.entry_price or mine.reference_price))
        except Exception:  # noqa: BLE001 - unknown contract data: fail closed
            return None
        if spec.maintenance_margin_pct is None:
            return None
        out.append(OpenPosition(mine.symbol, abs(size) * spec.contract_value, entry, Decimal(mine.stop_price), spec.maintenance_margin_pct))
    return tuple(out)


REALIZED_TYPES = ("cashflow", "commission", "funding", "liquidation_fee")


def read_realized_today(client_factory: ClientFactory, now: datetime) -> Decimal | None:
    """Today's (UTC) realised P&L in USD from Delta's own wallet transactions: closed-trade cashflow, commissions (incl. GST), funding and liquidation fees. None if unreadable."""
    try:
        reply = client_factory()._request("GET", "/v2/wallet/transactions", query="?page_size=200")
    except (ExecutionBlocked, ValueError):
        return None
    rows = reply.body.get("result") if reply.ok else None
    if not isinstance(rows, list):
        return None
    start, total = day_start_utc(now), Decimal(0)
    for row in rows:
        try:
            when = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
            if when >= start and row.get("transaction_type") in REALIZED_TYPES and str(row.get("asset_symbol", "USD")).upper() == "USD":
                total += Decimal(str(row["amount"]))
        except (KeyError, ValueError, ArithmeticError):
            return None
    return total


def rejection_reason(reply: BrokerReply, what: str = "order") -> str:
    """Delta's own reason for refusing a request, as it answered (code, message and context), so the ledger shows exactly why."""
    err = reply.body.get("error") if isinstance(reply.body.get("error"), dict) else {}
    parts = [str(err.get("code") or reply.error or "refused")]
    if err.get("message"):
        parts.append(str(err["message"]))
    if err.get("context"):
        parts.append(json.dumps(err["context"], separators=(",", ":"), default=str))
    return f"Delta rejected the {what} (HTTP {reply.status_code}): " + " · ".join(parts)


def maybe_place(db: Session, ft: CryptoForwardTest, spec: Spec, entries: list[dict[str, Any]], candles: list[Candle], now: datetime,
                client_factory: ClientFactory = DeltaOrderClient) -> DeltaLiveOrder | None:
    """Turn a paper entry that formed on the newest completed candle into a live intent. Older entries are never replayed into live orders."""
    db.refresh(ft)                                  # a test switched to Live: off after this pass began must not send
    if not ft.execute_live or not candles:
        return None
    last = candles[-1]
    entry = next((e for e in reversed(entries) if e["entry_time"] == last.open_time and not e["closed_same_bar"]), None)
    if entry is None:
        return None
    params = ft.params or {}
    rr = Decimal(str(params.get("rr", 3)))
    ref, stop, side = last.close, entry["stop"], entry["side"]
    close_time = last.open_time + timedelta(seconds=RESOLUTION_SECONDS[ft.resolution])
    correlation = uuid4()
    try:
        if spec.product_id is None:
            raise ValueError("the contract's product id is unknown")
        target = ref - rr * (stop - ref) if side == "sell" else ref + rr * (ref - stop)
        lev = policy.effective_leverage(spec.initial_margin_pct) or 1
        intent = DeltaOrderIntent(symbol=ft.symbol, product_id=spec.product_id, side=side, contracts=1, leverage=lev, strategy_key=STRATEGY_KEY,
                                  signal_id=f"{ft.id}:{entry['signal_time'].isoformat()}:{side}", signal_time=entry["signal_time"], reference_price=ref, stop_price=stop, target_price=target)
    except (ValidationError, ValueError) as error:
        audit(db, ft.user_id, "decision", correlation, "no-intent", ft.symbol, {"allowed": False, "reason": f"no valid live intent: {str(error)[:200]}"}, now)
        db.commit()
        return None
    return attempt_order(db, ft, spec, intent, now=now, last_close=close_time, last_price=ref, client_factory=client_factory)


def scanner_live_block(sc: DeltaScanner) -> str | None:
    """Why this scanner can NOT execute live, or None. Only the allowlisted strategy, as the live forward test runs it (5 EMA, 5m or 15m), qualifies."""
    if sc.strategy_key not in policy.ALLOWED_STRATEGY_KEYS:
        return f"'{sc.strategy_key}' is not on the live allowlist ({', '.join(sorted(policy.ALLOWED_STRATEGY_KEYS))}); this scanner stays paper only"
    if sc.strategy_key in policy.SWEEP_RESOLUTIONS:
        return None if sc.resolution == policy.SWEEP_RESOLUTIONS[sc.strategy_key] else f"{sc.strategy_key} runs on {policy.SWEEP_RESOLUTIONS[sc.strategy_key]} candles only"
    if sc.resolution not in ("5m", "15m") or int((sc.params or {}).get("ema", 5)) != 5:
        return "only the 5 EMA alert-candle strategy on 5m or 15m candles can execute live"
    return live_gate.scanner_block(sc.snapshot)


def maybe_place_scanner(db: Session, sc: DeltaScanner, spec: Spec, entries: list[dict[str, Any]], candles: list[Candle], now: datetime,
                        client_factory: ClientFactory = DeltaOrderClient) -> DeltaLiveOrder | None:
    """A scanner's newest-candle entry on one contract -> a live intent, only if the scanner's Live switch is on AND its strategy is on the code allowlist.
    Any other scanner is inert: nothing is built, nothing is read from Delta, nothing is sent."""
    db.refresh(sc)
    if not sc.execute_live or sc.status != "active" or scanner_live_block(sc) is not None or not candles:
        return None
    last = candles[-1]
    entry = next((e for e in reversed(entries) if e["entry_time"] == last.open_time and not e["closed_same_bar"]), None)
    if entry is None:
        return None
    rr = Decimal(str((sc.params or {}).get("rr", 3)))
    ref, stop, side = last.close, entry["stop"], entry["side"]
    close_time = last.open_time + timedelta(seconds=RESOLUTION_SECONDS[sc.resolution])
    try:
        if spec.product_id is None:
            raise ValueError("the contract's product id is unknown")
        target = ref - rr * (stop - ref) if side == "sell" else ref + rr * (ref - stop)
        lev = policy.effective_leverage(spec.initial_margin_pct) or 1
        intent = DeltaOrderIntent(symbol=spec.symbol, product_id=spec.product_id, side=side, contracts=1, leverage=lev, strategy_key=sc.strategy_key,
                                  signal_id=f"scanner:{sc.id}:{spec.symbol}:{entry['signal_time'].isoformat()}:{side}", signal_time=entry["signal_time"], reference_price=ref,
                                  stop_price=stop, target_price=target)
    except (ValidationError, ValueError) as error:
        audit(db, sc.user_id, "decision", uuid4(), "no-intent", spec.symbol, {"allowed": False, "scanner": str(sc.id), "reason": f"no valid live intent: {str(error)[:200]}"}, now)
        db.commit()
        return None
    return attempt_order(db, sc, spec, intent, now=now, last_close=close_time, last_price=ref, client_factory=client_factory)


def maybe_place_sweep(db: Session, sc: DeltaScanner, spec: Spec, signal: dict[str, Any], now: datetime,
                      client_factory: ClientFactory = DeltaOrderClient) -> DeltaLiveOrder | None:
    """A liquidity-sweep signal confirmed on the newest completed candle -> a live intent, only if the scanner's Live switch is on and the strategy is allowlisted.
    Same gate as every live order (attempt_order): deployment flag, owner arming, 1 contract, min(25x, exchange max) leverage, fresh signal, stop and target attached."""
    db.refresh(sc)
    if not sc.execute_live or sc.status != "active" or scanner_live_block(sc) is not None or sc.strategy_key not in policy.SWEEP_RESOLUTIONS:
        return None
    try:
        if spec.product_id is None:
            raise ValueError("the contract's product id is unknown")
        lev = policy.effective_leverage(spec.initial_margin_pct) or 1
        intent = DeltaOrderIntent(symbol=spec.symbol, product_id=spec.product_id, side=signal["side"], contracts=1, leverage=lev, strategy_key=sc.strategy_key,
                                  signal_id=f"scanner:{sc.id}:{spec.symbol}:{signal['signal_time'].isoformat()}:{signal['side']}", signal_time=signal["signal_time"],
                                  reference_price=signal["reference"], stop_price=signal["stop"], target_price=signal["target"])
    except (ValidationError, ValueError) as error:
        audit(db, sc.user_id, "decision", uuid4(), "no-intent", spec.symbol, {"allowed": False, "scanner": str(sc.id), "reason": f"no valid live intent: {str(error)[:200]}"}, now)
        db.commit()
        return None
    return attempt_order(db, sc, spec, intent, now=now, last_close=signal["candle_close"], last_price=signal["reference"], client_factory=client_factory)


def scanner_kill(db: Session, sc: DeltaScanner, client_factory: ClientFactory = DeltaOrderClient, *, now: datetime | None = None) -> dict[str, Any]:
    """Scanner kill switch: its Live switch goes OFF first (no new orders), then this scanner's unfilled orders are cancelled. Positions are left alone (see close_all)."""
    now = now or _now()
    sc.execute_live, sc.updated_at = False, now
    audit(db, sc.user_id, "decision", uuid4(), "scanner-kill", "-", {"event": "scanner live switch off (kill)", "scanner": str(sc.id)}, now)
    db.commit()
    cancelled, failed = 0, []
    for row in db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.user_id == sc.user_id, DeltaLiveOrder.scanner_id == sc.id, DeltaLiveOrder.status == "placed")):
        try:
            reply = client_factory().cancel_order(row.delta_order_id or "0", row.product_id)
        except (ExecutionBlocked, ValueError) as error:
            failed.append({"symbol": row.symbol, "error": str(error)})
            continue
        if reply.ok:
            row.status, row.updated_at, cancelled = "cancelled", now, cancelled + 1
        else:
            failed.append({"symbol": row.symbol, "error": reply.error or "cancel refused"})
        audit(db, sc.user_id, "broker_reply", uuid4(), row.client_order_id, row.symbol, {"event": "cancel", "scanner": str(sc.id), "ok": reply.ok, "response": reply.body}, now)
    db.commit()
    return {"execute_live": False, "cancelled": cancelled, "cancel_failed": failed}


def scanner_close_all(db: Session, sc: DeltaScanner, client_factory: ClientFactory = DeltaOrderClient, *, now: datetime | None = None) -> dict[str, Any]:
    """Close every open position on a contract THIS scanner has traded, with a reduce-only market order (it can only shrink a position, never open one).
    The scanner's Live switch is turned off first. Positions on other contracts are never touched."""
    now = now or _now()
    if sc.execute_live:
        sc.execute_live, sc.updated_at = False, now
        db.commit()
    products = {r.product_id: r.symbol for r in db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.user_id == sc.user_id, DeltaLiveOrder.scanner_id == sc.id,
                                                                                          DeltaLiveOrder.status.in_(("placed", "filled", "closed"))))}
    closed, failed = [], []
    if not products:
        return {"closed": closed, "failed": failed, "note": "This scanner has no live orders, so there is nothing to close."}
    try:
        client = client_factory()
        reply = client._request("GET", "/v2/positions/margined")
    except (ExecutionBlocked, ValueError) as error:
        return {"closed": closed, "failed": [{"symbol": "-", "error": str(error)}]}
    rows = reply.body.get("result") if reply.ok else None
    if not isinstance(rows, list):
        return {"closed": closed, "failed": [{"symbol": "-", "error": "Delta positions could not be read; nothing was sent."}]}
    for p in rows:
        pid = p.get("product_id")
        try:
            size = int(Decimal(str(p.get("size") or 0)))
        except (ArithmeticError, ValueError):
            continue
        if size == 0 or pid not in products:
            continue
        symbol = products[pid]
        try:
            res = client.close_position(int(pid), size)
        except (ExecutionBlocked, ValueError) as error:
            failed.append({"symbol": symbol, "error": str(error)})
            continue
        (closed if res.ok else failed).append({"symbol": symbol, "size": size, **({} if res.ok else {"error": rejection_reason(res, "close")})})
        audit(db, sc.user_id, "broker_reply", uuid4(), f"close-{pid}", symbol, {"event": "close position (reduce-only market)", "scanner": str(sc.id), "size": size, "ok": res.ok,
                                                                              "http_status": res.status_code, "response": res.body}, now)
    db.commit()
    return {"closed": closed, "failed": failed}


def reconcile(db: Session, user_id: UUID, client_factory: ClientFactory = DeltaOrderClient) -> dict[str, int]:
    """Refresh this app's open orders from Delta. Anything unrecognised is stored verbatim and left as it was."""
    counts = {"checked": 0, "updated": 0, "errors": 0}
    rows = list(db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.user_id == user_id, DeltaLiveOrder.status.in_(OPEN), DeltaLiveOrder.delta_order_id.is_not(None))))
    if not rows:
        return counts
    client = client_factory()
    for row in rows:
        counts["checked"] += 1
        reply: BrokerReply = client.get_order(row.delta_order_id or "")
        if not reply.ok:
            counts["errors"] += 1
            row.response = {**(row.response or {}), "last_status_check": {"http_status": reply.status_code, "error": reply.error}}
            continue
        result = reply.body.get("result") if isinstance(reply.body.get("result"), dict) else {}
        state, before = str(result.get("state") or "").lower(), row.status
        if state == "cancelled":
            row.status = "cancelled"
        elif state in ("closed", "filled") and str(result.get("unfilled_size", "1")) in ("0", "0.0"):
            row.status = "filled"
            try:
                row.entry_price = Decimal(str(result.get("average_fill_price"))) if result.get("average_fill_price") else row.entry_price
            except ArithmeticError:
                pass
        row.response = {**(row.response or {}), "last_status": result}
        if row.status != before:
            counts["updated"] += 1
            row.updated_at = _now()
    db.commit()
    return counts


def disarm(db: Session, user_id: UUID, *, now: datetime | None = None, client_factory: ClientFactory = DeltaOrderClient) -> DeltaLiveState:
    now = now or _now()
    state = get_state(db, user_id)
    state.armed, state.disarmed_at, state.updated_at = False, now, now
    audit(db, user_id, "decision", uuid4(), "disarm", "-", {"event": "Delta live execution disarmed"}, now)
    db.commit()
    for row in list(db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.user_id == user_id, DeltaLiveOrder.status == "resting"))):
        try:
            withdraw(db, row, client_factory(), "disarm")      # a waiting entry must not trigger after disarming; the protection pass retries a failure
        except (ExecutionBlocked, ValueError):
            db.rollback()
    return state


def switch_all_off(db: Session, user_id: UUID, now: datetime, why: str) -> None:
    """Every per-test and per-scanner Live switch of this user OFF (database only; no call to Delta)."""
    for model, name in ((CryptoForwardTest, "per-test execute_live"), (DeltaScanner, "per-scanner execute_live")):
        for item in db.scalars(select(model).where(model.user_id == user_id, model.execute_live.is_(True))):
            item.execute_live, item.updated_at = False, now
            audit(db, user_id, "decision", uuid4(), "execute-live", "-", {"event": name, "enabled": False, "id": str(item.id), "why": why}, now)


def reset_all_off(db: Session, *, now: datetime | None = None) -> int:
    """At application start: disarm and switch everything off. Waiting entries are then cancelled by the live loop (not armed). Stops and targets already
    on Delta, and the check that a filled position holds them, are not affected."""
    now = now or _now()
    users = set(db.scalars(select(DeltaLiveState.user_id).where(DeltaLiveState.armed.is_(True))))
    users |= set(db.scalars(select(CryptoForwardTest.user_id).where(CryptoForwardTest.execute_live.is_(True))))
    users |= set(db.scalars(select(DeltaScanner.user_id).where(DeltaScanner.execute_live.is_(True))))
    for user_id in users:
        switch_all_off(db, user_id, now, "application start")
        state = get_state(db, user_id)
        if state.armed:
            state.armed, state.disarmed_at, state.updated_at = False, now, now
            audit(db, user_id, "decision", uuid4(), "disarm", "-", {"event": "Delta live execution disarmed", "why": "application start"}, now)
    db.commit()
    return len(users)


def kill_switch(db: Session, user_id: UUID, client_factory: ClientFactory = DeltaOrderClient, *, now: datetime | None = None) -> dict[str, Any]:
    """Disarm FIRST (so nothing new can be placed), then cancel this app's unfilled orders. Filled positions are reported, never guessed at."""
    now = now or _now()
    switch_all_off(db, user_id, now, "kill switch")
    disarm(db, user_id, now=now, client_factory=client_factory)
    cancelled, failed, filled = 0, [], []
    for row in db.scalars(select(DeltaLiveOrder).where(DeltaLiveOrder.user_id == user_id, DeltaLiveOrder.status.in_(OPEN))):
        if row.status == "filled":
            filled.append(row.symbol)
            continue
        try:
            reply = client_factory().cancel_order(row.delta_order_id or "0", row.product_id)
        except (ExecutionBlocked, ValueError) as error:
            failed.append({"symbol": row.symbol, "error": str(error)})
            continue
        if reply.ok:
            row.status, row.updated_at, cancelled = "cancelled", now, cancelled + 1
        else:
            failed.append({"symbol": row.symbol, "error": reply.error or "cancel refused"})
        audit(db, user_id, "broker_reply", uuid4(), row.client_order_id, row.symbol, {"event": "cancel", "ok": reply.ok, "response": reply.body}, now)
    db.commit()
    return {"armed": False, "cancelled": cancelled, "cancel_failed": failed, "filled_positions_still_open": filled,
            "note": "Filled positions are not closed by the kill switch: close them on Delta. Their stop and target stay attached on the exchange."}
