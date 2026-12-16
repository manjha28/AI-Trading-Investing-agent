"""Our calls (owner ask, 15 Dec 2026): every stock the nightly stock verdict called a buy (buy now / buy on trigger) stays marked on the Daily report and is followed on the
stored daily bars, so anyone can see whether the call is going right: waiting for entry, in the trade, target hit, stop hit, or time up. Nothing new is stored; the calls are read
from ``stock_verdicts`` (each row written on its own night, so the record is point-in-time) and played with ``simulate_card``, THE definition of a card trade.

A call is one stock-horizon EPISODE (a run of buy nights with gaps of at most 5 sessions, as in the forward record). The call is "buy when it comes into the band", renewed each
night, so the first night whose card fills gives the trade; until one fills the call waits on the newest night's levels.

``expected_timing`` gives each target and stop an expected time to be hit, from the stock's own history: how many sessions moves of the same size (measured in ATR, so it
scales with how much the stock moves) took over the last two years, and how often the target came before the stop. An estimate, never a promise.
Decision support, not investment advice; hypothetical, never real P&L."""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select

from app.services.technical_backtest import simulate_card

logger = logging.getLogger(__name__)
BUY = ("buy_now", "buy_on_trigger")
LOOKBACK_DAYS = 180                                   # calls made in the last six months are listed
EPISODE_GAP_DAYS = 7                                  # 5 sessions: a buy again after a longer break is a new call
HOLD = {"swing": 15, "positional": 60, "long_term": 250}   # sessions a call is followed after the entry fills (long-term: about a year)
TIMING_HISTORY = 500                                  # bars of the stock's own history the timing estimate learns from (about two years)
TIMING_MIN_SAMPLE = 60
STATUS_TEXT = {"waiting": "Waiting for entry", "open": "In the trade", "t1": "Target hit", "stop": "Stop hit", "time": "Time up", "missed": "Entry not reached", "invalid": "Cancelled, opened below the stop",
               "no_levels": "No levels stored"}
RESULT_OF = {"t1": "right", "stop": "wrong", "open": "open", "waiting": "open"}


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _sessions_after(start: date, n: int) -> date:
    """The date ``n`` NSE sessions after ``start`` (weekends and listed holidays skipped)."""
    from app.config import NSE_NON_TRADING_DATES
    d, left = start, max(int(n), 0)
    while left:
        d += timedelta(days=1)
        if d.weekday() < 5 and d not in NSE_NON_TRADING_DATES:
            left -= 1
    return d


