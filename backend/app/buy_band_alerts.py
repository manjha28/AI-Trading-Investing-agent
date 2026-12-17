"""Telegram alerts for stocks rated Ready to buy (Buy now) or Buy on trigger (owner ask, 14 Dec 2026).

Every 15 minutes in NSE hours (09:30 to 15:15 IST) the prices of the stocks in the stored daily report's "Ready to buy" and "Set up, waiting" sections are read
in one bulk Dhan quote request (1000 stocks per segment and call). A stock whose price traded today inside its buy band (the entry zone of a horizon whose
engine v4 decision is Buy now or Buy on trigger) gets one Telegram alert, the first time on that session; stocks found in the same check share one message.
After that the stock is not alerted again that day. At 15:15 one message lists every watched stock with its buy band, the price and whether (and when) it
reached the band today, as a table. Nothing is sent after the summary. Every message goes to the owner's chat and, when
TELEGRAM_GROUP_CHAT_ID is set, to that group as well.

Read-only market data; never an order. Decision support, not investment advice. Prices and bands are Decimal from their string form."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import NSE_NON_TRADING_DATES, settings

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
FIRST_SLOT, SUMMARY_SLOT, CLOSE = time(9, 30), time(15, 15), time(15, 30)
STEP_MINUTES = 15
MAX_REPORT_AGE = timedelta(days=5)            # an older stored report is not used: its bands would be out of date
BATCH = 1000
BUY = ("buy_now", "buy_on_trigger")
LABEL = {"buy_now": "Buy now", "buy_on_trigger": "Buy on trigger"}
HORIZONS = ("swing", "positional", "long_term")
SHORT_H = {"swing": "S", "positional": "P", "long_term": "L"}
NOTE = "Decision support, not investment advice; not an order."

Fetch = Callable[[dict[str, list[str]]], dict[str, dict[str, Any]]]
Send = Callable[..., bool]


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() and d > 0 else None


def slot_for(now: datetime) -> time | None:
    """The quarter-hour check this moment belongs to (09:30 ... 15:15 IST) on an NSE trading day, else None. The 15:15 slot lasts until the 15:30 close."""
    local = now.astimezone(IST)
    if local.weekday() >= 5 or local.date() in NSE_NON_TRADING_DATES or not FIRST_SLOT <= local.time() < CLOSE:
        return None
    slot = time(local.hour, local.minute - local.minute % STEP_MINUTES)
    return min(slot, SUMMARY_SLOT)


def watch_list(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Stocks to watch from the stored daily report: "Ready to buy" and "Set up, waiting" cards that are current, with every horizon whose engine decision is
    Buy now or Buy on trigger and whose entry zone is known."""
    out: list[dict[str, Any]] = []
    buckets = (payload or {}).get("buckets") or {}
    for bucket in ("buy", "setup_waiting"):
        for row in buckets.get(bucket) or []:
            if not row.get("instrument_id"):
                continue
            bands = []
            for c in row.get("calls") or []:            # a locked call waiting for its entry is watched on its own fixed band, whatever tonight's verdict says
                low, high = _dec(c.get("zone_low")), _dec(c.get("zone_high"))
                if c.get("status") == "waiting" and low is not None and high is not None and low <= high:
                    bands.append({"horizon": c["horizon"], "decision": c.get("verdict") if c.get("verdict") in BUY else "buy_on_trigger", "low": low, "high": high})
            if row.get("stale") or row.get("stale_close"):
                if bands:
                    bands.sort(key=lambda b: (BUY.index(b["decision"]), HORIZONS.index(b["horizon"])))
                    out.append({"instrument_id": str(row["instrument_id"]), "symbol": row.get("symbol") or "?", "bands": bands})
                continue
            eng = ((row.get("engine") or {}).get("horizons")) or {}
            for h in HORIZONS:
                if any(b["horizon"] == h for b in bands):
                    continue
                decision = (eng.get(h) or {}).get("decision")
                zone = (((row.get("levels") or {}).get(h)) or {}).get("entry_zone") or {}
                low, high = _dec(zone.get("low")), _dec(zone.get("high"))
                if decision in BUY and low is not None and high is not None and low <= high:
                    bands.append({"horizon": h, "decision": decision, "low": low, "high": high})
            if bands:
                bands.sort(key=lambda b: (BUY.index(b["decision"]), HORIZONS.index(b["horizon"])))
                out.append({"instrument_id": str(row["instrument_id"]), "symbol": row.get("symbol") or "?", "bands": bands})
    return out


CALL_KIND = {"target": "call_target", "stop": "call_stop", "book": "call_book"}


