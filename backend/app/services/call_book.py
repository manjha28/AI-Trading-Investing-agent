"""Locked buy calls (owner ask, 15 Dec 2026).

The first time a stock is SHOWN as a buy on a horizon (Ready to buy / Wait for entry on the Daily report), the call is opened with its entry band, stop and targets frozen.
From then on the call, not the nightly verdict, decides what the page shows for that stock and horizon, until the call ends:

  waiting      entry band not reached yet; the entry is valid for a set number of sessions (then: expired)
  open         entry filled, in the trade
  book_profit  the first target was reached and a second target is ahead: part booked, stop moved to the entry price
  target_hit / booked_exit / stop_hit / time_up / expired / cancelled / exit_early / withdrawn   (closed)

A later verdict never rewrites a call. A weaker view adds a dated note; only a hard reason (a material negative headline, a governance event or a fundamentals red flag)
ends a call early. After a call closes the stock and horizon rest for a cooling period before a new call. Every closed call stays as the permanent record.

The lifecycle settings per horizon (entry window, part booking, cooling) come from ``call_book_settings`` (measured on the server by ``call_calibration``), else the defaults.
The daily bars decide every status (the stop is checked before a target each day; no target credit on the day a resting entry fills). Decision support, not investment
advice; hypothetical results, never real P&L."""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

logger = logging.getLogger(__name__)

HORIZONS = ("swing", "positional", "long_term")
BUY = ("buy_now", "buy_on_trigger")
ACTIVE = ("waiting", "open", "book_profit")
CLOSED = ("target_hit", "booked_exit", "stop_hit", "time_up", "expired", "cancelled", "exit_early", "withdrawn")
STATUS_TEXT = {"waiting": "Waiting for entry", "open": "In trade", "book_profit": "Book profit", "target_hit": "Target hit", "booked_exit": "Profit booked",
               "stop_hit": "Stop hit", "time_up": "Time up", "expired": "Expired", "cancelled": "Cancelled", "exit_early": "Exited early", "withdrawn": "Withdrawn"}
HARD_VETOES = ("material_news", "governance", "fundamentals")       # the only reasons a call ends before its stop, target or time
DEFAULTS: dict[str, dict[str, Any]] = {
    "swing": {"entry_window": 5, "hold": 15, "part_book": False, "cool_after_loss": 5, "cool_after_win": 0, "refresh_days": 5},
    "positional": {"entry_window": 10, "hold": 60, "part_book": True, "cool_after_loss": 10, "cool_after_win": 0, "refresh_days": 5},
    "long_term": {"entry_window": 20, "hold": 250, "part_book": True, "cool_after_loss": 20, "cool_after_win": 0, "refresh_days": 5},
}
# V5 calls follow V5's own exits (owner, 17 Dec 2026), whatever the calibrated settings say: swing 15 sessions; positional 26 weeks, half booked at the first target with the
# stop moved to the entry, the rest trailed under the 10-week (50-session) average, and an exit on a weekly close below the 30-week average. Long-term V5 calls are not
# opened: long-term runs forward only, recorded in the decision log, until it has a record of its own.
V5_LIFECYCLE: dict[str, dict[str, Any]] = {"swing": {"hold": 15, "part_book": False}, "positional": {"hold": 130, "part_book": True, "trail_sessions": 50, "trend_weeks": 30}}
ADD_NOTE_GAP_DAYS = 28
UPDATE_EVERY = timedelta(minutes=10)
_LAST_UPDATE: dict[str, datetime] = {}


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() and d > 0 else None


def _sessions_after(start: date, n: int) -> date:
    from app.services.call_tracker import _sessions_after as after
    return after(start, n)


def is_v5(levels: dict[str, Any] | None) -> bool:
    return str((levels or {}).get("engine") or "").startswith("engine-v5")