def expected_timing(frame: pd.DataFrame | None, entry: float, stop: float, target: float, hold: int, *, start: date | None = None) -> dict[str, Any] | None:
    """How long the target and the stop are expected to take, from this stock's own last ``TIMING_HISTORY`` bars. Distances are measured in ATR at each past day, so a quiet
    and a busy period are compared fairly. The stop is checked before the target on every bar (as ``simulate_card`` does). None when the history is too short."""
    from app.services import technical_engine as te
    if frame is None or entry <= stop or target <= entry or hold < 1:
        return None
    f = frame.iloc[-(TIMING_HISTORY + hold + 15):]
    if len(f) < TIMING_MIN_SAMPLE + hold + 15:
        return None
    atr = te.atr(f, 14).to_numpy()
    a_now = atr[-1]
    if not a_now or a_now != a_now or a_now <= 0:
        return None
    k_up, k_dn = (target - entry) / a_now, (entry - stop) / a_now
    close, high, low = f["close"].to_numpy(), f["high"].to_numpy(), f["low"].to_numpy()
    n = len(f)
    starts = np.arange(14, n - hold)                  # every past day with a full window after it
    starts = starts[~np.isnan(atr[starts])]
    if len(starts) < TIMING_MIN_SAMPLE:
        return None
    hw = np.lib.stride_tricks.sliding_window_view(high[1:], hold)[starts]       # bars i+1 .. i+hold
    lw = np.lib.stride_tricks.sliding_window_view(low[1:], hold)[starts]
    up = (close[starts] + k_up * atr[starts])[:, None]
    dn = (close[starts] - k_dn * atr[starts])[:, None]
    hit_dn, hit_up = lw <= dn, hw >= up
    first_dn = np.where(hit_dn.any(axis=1), hit_dn.argmax(axis=1), hold)
    first_up = np.where(hit_up.any(axis=1), hit_up.argmax(axis=1), hold)
    stop_first = (first_dn < hold) & (first_dn <= first_up)
    target_first = (first_up < hold) & ~stop_first
    total = len(starts)
    start = start or frame.index[-1].date()

    def part(mask: np.ndarray, first: np.ndarray) -> dict[str, Any]:
        k = int(mask.sum())
        if not k:
            return {"chance_pct": 0.0, "sessions": None, "by": None, "range": None}
        s = first[mask] + 1
        med = int(np.median(s))
        return {"chance_pct": round(100 * k / total, 1), "sessions": med, "by": _sessions_after(start, med).isoformat(),
                "range": [int(np.percentile(s, 25)), int(np.percentile(s, 75))]}
    return {"target": part(target_first, first_up), "stop": part(stop_first, first_dn), "neither_pct": round(100 * float((~stop_first & ~target_first).sum()) / total, 1),
            "window_sessions": hold, "sample": total, "from": start.isoformat(),
            "basis": f"From this stock's own last {total} sessions: how long moves of the same size (in ATR) took, and how often the target came before the stop within {hold} sessions."}


_INTERNAL_TIMING = ("chance_pct", "neither_pct", "sample", "basis")


def strip_odds(obj: Any) -> Any:
    """The odds behind a call are internal (owner, 16 Dec 2026: trade secret): every ``timing`` dict leaves the server with only the expected sessions and dates."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "timing" and isinstance(v, dict) and ("target" in v or "stop" in v):
                out[k] = {kk: ({x: y for x, y in vv.items() if x not in _INTERNAL_TIMING} if isinstance(vv, dict) else vv)
                          for kk, vv in v.items() if kk not in _INTERNAL_TIMING}
            else:
                out[k] = strip_odds(v)
        return out
    if isinstance(obj, list):
        return [strip_odds(v) for v in obj]
    return obj


def timing_for_levels(frame: pd.DataFrame | None, levels: dict[str, Any] | None, horizon: str, *, start: date | None = None) -> dict[str, Any] | None:
    """``expected_timing`` for a verdict's levels (planned entry, stop, first target); None when any is missing."""
    lv = levels or {}
    entry, stop = _f(lv.get("planned_entry")), _f(lv.get("stop"))
    t1 = _f(((lv.get("targets") or [{}])[0] or {}).get("price"))
    if entry is None or stop is None or t1 is None:
        return None
    try:
        return expected_timing(frame, entry, stop, t1, HOLD.get(horizon, 60), start=start)
    except Exception as exc:  # noqa: BLE001 - an estimate is never worth a failed verdict
        logger.warning("expected_timing_failed error_class=%s", type(exc).__name__)
        return None


def _episodes(rows: list[Any]) -> list[list[Any]]:
    """Rows of one stock-horizon (oldest first) -> runs of buy nights; a gap of more than ``EPISODE_GAP_DAYS`` starts a new call."""
    out: list[list[Any]] = []
    for r in rows:
        if out and (r.as_of - out[-1][-1].as_of).days <= EPISODE_GAP_DAYS:
            out[-1].append(r)
        else:
            out.append([r])
    return out


def _levels(row: Any) -> tuple[dict[str, Any], float, float, float] | None:
    lv = (row.reasons or {}).get("levels") or {}
    planned, stop = _f(lv.get("planned_entry")), _f(lv.get("stop"))
    t1 = _f(((lv.get("targets") or [{}])[0] or {}).get("price"))
    if planned is None or stop is None or t1 is None:
        return None
    return lv, planned, stop, t1