def trade_watch(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Locked calls in the trade: the level that ends them (target, stop) and, for a call that books part at the first target, that target too."""
    out = []
    for rows in ((payload or {}).get("buckets") or {}).values():
        for row in rows or []:
            for c in row.get("calls") or []:
                if c.get("status") not in ("open", "book_profit") or not c.get("id"):
                    continue
                booked = c["status"] == "book_profit"
                part_book = bool(c.get("target2") and c.get("part_book"))
                if booked and c.get("target2"):
                    target, book = _dec(c.get("target2")), None
                elif part_book:
                    # Not booked yet: the first target is the part-book level and the call ends at the second. Using the first target as "the target"
                    # meant the book-part message could never fire and the alert read as a full exit.
                    target, book = _dec(c.get("target2")), _dec(c.get("target"))
                else:
                    target, book = _dec(c.get("target")), None
                out.append({"call_id": str(c["id"]), "instrument_id": str(row["instrument_id"]), "symbol": row.get("symbol") or "?", "horizon": c["horizon"],
                            "target": target, "stop": _dec(c.get("stop_now")) or _dec(c.get("stop")), "book": book})
    return out


def trade_hit(price: Decimal | None, item: dict[str, Any]) -> tuple[str, Decimal] | None:
    if price is None:
        return None
    if item["stop"] is not None and price <= item["stop"]:
        return "stop", item["stop"]
    if item["target"] is not None and price >= item["target"]:
        return "target", item["target"]
    if item["book"] is not None and price >= item["book"]:
        return "book", item["book"]
    return None


TRADE_TEXT = {"target": "reached its target", "stop": "reached its stop", "book": "reached its first target: book part, stop to entry"}


def band_hit(price: Decimal | None, bands: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The first band (Buy now before Buy on trigger, shorter horizon first) whose low <= price <= high."""
    if price is None:
        return None
    return next((b for b in bands if b["low"] <= price <= b["high"]), None)


def fetch_prices(db: Session, instrument_ids: list[str], fetch: Fetch, now: datetime) -> dict[str, Decimal]:
    """{instrument id: last traded price} for stocks that traded today, from bulk Dhan quotes. A stock without a trade today has no price (never a guess)."""
    from app.models import InstrumentProviderIdentifier
    by_key: dict[tuple[str, str], str] = {}
    ids = [UUID(i) for i in instrument_ids]
    for k in range(0, len(ids), 1000):
        for m in db.scalars(select(InstrumentProviderIdentifier).where(
                InstrumentProviderIdentifier.provider == "dhan", InstrumentProviderIdentifier.is_verified.is_(True),
                InstrumentProviderIdentifier.instrument_id.in_(ids[k:k + 1000]))):
            security_id, _, segment = m.provider_instrument_id.partition("|")
            if security_id.isdigit():
                by_key.setdefault((segment or "NSE_EQ", security_id), str(m.instrument_id))
    keys = sorted(by_key)
    today = now.astimezone(IST).date()
    out: dict[str, Decimal] = {}
    for segment in sorted({s for s, _ in keys}):
        seg_ids = [sid for s, sid in keys if s == segment]
        for start in range(0, len(seg_ids), BATCH):
            for seg, rows in (fetch({segment: seg_ids[start:start + BATCH]}) or {}).items():
                for security_id, bar in (rows or {}).items():
                    iid = by_key.get((seg, str(security_id)))
                    ts = getattr(bar, "timestamp", None)
                    if iid is None or ts is None:
                        continue
                    ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
                    price = _dec(getattr(bar, "close", None))
                    if ts.astimezone(IST).date() == today and price is not None:
                        out[iid] = price
    return out


def _fmt(d: Decimal | None) -> str:
    if d is None:
        return "—"
    return f"{d:.0f}" if d >= 1000 else f"{d:.2f}"


def _band_text(b: dict[str, Any]) -> str:
    return f"{_fmt(b['low'])}-{_fmt(b['high'])}"


def summary_lines(items: list[dict[str, Any]], prices: dict[str, Decimal], hits: dict[str, Any]) -> list[str]:
    """The 3:15 PM table: stock, buy band, price now, and the time it first traded in the band today (or "No")."""
    rows = []
    for it in items:
        hit = hits.get(it["instrument_id"])
        band = next((b for b in it["bands"] if hit is not None and b["horizon"] == hit.horizon), it["bands"][0])
        at = None if hit is None else (hit.at if hit.at.tzinfo else hit.at.replace(tzinfo=timezone.utc))
        when = at.astimezone(IST).strftime("%H:%M") if at is not None else "No"
        tag = ("T" if band["decision"] == "buy_on_trigger" else "B") + SHORT_H[band["horizon"]]
        rows.append((hit is None, it["symbol"], tag, _band_text(band), _fmt(prices.get(it["instrument_id"])), when))
    rows.sort(key=lambda r: (r[0], r[1]))
    w = [max([len(h)] + [len(r[i]) for r in rows]) for i, h in ((1, "Stock"), (2, "Type"), (3, "Buy band"), (4, "Now"), (5, "Hit"))]
    line = lambda c: "  ".join([c[0].ljust(w[0]), c[1].ljust(w[1]), c[2].rjust(w[2]), c[3].rjust(w[3]), c[4]])  # noqa: E731
    return [line(("Stock", "Type", "Buy band", "Now", "Hit")), line(tuple("-" * n for n in w))] + [line(r[1:]) for r in rows]


def check(db: Session, user_id: UUID, payload: dict[str, Any], fetch: Fetch, now: datetime, *, send_lines: Send) -> dict[str, Any]:
    """One 15-minute check for one owner. Returns what it did. Writes a row for each first hit of the session and for the summary, so a restart never repeats one."""
    from app.models import BuyBandAlert
    slot = slot_for(now)
    if slot is None:
        return {"skipped": "market_closed"}
    session_day: date = now.astimezone(IST).date()
    items = watch_list(payload)
    trades = trade_watch(payload)
    ids = sorted({i["instrument_id"] for i in items} | {t["instrument_id"] for t in trades})
    prices = fetch_prices(db, ids, fetch, now) if ids else {}
    hits = {str(r.instrument_id): r for r in db.scalars(select(BuyBandAlert).where(
        BuyBandAlert.user_id == user_id, BuyBandAlert.session_date == session_day, BuyBandAlert.kind == "band"))}
    new: list[BuyBandAlert] = []
    for it in items:
        if it["instrument_id"] in hits:
            continue
        band = band_hit(prices.get(it["instrument_id"]), it["bands"])
        if band is None:
            continue
        row = BuyBandAlert(user_id=user_id, session_date=session_day, kind="band", dedupe_key=f"band:{it['instrument_id']}:{session_day.isoformat()}",
                           instrument_id=UUID(it["instrument_id"]), symbol=it["symbol"][:32], horizon=band["horizon"], price=prices[it["instrument_id"]],
                           band_low=band["low"], band_high=band["high"], at=now, telegram_sent=False)
        db.add(row)
        try:
            db.flush()
        except IntegrityError:          # another process recorded this session's hits at the same moment: leave this slot to it
            db.rollback()
            return {"skipped": "recorded_elsewhere"}
        hits[it["instrument_id"]] = row
        new.append(row)
    db.commit()
    trade_new: list[tuple[BuyBandAlert, str]] = []
    for t in trades:
        hit = trade_hit(prices.get(t["instrument_id"]), t)
        if hit is None:
            continue
        kind, level = hit
        key = f"call:{t['call_id']}:{kind}"                 # once per call and level, never repeated on later days
        if db.scalar(select(BuyBandAlert.id).where(BuyBandAlert.user_id == user_id, BuyBandAlert.dedupe_key == key)) is not None:
            continue
        row = BuyBandAlert(user_id=user_id, session_date=session_day, kind=CALL_KIND[kind], dedupe_key=key, instrument_id=UUID(t["instrument_id"]), symbol=t["symbol"][:32],
                           horizon=t["horizon"], price=prices[t["instrument_id"]], band_low=level, band_high=level, at=now, telegram_sent=False)
        db.add(row)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            continue
        trade_new.append((row, kind))
    db.commit()
    if trade_new:
        lines = [f"{r.symbol}  ₹{_fmt(r.price)}  {TRADE_TEXT[kind]} {_fmt(r.band_low)}  ({r.horizon.replace('_', '-') if r.horizon else ''} call)" for r, kind in trade_new]
        sent = send_lines(lines + [NOTE], header=f"Nexus: our calls ({now.astimezone(IST).strftime('%H:%M')} IST)", also_group=True)
        for r, _ in trade_new:
            r.telegram_sent = sent
        db.commit()
    result: dict[str, Any] = {"slot": slot.strftime("%H:%M"), "watched": len(items), "trades": len(trades), "priced": len(prices), "new_hits": len(new), "call_alerts": len(trade_new), "summary": False}
    if new and slot < SUMMARY_SLOT:     # after the first alert a stock waits for the 3:15 PM table; at 15:15 the table itself reports the new ones
        decision = {(it["instrument_id"], b["horizon"]): b["decision"] for it in items for b in it["bands"]}
        lines = [f"{r.symbol}  ₹{_fmt(r.price)}  band {_fmt(r.band_low)}-{_fmt(r.band_high)}  "
                 f"({LABEL[decision[(str(r.instrument_id), r.horizon)]]}, {r.horizon.replace('_', '-')})" for r in new]
        sent = send_lines(lines + [NOTE], header=f"Nexus: at buy levels now ({now.astimezone(IST).strftime('%H:%M')} IST)", also_group=True)
        for r in new:
            r.telegram_sent = sent
        db.commit()
    if slot == SUMMARY_SLOT:
        key = f"summary:{session_day.isoformat()}"
        if db.scalar(select(BuyBandAlert.id).where(BuyBandAlert.user_id == user_id, BuyBandAlert.dedupe_key == key)) is None:
            if items:
                table = summary_lines(items, prices, hits)
                hit_count = sum(1 for it in items if it["instrument_id"] in hits)
                header = f"Nexus buy band summary {session_day.strftime('%d %b')}, 3:15 PM: {hit_count} of {len(items)} reached the buy band today"
                legend = "Type: B = Buy now, T = Buy on trigger; S/P/L = swing/positional/long-term. Now = last trade today. " + NOTE
                sent = send_lines(table, header=header, monospace=True, also_group=True)
                if sent:
                    send_lines([legend], also_group=True)
            else:
                sent = send_lines([f"Nexus buy band summary {session_day.strftime('%d %b')}, 3:15 PM: no Buy now or Buy on trigger stock was on watch today."], also_group=True)
            if not sent:
                result["retry"] = True          # nothing recorded: the loop tries the table again within the 15:15 slot instead of losing the day's summary
                return result
            row = BuyBandAlert(user_id=user_id, session_date=session_day, kind="summary", dedupe_key=key, at=now, telegram_sent=sent)
            db.add(row)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
            result["summary"] = True
    return result


def _run_once(now: datetime) -> dict[str, Any] | None:
    from app.api.market_data import _fresh_dhan_tokens_worker
    from app.broker_adapters import DhanAdapter
    from app.db import engine
    from app.models import BrokerCredential, User, UserMarketDataSettings
    from app.models.report_snapshot import DailyReportSnapshot
    from app.services import telegram

    if not telegram.configured():
        return {"skipped": "telegram_not_configured"}
    with Session(engine) as db:
        user = db.scalar(select(User).join(UserMarketDataSettings, UserMarketDataSettings.user_id == User.id).join(BrokerCredential, BrokerCredential.user_id == User.id)
                         .where(User.email_verified.is_(True), UserMarketDataSettings.selected_provider == "dhan", BrokerCredential.broker == "dhan")
                         .order_by(User.created_at).limit(1))
        if user is None:
            return {"skipped": "no_dhan_owner"}
        snap = db.scalar(select(DailyReportSnapshot).where(DailyReportSnapshot.user_id == user.id))
        if snap is None:
            return {"skipped": "no_stored_report"}
        built = snap.built_at if snap.built_at.tzinfo else snap.built_at.replace(tzinfo=timezone.utc)
        if now - built > MAX_REPORT_AGE:
            return {"skipped": "stored_report_too_old"}
        adapter = DhanAdapter()
        tokens = _fresh_dhan_tokens_worker(user.id, adapter)
        return check(db, user.id, snap.payload or {}, lambda request: adapter.get_market_quotes_batch(tokens["access_token"], tokens, request, force_refresh=True),
                     now, send_lines=telegram.send_lines)


async def buy_band_alert_loop() -> None:
    """Wakes every 30 seconds; runs each quarter-hour slot once (a slot missed during a restart runs as soon as the process is back within it; a failed slot is not retried)."""
    await asyncio.sleep(75)          # stagger after the other Dhan loops at start-up
    done: tuple[date, time] | None = None
    tries: dict[tuple[date, time], int] = {}
    while True:
        key = None
        try:
            now = datetime.now(timezone.utc)
            slot = slot_for(now)
            key = (now.astimezone(IST).date(), slot) if slot else None
            if key is not None and key != done:
                tries = {key: tries.get(key, 0) + 1}
                if tries[key] >= MAX_TRIES_PER_SLOT:
                    done = key                                        # last try for this slot: a lasting failure waits for the next slot instead of retrying all session
                result = await asyncio.to_thread(_run_once, now)
                logger.warning("buy_band_check %s", result)        # warning level so it shows in production logs (one line per 15 minutes in market hours)
                if not (isinstance(result, dict) and result.get("retry")):
                    done = key
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - tried again 30 seconds later, up to MAX_TRIES_PER_SLOT times in the slot
            logger.warning("buy_band_check_failed error_class=%s try=%s", type(error).__name__, tries.get(key, 0) if key else 0)
        await asyncio.sleep(30)


MAX_TRIES_PER_SLOT = 3      # a short Dhan or Telegram failure used to lose the slot (and at 15:15 the whole day's table)