def cfg_for(levels: dict[str, Any] | None, horizon: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """The lifecycle a call follows: V5 calls take V5's own exits on top of the horizon's settings."""
    return {**cfg, **V5_LIFECYCLE.get(horizon, {})} if is_v5(levels) else cfg


def load_settings(db: Any) -> dict[str, dict[str, Any]]:
    out = {h: dict(v) for h, v in DEFAULTS.items()}
    try:
        from app.models.stock_call import CallBookSettings
        for row in db.scalars(select(CallBookSettings)):
            if row.horizon in out and isinstance(row.settings, dict):
                out[row.horizon].update({k: v for k, v in row.settings.items() if k in DEFAULTS[row.horizon]})
    except Exception:  # noqa: BLE001 - not migrated yet: the defaults
        db.rollback()
    return out


# ───────────── the lifecycle on daily bars (pure; the calibration replays the same function) ─────────────
def play(entry_status: str, planned: float, stop: float, t1: float, t2: float | None, o: Any, h: Any, lo: Any, c: Any, cfg: dict[str, Any],
         trail: Any = None, trend_exit: Any = None) -> dict[str, Any]:
    """One locked call on the completed daily bars after the call session (index 0 = next session). Returns the status and, when traded, the indexes and prices.
    trail[k]: a level known before bar k opens (an average of earlier closes); once part is booked the stop follows it up. trend_exit[k]: bar k closes a week below
    the trend average, so the call ends at that close. Both optional (V5 positional calls)."""
    n, window, hold = len(o), int(cfg["entry_window"]), int(cfg["hold"])
    k_in, entry = None, None
    if entry_status == "ENTER_NOW":
        if n:
            k_in, entry = 0, float(o[0])
    elif entry_status == "BUY_STOP":                                      # a breakout trigger: fills only when the price trades up through the entry
        for k in range(min(window, n)):
            if float(h[k]) >= planned:
                k_in, entry = k, max(planned, float(o[k]))
                break
    else:
        for k in range(min(window, n)):
            if float(lo[k]) <= planned:
                k_in, entry = k, min(planned, float(o[k]))
                break
    if k_in is None or entry is None:
        return {"status": "expired" if n >= (1 if entry_status == "ENTER_NOW" else window) else "waiting"}
    if entry <= stop:
        return {"status": "cancelled", "entry": entry, "k_in": k_in}
    part = bool(cfg.get("part_book")) and t2 is not None and t2 > t1
    stop_now, booked_k = stop, None
    limit_bar = entry_status != "ENTER_NOW"
    last = k_in + hold
    for k in range(k_in, min(last, n - 1) + 1):
        if booked_k is not None and trail is not None and k < len(trail) and trail[k] == trail[k]:      # NaN-safe: no average yet, no trail
            stop_now = max(stop_now, float(trail[k]))
        if float(lo[k]) <= stop_now:
            px = min(float(o[k]), stop_now)
            if booked_k is not None:
                return {"status": "booked_exit", "entry": entry, "k_in": k_in, "k_book": booked_k, "k_out": k, "exit": px, "book_price": t1}
            return {"status": "stop_hit", "entry": entry, "k_in": k_in, "k_out": k, "exit": px}
        if limit_bar and k == k_in:
            continue
        if booked_k is None and float(h[k]) >= t1:
            if not part:
                return {"status": "target_hit", "entry": entry, "k_in": k_in, "k_out": k, "exit": t1}
            booked_k, stop_now = k, max(stop_now, entry)
            if t2 is not None and float(h[k]) >= t2:
                return {"status": "target_hit", "entry": entry, "k_in": k_in, "k_book": k, "k_out": k, "exit": t2, "book_price": t1}
            continue
        if booked_k is not None and t2 is not None and float(h[k]) >= t2:
            return {"status": "target_hit", "entry": entry, "k_in": k_in, "k_book": booked_k, "k_out": k, "exit": t2, "book_price": t1}
        if trend_exit is not None and k < len(trend_exit) and bool(trend_exit[k]):
            out = {"status": "exit_early", "entry": entry, "k_in": k_in, "k_out": k, "exit": float(c[k]), "trend": True}
            if booked_k is not None:
                out.update(k_book=booked_k, book_price=t1)
            return out
    if last <= n - 1:
        out = {"status": "time_up", "entry": entry, "k_in": k_in, "k_out": last, "exit": float(c[last])}
        if booked_k is not None:
            out.update(k_book=booked_k, book_price=t1)
        return out
    out = {"status": "book_profit" if booked_k is not None else "open", "entry": entry, "k_in": k_in}
    if booked_k is not None:
        out.update(k_book=booked_k, book_price=t1)
    return out


def realised_pct(r: dict[str, Any]) -> float | None:
    """Return of a played call in %: half at the first target and half at the exit once part was booked."""
    if "exit" not in r or not r.get("entry"):
        return None
    entry = float(r["entry"])
    full = float(r["exit"]) / entry - 1
    if r.get("book_price") is not None:
        full = 0.5 * (float(r["book_price"]) / entry - 1) + 0.5 * full
    return 100 * full


def result_of(status: str, pct: float | None) -> str | None:
    if status in ACTIVE:
        return None
    if status in ("expired", "cancelled", "withdrawn") or pct is None:
        return "no_trade"
    return "right" if pct > 0 else "wrong"


# ───────────── opening calls from what the page shows ─────────────
def _levels_numbers(lv: dict[str, Any]) -> tuple[Decimal, Decimal | None, Decimal | None, Decimal, Decimal, Decimal | None] | None:
    targets = [t for t in (lv.get("targets") or []) if isinstance(t, dict)]
    planned, stop = _dec(lv.get("planned_entry")), _dec(lv.get("stop"))
    t1 = _dec(targets[0].get("price")) if targets else None
    t2 = _dec(targets[1].get("price")) if len(targets) > 1 else None
    zone = lv.get("entry_zone") or {}
    if planned is None or stop is None or t1 is None or not stop < planned < t1:
        return None
    return planned, _dec(zone.get("low")), _dec(zone.get("high")), stop, t1, t2 if t2 is not None and t2 > t1 else None


def _blocking(db: Any, user_id: Any, instrument_id: Any, horizon: str, day: date) -> bool:
    """An active call, a call already made on this day, or a cooling period still running blocks a new call."""
    from app.models.stock_call import StockCall
    for c in db.scalars(select(StockCall).where(StockCall.user_id == user_id, StockCall.instrument_id == instrument_id, StockCall.horizon == horizon)):
        if c.status in ACTIVE or c.called_on == day or (c.cool_until is not None and c.cool_until > day):
            return True
    return False


def open_call(db: Any, user_id: Any, instrument_id: Any, horizon: str, levels: dict[str, Any], verdict: str, called_on: date, now: datetime, cfg: dict[str, Any],
              *, source: str = "report") -> Any | None:
    from app.models.stock_call import StockCall
    nums = _levels_numbers(levels or {})
    if nums is None or _blocking(db, user_id, instrument_id, horizon, called_on):
        return None
    planned, zlo, zhi, stop, t1, t2 = nums
    call = StockCall(user_id=user_id, instrument_id=instrument_id, horizon=horizon, called_on=called_on, called_at=now, verdict=verdict if verdict in BUY else "buy_on_trigger",
                     source=source, levels={k: v for k, v in (levels or {}).items() if k != "timing"} | ({"timing": levels["timing"]} if levels.get("timing") else {}),
                     planned_entry=planned, zone_low=zlo, zone_high=zhi, stop=stop, target1=t1, target2=t2,
                     entry_by=_sessions_after(called_on, int(cfg["entry_window"])), status="waiting", notes=[], updated_at=now)
    db.add(call)
    db.flush()
    return call


# ───────────── following calls on the stored daily bars ─────────────
def _frame(db: Any, instrument_id: Any, now: datetime) -> Any:
    from app.services import gates_v2, research_pipeline as rp
    f = rp._daily_frame(db, instrument_id, None, limit=400)
    return None if f is None else gates_v2.drop_forming_bar(f, now)


def exit_series(frame: Any, index: Any, cfg: dict[str, Any]) -> tuple[Any, Any]:
    """For the bars in ``index``: the trailing average known before each bar opens, and whether each bar closes a completed week below the trend average."""
    if frame is None or not len(index) or not (cfg.get("trail_sessions") or cfg.get("trend_weeks")):
        return None, None
    c = frame["close"].astype(float)
    trail = None
    if cfg.get("trail_sessions"):
        trail = c.rolling(int(cfg["trail_sessions"])).mean().shift(1).reindex(index).to_numpy()
    trend = None
    if cfg.get("trend_weeks"):
        idx = c.index.tz_localize(None) if getattr(c.index, "tz", None) is not None else c.index
        weeks = c.groupby(idx.to_period("W-FRI"))
        last_day = weeks.apply(lambda s: s.index[-1])
        wclose = weeks.last()
        avg = wclose.rolling(int(cfg["trend_weeks"])).mean()
        done = [p for p in wclose.index if p != wclose.index[-1] or c.index[-1].weekday() == 4]      # the latest week counts once it has its Friday close
        below = {last_day[p]: True for p in done if avg[p] == avg[p] and wclose[p] < avg[p]}
        trend = [bool(below.get(ts, False)) for ts in index]
    return trail, trend


def apply_play(call: Any, frame: Any, cfg: dict[str, Any], now: datetime) -> str | None:
    """Re-play one call on its bars; updates the row. Returns the new status when it changed."""
    import pandas as pd
    if call.status in CLOSED or frame is None:
        return None
    after = frame.loc[frame.index > pd.Timestamp(call.called_on)]
    lv = call.levels or {}
    cfg = cfg_for(lv, call.horizon, cfg)
    trail, trend = exit_series(frame, after.index, cfg)
    r = play(str(lv.get("entry_status") or "WAIT_FOR_ENTRY"), float(call.planned_entry), float(call.stop), float(call.target1),
             None if call.target2 is None else float(call.target2), after["open"].to_numpy(), after["high"].to_numpy(), after["low"].to_numpy(), after["close"].to_numpy(), cfg,
             trail=trail, trend_exit=trend)
    before = call.status
    call.status = r["status"]
    idx = after.index
    if len(after):
        call.last_price, call.last_price_on = _dec(round(float(after["close"].iloc[-1]), 4)), idx[-1].date()
    if r.get("k_in") is not None:
        call.filled_on, call.entry_price = idx[r["k_in"]].date(), _dec(round(float(r["entry"]), 4))
    if r.get("k_book") is not None:
        call.booked_on = idx[r["k_book"]].date()
    if call.status in CLOSED:
        if r.get("k_out") is not None:
            call.exit_on, call.exit_price = idx[r["k_out"]].date(), _dec(round(float(r["exit"]), 4))
        elif len(after):
            call.exit_on = idx[min(len(after), int(cfg["entry_window"])) - 1].date()
        pct = realised_pct(r)
        call.return_pct = None if pct is None else Decimal(str(round(pct, 4)))
        call.result = result_of(call.status, pct)
        rest = cfg["cool_after_loss"] if call.result == "wrong" else cfg["cool_after_win"] if call.result == "right" else 0
        call.cool_until = _sessions_after(call.exit_on or call.called_on, int(rest)) if rest else None
    elif call.entry_price is not None and call.last_price is not None:
        call.return_pct = Decimal(str(round(100 * (float(call.last_price) / float(call.entry_price) - 1), 4)))
    if r.get("trend") and before != call.status and call.exit_on is not None:
        _note(call, call.exit_on, "exit", f"Ended on {call.exit_on.strftime('%d %b')}: the week closed below the 30-week average, so the positional trend has broken.")
    if call.status == "book_profit" and before != "book_profit" and call.booked_on is not None:
        _note(call, call.booked_on, "reduce", f"First target {call.target1:.2f} reached: book part of the position and move the stop to the entry price {call.entry_price:.2f}.")
    call.updated_at = now
    return call.status if call.status != before else None


def _note(call: Any, on: date, kind: str, text: str) -> bool:
    notes = list(call.notes or [])
    if any(n.get("kind") == kind and n.get("text") == text for n in notes):
        return False
    notes.append({"on": on.isoformat(), "kind": kind, "text": text})
    call.notes = notes[-12:]
    return True


def _close_now(call: Any, status: str, on: date, cfg: dict[str, Any], now: datetime) -> None:
    traded = call.entry_price is not None and call.status in ("open", "book_profit")
    call.status = status if traded else "withdrawn"
    call.exit_on = on
    if traded and call.last_price is not None:
        call.exit_price = call.last_price
        pct = 100 * (float(call.last_price) / float(call.entry_price) - 1)
        if call.booked_on is not None:
            pct = 0.5 * 100 * (float(call.target1) / float(call.entry_price) - 1) + 0.5 * pct
        call.return_pct = Decimal(str(round(pct, 4)))
        call.result = result_of(call.status, pct)
    else:
        call.result = "no_trade"
    rest = cfg["cool_after_loss"] if call.result == "wrong" else 0
    call.cool_until = _sessions_after(on, int(rest)) if rest else None
    call.updated_at = now


VERDICT_TEXT = {"watch": "Watch", "not_now": "Not now", "avoid": "Avoid", "not_assessable": "Not enough data"}


def review(db: Any, call: Any, cfg: dict[str, Any], now: datetime) -> str | None:
    """Compare the newest current verdict with the call: a weaker view adds a dated note; a hard reason ends the call (exit_early, or withdrawn before the entry).
    Long-term trades get Add notes when price is back in the entry band and the view is still a buy."""
    from app.models.stock_verdict import StockVerdict
    if call.status not in ACTIVE:
        return None
    if is_v5(call.levels):
        return review_v5(db, call, cfg, now)
    v = db.scalar(select(StockVerdict).where(StockVerdict.user_id == call.user_id, StockVerdict.instrument_id == call.instrument_id, StockVerdict.horizon == call.horizon,
                                             StockVerdict.as_of > call.called_on).order_by(StockVerdict.as_of.desc()).limit(1))
    if v is None:
        return None
    rs = v.reasons or {}
    if "stale_data" in (rs.get("unknown_veto") or []):
        return None                                                        # a verdict on stale data says nothing new
    reason = str(((rs.get("reasons") or rs.get("top_reasons") or [""]) or [""])[0])[:160]
    if v.verdict == "avoid" and rs.get("veto") in HARD_VETOES:
        _note(call, v.as_of, "exit", f"Ended early on {v.as_of.strftime('%d %b')}: {reason}")
        _close_now(call, "exit_early", call.last_price_on or v.as_of, cfg, now)
        return str(call.status)
    if rs.get("veto") == "event":
        _note(call, v.as_of, "event", f"{reason} Consider booking part before it." if call.status in ("open", "book_profit") else reason)
        return None
    if v.verdict not in BUY:
        _note(call, v.as_of, "review", f"Our latest check ({v.as_of.strftime('%d %b')}) rates it {VERDICT_TEXT.get(v.verdict, v.verdict)}: {reason} The call stands with its stop.")
        return None
    if call.horizon == "long_term" and call.status in ("open", "book_profit") and call.last_price is not None and call.zone_low is not None and call.zone_high is not None \
            and call.zone_low <= call.last_price <= call.zone_high:
        last_add = max((date.fromisoformat(n["on"]) for n in (call.notes or []) if n.get("kind") == "add"), default=None)
        if last_add is None or (v.as_of - last_add).days >= ADD_NOTE_GAP_DAYS:
            _note(call, v.as_of, "add", f"Back in the entry band ({call.zone_low:.2f} to {call.zone_high:.2f}) and still rated a buy: adding is possible, same stop.")
    return None


def review_v5(db: Any, call: Any, cfg: dict[str, Any], now: datetime) -> str | None:
    """A V5 call against the newest V5 view of its stock and horizon (from the latest research brief after the call): Avoid or Review holding ends it (a red flag,
    a broken trend, a long-term red flag behind a trade); Watch adds a dated note and the call keeps its stop."""
    from app.models import InstrumentResearchBrief
    after = datetime.combine(call.called_on + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
    brief = db.scalar(select(InstrumentResearchBrief).where(InstrumentResearchBrief.instrument_id == call.instrument_id, InstrumentResearchBrief.created_at >= after)
                      .order_by(InstrumentResearchBrief.created_at.desc()).limit(1))
    hv = ((((brief.sections or {}).get("engine_v5") or {}).get("horizons") or {}).get(call.horizon) or {}) if brief is not None else {}
    decision = hv.get("decision")
    if not decision:
        return None
    on = brief.created_at.astimezone(ZoneInfo("Asia/Kolkata")).date()
    reason = str((hv.get("why") or [""])[0])[:160]
    if decision in ("avoid", "review_exit"):
        _note(call, on, "exit", f"Ended early on {on.strftime('%d %b')}: {reason}")
        _close_now(call, "exit_early", call.last_price_on or on, cfg, now)
        return str(call.status)
    if decision not in BUY:
        _note(call, on, "review", f"Our latest check ({on.strftime('%d %b')}) rates it {VERDICT_TEXT.get(decision, decision.replace('_', ' ').title())}: {reason} "
                                  "The call stands with its stop.")
    return None


def update(db: Any, user_id: Any, now: datetime | None = None, *, with_review: bool = False) -> dict[str, int]:
    """Follow every active call on the stored daily bars (and, nightly, review it against the newest verdict). Idempotent; never raises."""
    from app.models.stock_call import StockCall
    now = now or datetime.now(timezone.utc)
    out: dict[str, int] = defaultdict(int)
    try:
        cfg = load_settings(db)
        for call in list(db.scalars(select(StockCall).where(StockCall.user_id == user_id, StockCall.status.in_(ACTIVE)))):
            try:
                changed = apply_play(call, _frame(db, call.instrument_id, now), cfg[call.horizon], now)
                if with_review and call.status in ACTIVE:
                    changed = review(db, call, cfg_for(call.levels, call.horizon, cfg[call.horizon]), now) or changed
                if changed:
                    out[changed] += 1
            except Exception as exc:  # noqa: BLE001 - one call never stops the rest
                logger.warning("call_book_update_failed call=%s error_class=%s", call.id, type(exc).__name__)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("call_book_update_failed error_class=%s", type(exc).__name__)
    if out:
        logger.info("call_book_update %s", dict(out))
    return dict(out)


def refresh_candles(db: Any, user_id: Any, now: datetime | None = None) -> int:
    """The latest session's daily candle for every stock with an active call (their full research runs less often, the candle is needed every night)."""
    from app.models import Instrument
    from app.models.stock_call import StockCall
    from app.services import research_pipeline as rp
    got = 0
    try:
        ids = set(db.scalars(select(StockCall.instrument_id).where(StockCall.user_id == user_id, StockCall.status.in_(ACTIVE))))
    except Exception:  # noqa: BLE001
        db.rollback()
        return 0
    for iid in ids:
        inst = db.get(Instrument, iid)
        if inst is not None and rp.ensure_latest_daily_candle(db, inst, user_id, now=now).get("persisted") is not False:
            got += 1
    return got


def skip_research(db: Any, user_id: Any, now: datetime) -> set[Any]:
    """Stocks whose every horizon with an active call was researched within its refresh period: the nightly pass skips them (their candle is refreshed by the call book)."""
    from app.models import InstrumentResearchRun
    from app.models.stock_call import StockCall
    try:
        cfg = load_settings(db)
        active = list(db.scalars(select(StockCall).where(StockCall.user_id == user_id, StockCall.status.in_(ACTIVE))))
    except Exception:  # noqa: BLE001
        db.rollback()
        return set()
    if not active:
        return set()
    days = {c.instrument_id: max(int(cfg[c.horizon]["refresh_days"]), 1) for c in active}
    from sqlalchemy import func
    last = dict(db.execute(select(InstrumentResearchRun.instrument_id, func.max(InstrumentResearchRun.started_at)).where(
        InstrumentResearchRun.user_id == user_id, InstrumentResearchRun.instrument_id.in_(list(days)), InstrumentResearchRun.status.in_(("complete", "partial"))).group_by(
        InstrumentResearchRun.instrument_id)).all())
    out = set()
    for iid, d in days.items():
        ts = last.get(iid)
        if ts is not None and now - (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)) < timedelta(days=d):
            out.add(iid)
    return out


def nightly(db: Any, user_id: Any, now: datetime | None = None) -> dict[str, Any]:
    """After the nightly verdicts: rebuild the record from stored verdicts once, refresh active calls' candles, follow and review every active call."""
    now = now or datetime.now(timezone.utc)
    out: dict[str, Any] = {"history": backfill_from_verdicts(db, user_id, now)}
    out["candles"] = refresh_candles(db, user_id, now)
    out["changes"] = update(db, user_id, now, with_review=True)
    logger.info("call_book_nightly %s", out)
    return out


# ───────────── the record before locking existed: rebuilt once from the stored nightly verdicts ─────────────
def backfill_from_verdicts(db: Any, user_id: Any, now: datetime | None = None, *, lookback_days: int = 180) -> int:
    """Once per owner (no call rows yet): replay the stored buy verdicts as locked calls would have run (a new call only after the previous one ended and rested)."""
    from app.models.stock_call import StockCall
    from app.models.stock_verdict import StockVerdict
    now = now or datetime.now(timezone.utc)
    from app.config import settings
    if settings.verdict_engine == "v5":
        return 0                                                          # the old nightly verdicts are not V5's calls: no record is rebuilt from them
    try:
        if db.scalar(select(StockCall.id).where(StockCall.user_id == user_id).limit(1)) is not None:
            return 0
        rows = list(db.scalars(select(StockVerdict).where(StockVerdict.user_id == user_id, StockVerdict.verdict.in_(BUY),
                                                          StockVerdict.as_of >= now.date() - timedelta(days=lookback_days)).order_by(StockVerdict.as_of)))
    except Exception:  # noqa: BLE001
        db.rollback()
        return 0
    cfg = load_settings(db)
    by_key: dict[tuple[Any, str], list[Any]] = defaultdict(list)
    for r in rows:
        by_key[(r.instrument_id, r.horizon)].append(r)
    made = 0
    try:
        for (iid, h), nights in by_key.items():
            frame = _frame(db, iid, now)
            current = None
            for night in nights:
                if current is not None:
                    import pandas as pd
                    cut = None if frame is None else frame.loc[frame.index <= pd.Timestamp(night.as_of)]
                    apply_play(current, cut, cfg[h], now)
                    if current.status in ACTIVE or (current.cool_until is not None and current.cool_until > night.as_of):
                        continue
                lv = (night.reasons or {}).get("levels") or {}
                c = open_call(db, user_id, iid, h, lv, night.verdict, night.as_of, now, cfg[h], source="history")
                if c is not None:
                    c.called_at = datetime.combine(night.as_of, datetime.min.time(), tzinfo=timezone.utc)
                    current, made = c, made + 1
            if current is not None:
                apply_play(current, frame, cfg[h], now)
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("call_book_backfill_failed error_class=%s", type(exc).__name__)
        return 0
    if made:
        logger.info("call_book_backfill calls=%d", made)
    return made


# ───────────── what the page shows ─────────────
# A review note keeps its verdict and a plain reason; the figures and rules behind it stay private (owner, 15 Dec 2026: "thats our trade secret").
_NOTE_REASONS = (
    (re.compile(r"resistance.*no room", re.I | re.S), "the price is close to a resistance level"),
    (re.compile(r"first target.*only", re.I | re.S), "too little room to the first target"),
    (re.compile(r"stop.*wider than", re.I | re.S), "the stop would be too far away"),
    (re.compile(r"stop.*(inside one day|too close)", re.I | re.S), "the stop would be too close"),
    (re.compile(r"own history.*(stop|failed)", re.I | re.S), "similar moves in this stock more often failed"),
    (re.compile(r"stale or missing|not current", re.I | re.S), "its price data was not current"),
    (re.compile(r"long-term class|quality", re.I | re.S), "the business checks are not strong enough for a new buy"),
)
_ENDED = re.compile(r"^Ended early on ([^:]+):(.*)$", re.S)
_REVIEW = re.compile(r"^Our latest check \(([^)]*)\) rates it ([^:]+):(.*)$", re.S)


def public_note(text: str) -> str:
    """The note as the page shows it: verdict, date and a plain reason, with no thresholds, ratios or level names."""
    ended = _ENDED.match(text or "")
    if ended:
        reason = next((plain for rx, plain in _NOTE_REASONS if rx.search(ended.group(2))), None)
        if reason is None and not re.search(r"\d", ended.group(2)):
            reason = ended.group(2).strip().rstrip(".")
        return f"Ended early on {ended.group(1)}" + (f": {reason}." if reason else ".")
    m = _REVIEW.match(text or "")
    if not m:
        return text
    reason = next((plain for rx, plain in _NOTE_REASONS if rx.search(m.group(3))), None)
    return f"Our check of {m.group(1)} rates it {m.group(2).strip()} for a new entry" + (f": {reason}." if reason else ".") + " This call stays open with its stop."


_CALL_LEVEL_KEYS = ("entry_zone", "stop", "entry_status", "entry_label", "reference_close", "breakout_trigger", "event_gate")


def public_levels(levels: dict[str, Any] | None) -> dict[str, Any]:
    lv = levels or {}
    out = {k: lv[k] for k in _CALL_LEVEL_KEYS if k in lv}
    if isinstance(lv.get("targets"), list):
        out["targets"] = [{k: t[k] for k in ("label", "price") if k in t} for t in lv["targets"] if isinstance(t, dict)]
    if isinstance(lv.get("timing"), dict):
        out["timing"] = {k: v for k, v in lv["timing"].items() if k != "basis"}
    return out


def _call_dict(c: Any, inst: Any) -> dict[str, Any]:
    def f(d: Any) -> float | None:
        return None if d is None else float(d)
    return {"id": str(c.id), "instrument_id": str(c.instrument_id), "symbol": getattr(inst, "symbol", None), "name": getattr(inst, "display_name", None), "venue": getattr(inst, "venue", None),
            "horizon": c.horizon, "verdict": c.verdict, "called_on": c.called_on.isoformat(), "status": c.status, "status_text": STATUS_TEXT.get(c.status, c.status),
            "result": c.result or ("open" if c.status in ACTIVE else None), "entry": f(c.entry_price) if c.entry_price is not None else f(c.planned_entry),
            "planned_entry": f(c.planned_entry), "zone_low": f(c.zone_low), "zone_high": f(c.zone_high), "stop": f(c.stop),
            "stop_now": f(c.entry_price) if c.status == "book_profit" and c.entry_price is not None else f(c.stop),
            "target": f(c.target1), "target2": f(c.target2), "entry_by": c.entry_by.isoformat() if c.entry_by else None,
            "filled_on": c.filled_on.isoformat() if c.filled_on else None, "booked_on": c.booked_on.isoformat() if c.booked_on else None,
            "exit_on": c.exit_on.isoformat() if c.exit_on else None, "exit": f(c.exit_price), "now_price": f(c.last_price), "last_price_on": c.last_price_on.isoformat() if c.last_price_on else None, "return_pct": None if c.return_pct is None else round(float(c.return_pct), 2),
            "timing": {k: v for k, v in ((c.levels or {}).get("timing") or {}).items() if k != "basis"} or None, "notes": [{**n, "text": public_note(str(n.get("text", "")))} for n in list(c.notes or [])[-4:]],
            "levels": {k: v for k, v in (c.levels or {}).items() if k != "timing"} | ({"timing": {k: v for k, v in c.levels["timing"].items() if k != "basis"}} if isinstance((c.levels or {}).get("timing"), dict) else {})}


def _nifty_comparison(db: Any, calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare closed calls with stored NIFTY 50 closes on the same entry/exit sessions."""
    eligible = [c for c in calls if c.get("result") in ("right", "wrong") and c.get("filled_on") and c.get("exit_on") and c.get("return_pct") is not None]
    method = "Closed calls only; exact fill and exit sessions, NIFTY 50 price-index close-to-close (no dividends), arithmetic mean per call; call costs excluded. Dhan closes take precedence over Yahoo on matching dates."
    result: dict[str, Any] = {"status": "unavailable", "label": "NIFTY 50", "matched_calls": 0, "eligible_calls": len(eligible),
                              "mean_call_return_pct": None, "mean_benchmark_return_pct": None, "mean_excess_pct_points": None,
                              "method": method, "reason": "NIFTY comparison unavailable: no stored NIFTY 50 index bars."}
    if not eligible:
        result.update(status="available", reason="No closed, filled calls are available for comparison.")
        return result
    try:
        from app.models import Instrument, MarketBar
        index_id = db.scalar(select(Instrument.id).where(Instrument.symbol == "^NSEI", Instrument.asset_class == "index"))
        if index_id is None:
            return result
        rows = db.execute(select(MarketBar.timestamp, MarketBar.close, MarketBar.source).where(
            MarketBar.instrument_id == index_id, MarketBar.interval == "1d", MarketBar.is_synthetic.is_(False),
            MarketBar.source.in_(("dhan", "yfinance")))).all()
        from datetime import timezone
        ist = ZoneInfo("Asia/Kolkata")
        closes: dict[date, tuple[int, Decimal]] = {}
        for timestamp, close, source in rows:
            if close is None:
                continue
            ts = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
            day = ts.astimezone(ist).date()
            priority = 2 if source == "dhan" else 1
            if day not in closes or priority > closes[day][0]:
                closes[day] = (priority, Decimal(str(close)))
        call_returns: list[Decimal] = []
        benchmark_returns: list[Decimal] = []
        for call in eligible:
            start = date.fromisoformat(call["filled_on"])
            end = date.fromisoformat(call["exit_on"])
            if start not in closes or end not in closes or closes[start][1] <= 0:
                continue
            call_returns.append(Decimal(str(call["return_pct"])))
            benchmark_returns.append((closes[end][1] / closes[start][1] - Decimal("1")) * Decimal("100"))
        if not call_returns:
            result["reason"] = "NIFTY comparison unavailable: stored index closes do not cover the exact fill and exit dates."
            return result
        count = Decimal(len(call_returns))
        mean_call = (sum(call_returns, Decimal("0")) / count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        mean_benchmark = (sum(benchmark_returns, Decimal("0")) / count).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        result.update(status="available", matched_calls=len(call_returns), mean_call_return_pct=float(mean_call),
                      mean_benchmark_return_pct=float(mean_benchmark), mean_excess_pct_points=float((mean_call - mean_benchmark).quantize(Decimal("0.01"))), reason=None)
        return result
    except Exception as exc:  # noqa: BLE001 - the report must remain available if benchmark bars are unavailable
        db.rollback()
        logger.warning("call_book_benchmark_failed error_class=%s", type(exc).__name__)
        result["reason"] = "NIFTY comparison unavailable: stored benchmark data could not be read."
        return result


def payload(db: Any, user_id: Any, now: datetime | None = None, *, lookback_days: int = 365) -> dict[str, Any]:
    """Every call of the last year, newest first, with a per-horizon record. Read-only."""
    from app.models import Instrument
    from app.models.stock_call import StockCall
    now = now or datetime.now(timezone.utc)
    try:
        calls = list(db.scalars(select(StockCall).where(StockCall.user_id == user_id, StockCall.called_on >= now.date() - timedelta(days=lookback_days))
                                .order_by(StockCall.called_on.desc())))
    except Exception:  # noqa: BLE001 - not migrated yet
        db.rollback()
        return {"calls": [], "summary": None}
    ids = list({c.instrument_id for c in calls})
    inst = {i.id: i for i in db.scalars(select(Instrument).where(Instrument.id.in_(ids)))} if ids else {}
    cfg = load_settings(db)
    out = [_call_dict(c, inst.get(c.instrument_id)) | {"part_book": bool(cfg[c.horizon].get("part_book")) and c.target2 is not None} for c in calls]
    per: dict[str, dict[str, Any]] = {}
    for h in HORIZONS:
        mine = [c for c in out if c["horizon"] == h]
        done = [c for c in mine if c["result"] in ("right", "wrong")]
        right = sum(1 for c in done if c["result"] == "right")
        rets = [c["return_pct"] for c in done if c["return_pct"] is not None]
        per[h] = {"calls": len(mine), "open": sum(1 for c in mine if c["status"] in ACTIVE), "closed": len(done), "right": right,
                  "hit_rate_pct": round(100 * right / len(done), 1) if done else None, "avg_return_pct": round(sum(rets) / len(rets), 2) if rets else None,
                  "no_trade": sum(1 for c in mine if c["result"] == "no_trade")}
    done_all = [c for c in out if c["result"] in ("right", "wrong")]
    right_all = sum(1 for c in done_all if c["result"] == "right")
    by_status: dict[str, int] = defaultdict(int)
    for c in out:
        by_status[c["status"]] += 1
    return {"calls": out, "benchmark": _nifty_comparison(db, out), "summary": {"calls": len(out), "open": sum(1 for c in out if c["status"] in ACTIVE), "resolved": len(done_all), "right": right_all,
                                      "hit_rate_pct": round(100 * right_all / len(done_all), 1) if done_all else None, "by_horizon": per, "by_status": dict(by_status),
                                      "rule": "Each buy call is locked when it is first shown: its entry band, stop and targets do not change. It is followed on the daily bars until "
                                              "its target, its stop, the end of its entry window or its time limit; a changed view is added as a dated note."},
            "disclaimer": "Decision support, not investment advice. Hypothetical results of past calls, never real portfolio P&L."}


def active_instrument_ids(db: Any, user_id: Any) -> set[Any]:
    from app.models.stock_call import StockCall
    try:
        return set(db.scalars(select(StockCall.instrument_id).where(StockCall.user_id == user_id, StockCall.status.in_(ACTIVE))))
    except Exception:  # noqa: BLE001 - not migrated yet
        db.rollback()
        return set()


def _inr(v: float | None) -> str:
    return "—" if v is None else f"{v:,.2f}"


def _row_buy_horizons(row: dict[str, Any]) -> dict[str, str]:
    verdicts = row.get("stock_verdicts") or {}
    engine = ((row.get("engine") or {}).get("horizons")) or {}
    out = {}
    for h, lv in (row.get("levels") or {}).items():
        if h in HORIZONS and isinstance(lv, dict):
            if h == "long_term" and is_v5(lv):
                continue                                                  # long-term V5 runs forward only (decision log), no locked call yet
            v = verdicts.get(h) or (engine.get(h) or {}).get("decision")
            if v in BUY:
                out[h] = v
    return out


def lock_rows(db: Any, user_id: Any, rows: list[dict[str, Any]], now: datetime | None = None, *, open_new: bool = True) -> dict[str, Any]:
    """The Daily report's rows after the nightly verdicts: open a locked call for every horizon newly shown as a buy, then let each active call decide its stock's card
    (frozen levels; Wait for entry, or In trade), and rest a stock whose call on that horizon closed recently. Returns the Our calls payload."""
    now = now or datetime.now(timezone.utc)
    cfg = load_settings(db)
    if open_new:
        backfill_from_verdicts(db, user_id, now)                         # once, before the first call is opened: the record of the calls the page already showed
    last = _LAST_UPDATE.get(str(user_id))
    if last is None or now - last >= UPDATE_EVERY or now < last:
        _LAST_UPDATE[str(user_id)] = now
        update(db, user_id, now)
    if open_new:
        opened = 0
        try:
            from uuid import UUID
            for row in rows:
                if row.get("bucket") not in ("buy", "setup_waiting") or row.get("stale") or row.get("stale_close") or not row.get("last_close_date"):
                    continue
                for h, verdict in _row_buy_horizons(row).items():
                    if open_call(db, user_id, UUID(str(row["instrument_id"])), h, row["levels"][h], verdict, date.fromisoformat(row["last_close_date"]), now, cfg[h]) is not None:
                        opened += 1
            db.commit()
            if opened:
                logger.info("call_book_opened count=%d", opened)
        except Exception as exc:  # noqa: BLE001 - the report is built either way
            db.rollback()
            logger.warning("call_book_open_failed error_class=%s", type(exc).__name__)
    book = payload(db, user_id, now)
    active: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in book["calls"]:
        if c["status"] in ACTIVE:
            active[c["instrument_id"]].append(c)
    resting: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    today = now.date()
    try:
        from app.models.stock_call import StockCall
        for sc in db.scalars(select(StockCall).where(StockCall.user_id == user_id, StockCall.cool_until > today, StockCall.status.in_(CLOSED))):
            resting[str(sc.instrument_id)][sc.horizon] = {"until": sc.cool_until, "status_text": STATUS_TEXT.get(sc.status, sc.status), "exit_on": sc.exit_on}
    except Exception:  # noqa: BLE001
        db.rollback()
    for row in rows:
        iid = str(row.get("instrument_id"))
        calls = sorted(active.get(iid, []), key=lambda c: HORIZONS.index(c["horizon"]))
        row["calls"] = calls
        if calls:
            row["locked"], row["stale"] = True, False                     # the call's levels are fixed and its candle is kept current every night
            row["levels"] = {**(row.get("levels") or {}), **{c["horizon"]: {**(c["levels"] or {}), "status": "available", "locked": True} for c in calls}}
            row["call_notes"] = [{**n, "horizon": c["horizon"]} for c in calls for n in c["notes"]]
            newest = max((c for c in calls if c.get("now_price") is not None and c.get("last_price_on")), key=lambda c: c["last_price_on"], default=None)
            if newest is not None and (not row.get("last_close_date") or newest["last_price_on"] >= str(row["last_close_date"])):
                row["last_close"], row["last_close_date"] = str(newest["now_price"]), newest["last_price_on"]    # one last close per card: the call's candle is refreshed nightly, research less often
            for h in row["levels"]:
                if isinstance(row["levels"][h], dict) and row.get("last_close") is not None:
                    row["levels"][h] = {**row["levels"][h], "reference_close": row["last_close"]}
            trading = [c for c in calls if c["status"] in ("open", "book_profit")]
            first = trading[0] if trading else calls[0]
            name = first["horizon"].replace("_", "-")
            if trading and not row.get("held"):
                booked = " First target reached: part booked, stop now at the entry price." if first["status"] == "book_profit" else ""
                row["bucket"], row["action"] = "in_trade", (f"In trade: our {name} call of {date.fromisoformat(first['called_on']).strftime('%d %b')} filled at {_inr(first['entry'])}; "
                                                          f"stop {_inr(first['stop_now'])}, target {_inr(first['target2'] if first['status'] == 'book_profit' and first['target2'] else first['target'])}.{booked}")
            elif not trading and row.get("bucket") not in ("buy", "setup_waiting", "hold"):
                row["bucket"], row["action"] = "setup_waiting", (f"Waiting for entry: our {name} call of {date.fromisoformat(first['called_on']).strftime('%d %b')} stands until "
                                                               f"{date.fromisoformat(first['entry_by']).strftime('%d %b')} (entry band {_inr(first['zone_low'])} to {_inr(first['zone_high'])}, stop {_inr(first['stop'])}).")
            continue
        rest = resting.get(iid) or {}
        if rest and row.get("bucket") in ("buy", "setup_waiting"):
            buys = _row_buy_horizons(row)
            row["levels"] = {h: lv for h, lv in (row.get("levels") or {}).items() if h not in rest}
            if buys and all(h in rest for h in buys):
                h = min(buys, key=HORIZONS.index)
                r = rest[h]
                row["bucket"], row["action"] = ("hold", "In your portfolio: keep holding.") if row.get("held") else (
                    "no_new_entry", f"Resting: our last {h.replace('_', '-')} call ended ({r['status_text']}"
                                    + (f" on {r['exit_on'].strftime('%d %b')}" if r["exit_on"] else "") + f"); no new call before {r['until'].strftime('%d %b')}.")
    return book