def follow(nights: list[Any], frame: pd.DataFrame | None, horizon: str, today: date, last_session: date) -> dict[str, Any]:
    """One call (its buy nights, oldest first) played on the completed bars after each night. The first night whose card fills is the trade."""
    hold = HOLD.get(horizon, 60)
    first, last = nights[0], nights[-1]
    active = (last_session - last.as_of).days <= EPISODE_GAP_DAYS
    base: dict[str, Any] = {"called_on": first.as_of.isoformat(), "last_buy_on": last.as_of.isoformat(), "nights": len(nights), "verdict": first.verdict, "active": active}
    playable: list[tuple[Any, tuple[dict[str, Any], float, float, float]]] = []
    for night in nights:
        got = _levels(night)
        if got is not None:
            playable.append((night, got))
    if not playable:
        return {**base, "status": "no_levels"}
    if frame is None or not len(frame):
        n, (lv, planned, stop, t1) = playable[-1]
        return {**base, "status": "waiting" if active else "missed", "entry": planned, "stop": stop, "target": t1, "levels_from": n.as_of.isoformat()}
    for n, (lv, planned, stop, t1) in playable:
        after = frame.loc[frame.index > pd.Timestamp(n.as_of)]
        if not len(after):
            continue
        r = simulate_card(lv.get("entry_status") or "WAIT_FOR_ENTRY", planned, stop, t1, after["open"].to_numpy(), after["high"].to_numpy(), after["low"].to_numpy(), after["close"].to_numpy(), hold)
        if r["outcome"] in ("unfilled",) or (r["outcome"] == "pending" and "entry" not in r):
            continue                                  # this night's card never filled: the next night's renewed card may
        if r["outcome"] == "invalid":
            return {**base, "status": "invalid", "entry": r.get("entry"), "stop": stop, "target": t1, "levels_from": n.as_of.isoformat()}
        entry = float(r["entry"])
        risk = entry - stop
        fill_day = after.index[r["k_in"]].date()
        out = {**base, "status": "open" if r["outcome"] == "pending" else r["outcome"], "entry": round(entry, 2), "stop": stop, "target": t1, "levels_from": n.as_of.isoformat(),
               "filled_on": fill_day.isoformat(), "window_sessions": hold}
        if r["outcome"] == "pending":
            px = float(after["close"].iloc[-1])
            out.update(sessions=len(after) - r["k_in"], now_price=round(px, 2), return_pct=round(100 * (px / entry - 1), 2), r_now=round((px - entry) / risk, 2) if risk > 0 else None,
                       time_up_by=_sessions_after(fill_day, hold).isoformat())
        else:
            px = float(r["exit"])
            out.update(sessions=r["k_out"] - r["k_in"] + 1, exit=round(px, 2), exit_on=after.index[r["k_out"]].date().isoformat(), return_pct=round(100 * (px / entry - 1), 2),
                       r=round((px - entry) / risk, 2) if risk > 0 else None)
        return out
    n, (lv, planned, stop, t1) = playable[-1]
    return {**base, "status": "waiting" if active else "missed", "entry": planned, "stop": stop, "target": t1, "levels_from": n.as_of.isoformat(),
            "entry_zone": lv.get("entry_zone")}


def build(db: Any, user_id: Any, now: datetime | None = None, *, latest_verdicts: dict[Any, dict[str, str]] | None = None) -> dict[str, Any]:
    """Every buy call of the last ``LOOKBACK_DAYS`` -> {"calls": [...newest first], "summary": {...}}. ``latest_verdicts`` (instrument -> horizon -> verdict) adds today's verdict."""
    from app.models import Instrument
    from app.models.stock_verdict import StockVerdict
    from app.services import gates_v2, research_pipeline as rp
    from app.services.research_report import last_completed_session
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(timezone.utc).date()
    last_session = last_completed_session(now)
    rows = list(db.scalars(select(StockVerdict).where(StockVerdict.user_id == user_id, StockVerdict.verdict.in_(BUY), StockVerdict.as_of >= today - timedelta(days=LOOKBACK_DAYS))
                           .order_by(StockVerdict.instrument_id, StockVerdict.horizon, StockVerdict.as_of)))
    by_key: dict[tuple[Any, str], list[Any]] = defaultdict(list)
    for r in rows:
        by_key[(r.instrument_id, r.horizon)].append(r)
    ids = list({k[0] for k in by_key})
    inst = {i.id: i for i in db.scalars(select(Instrument).where(Instrument.id.in_(ids)))} if ids else {}
    calls: list[dict[str, Any]] = []
    frames: dict[Any, pd.DataFrame | None] = {}
    for (iid, horizon), nights in by_key.items():
        if iid not in frames:
            try:
                f = rp._daily_frame(db, iid, None, limit=TIMING_HISTORY + 400)
                frames[iid] = None if f is None else gates_v2.drop_forming_bar(f, now)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.warning("call_tracker_frame_failed error_class=%s", type(exc).__name__)
                frames[iid] = None
        frame = frames[iid]
        i = inst.get(iid)
        for ep in _episodes(nights):
            try:
                c = follow(ep, frame, horizon, today, last_session)
            except Exception as exc:  # noqa: BLE001
                logger.warning("call_tracker_follow_failed error_class=%s", type(exc).__name__)
                continue
            lv = ((next((n for n in ep if n.as_of.isoformat() == c.get("levels_from")), ep[-1]).reasons or {}).get("levels") or {})
            timing = lv.get("timing")
            if timing is None and frame is not None and c.get("levels_from"):
                cut = frame.loc[frame.index <= pd.Timestamp(c["levels_from"])]
                timing = timing_for_levels(cut, lv, horizon, start=date.fromisoformat(c.get("filled_on") or c["levels_from"]))
            if isinstance(timing, dict):
                timing = {k: v for k, v in timing.items() if k != "basis"}     # the same sentence on every call: the list's rule line says it once
            c.update(instrument_id=str(iid), symbol=i.symbol if i else None, name=i.display_name if i else None, venue=i.venue if i else None, horizon=horizon,
                     status_text=STATUS_TEXT.get(c["status"], c["status"]), result=RESULT_OF.get(c["status"]) or ("right" if c["status"] == "time" and (c.get("return_pct") or 0) > 0
                                                                                                          else "wrong" if c["status"] == "time" else "no_trade"),
                     timing=timing, today_verdict=((latest_verdicts or {}).get(iid) or {}).get(horizon))
            calls.append(c)
    calls.sort(key=lambda c: (c["called_on"], c.get("symbol") or ""), reverse=True)
    done = [c for c in calls if c["result"] in ("right", "wrong")]
    right = sum(1 for c in done if c["result"] == "right")
    by_status: dict[str, int] = defaultdict(int)
    for c in calls:
        by_status[c["status"]] += 1
    return {"calls": calls, "summary": {"calls": len(calls), "by_status": dict(by_status), "resolved": len(done), "right": right, "hit_rate_pct": round(100 * right / len(done), 1) if done else None,
                                        "lookback_days": LOOKBACK_DAYS, "hold_sessions": HOLD,
                                        "rule": "Every buy now or buy on trigger call of the last six months, followed on the daily bars after it: the first night whose entry filled is the trade; "
                                                "the stop is checked before the target each day; a trade still open after its window is closed at that day's close (time up)."},
            "disclaimer": "Decision support, not investment advice. Hypothetical results of past calls, never real portfolio P&L."}


def open_by_instrument(tracked: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """instrument_id -> its calls that are still open (waiting for entry or in the trade), for the mark on each report row."""
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in tracked.get("calls") or []:
        if c["status"] in ("waiting", "open"):
            out[c["instrument_id"]].append({k: c.get(k) for k in ("horizon", "status", "status_text", "called_on", "entry", "stop", "target", "return_pct", "timing")})
    return dict(out)
