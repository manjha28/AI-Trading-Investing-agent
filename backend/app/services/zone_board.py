"""Order-block zone board: intraday supply/demand zones for the tracked NSE equities, computed deterministically in Python from stored Dhan 1-minute bars.

Inputs are stored, non-synthetic 1-minute bars only. 5-minute candles are built with ``timeframes.aggregate`` (completed candles only, session-anchored), bars are checked with
``bar_quality.clean_and_validate``, and staleness comes from ``intraday_runner.freshness_view`` (the one implementation). Nothing here fetches data and a model never emits a price or level.

Zone rule (fixed in ``ZoneConfig`` and returned with every zone so the screen can show its derivation):
  impulse   a 5-minute candle in the zone's direction whose range is at least ``impulse_atr`` x ATR(``atr_len``) of the candles before it and whose CLOSE is beyond the prior
            ``break_bars`` candles' high (bullish) or low (bearish). A run of consecutive impulse candles counts once, at its first candle.
  zone      the body of the last opposite-coloured candle within ``back_bars`` candles before the impulse.
  status    fresh: no later candle has traded into the zone. tested: a later candle traded into it but no CLOSE went through it. mitigated: a later close went through the far edge.
A zone is context, not an entry or an order: no stop, target or entry is produced, and no hit rate is claimed. Volume at price is built from the 1-minute bars by spreading each minute's volume
over the price bins between its low and high (an approximation: tick volume is not stored) and splitting it up/down by the minute's close against its open.
Hypothetical, never real P&L. Decision support, not investment advice.
"""
from __future__ import annotations

import json
import logging
import threading
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sqlalchemy import Float, cast, func, select
from sqlalchemy.orm import Session

from app.models import ComputedBoard, Instrument, InstrumentSnapshot, MarketBar
from app.services import transaction_costs
from app.services.bar_quality import DEFAULT_REFUSE_MISSING_PCT, clean_and_validate
from app.services.intraday_runner import freshness_view
from app.services.timeframes import EQUITY_IN, aggregate
from app.services.trading_calendar import TRADING, UNKNOWN, classify_day

IST = ZoneInfo("Asia/Kolkata")
logger = logging.getLogger(__name__)
DISCLAIMER = "Decision support, not investment advice. Zones are context, not signals or orders; hypothetical, never real portfolio P&L."
CACHE_SECONDS = 90
READ_CHECK_SECONDS = 5            # the web process looks for a newer stored board this often (one small query); the worker rebuilds it every minute in session
SESSION_SLOTS = 375                      # 09:15 .. 15:29 one-minute candles (the Flow replay); zones and cards still use 5-minute candles


@dataclass(frozen=True)
class ZoneConfig:
    impulse_atr: float = 1.8             # impulse range as a multiple of ATR
    atr_len: int = 14
    break_bars: int = 5                  # the close must be beyond the prior N candles' high / low
    back_bars: int = 5                   # the zone candle is searched this far before the impulse
    vol_x: float = 1.5                   # check: impulse volume vs its 20-candle average
    bins: int = 26                       # volume-at-price bins over the session range
    min_candles: int = 12                # fewer completed 5-minute candles than this: too early to judge
    thin_zero_share: float = 0.20        # more zero-volume 5-minute candles than this: volume is not reliable, the stock is hidden
    stale_minutes: int = 10              # live session: last 1-minute bar older than this is stale
    max_distance_pct: float = 3.0        # a zone further than this from the last close is not listed
    level_gap: float = 0.0025            # support / resistance levels closer than this are merged
    top_n: int = 20
    min_zone_width_atr: float = 0.25     # a zone narrower than this many ATRs (and below min_zone_width_pct) is below trading costs
    min_zone_width_pct: float = 0.15     # percent of price; the wider of the two floors (ATR-based, percent-based) applies
    min_tradeable_price: float = 50.0    # below this, tick size and costs dominate
    min_adtv_crore: float = 10.0         # 20-session average daily turnover, INR crore; below this, exit risk is too high
    opening_tick_bars: int = 5           # only the first N one-minute bars of a session are checked for a bad opening tick
    opening_tick_atr_mult: float = 3.0   # a high/low this many 1-minute ATR(14)s away from BOTH the bar's open and close is clipped to the body
    between_zones_atr: float = 1.0       # a stock with both a bullish AND a bearish zone within this many ATRs of price is "between zones", not a pick


CFG = ZoneConfig()


def px(x: float | None) -> str | None:
    """A price for display or storage: Decimal built from a string (never Decimal(float)), two places."""
    if x is None or not np.isfinite(x):
        return None
    return str(Decimal(str(round(float(x), 4))).quantize(Decimal("0.01")))


def pct(x: float | None, places: int = 2) -> float | None:
    return None if x is None or not np.isfinite(x) else round(float(x), places)


# --------------------------------------------------------------------------- pure computation


def true_range(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:
    prev = np.concatenate(([c[0]], c[:-1]))
    return np.maximum.reduce([h - l, np.abs(h - prev), np.abs(l - prev)])


def atr_before(tr: np.ndarray, i: int, n: int) -> float:
    """Mean true range of the up-to-n candles BEFORE candle i (candle i itself is the impulse being measured)."""
    seg = tr[max(1, i - n):i]
    return float(seg.mean()) if len(seg) else 0.0


def clip_opening_tick_wicks(frame1: pd.DataFrame, symbol: str, cfg: ZoneConfig = CFG) -> pd.DataFrame:
    """A bad print on one of the first few 1-minute bars of a session (seen: a wick far below the day's actual range, e.g. a
    fat-finger or feed glitch) squashes the whole session's chart and skews the from-open %. Only the first
    ``opening_tick_bars`` 1-minute bars of EACH session are checked; a bar's high/low is clipped to its own body (open/close)
    when it sits more than ``opening_tick_atr_mult`` x the 1-minute ATR(14) away from BOTH the open and the close. Every clip
    is logged with the exact before/after values; nothing here is silently dropped."""
    if frame1.empty:
        return frame1
    out = frame1.copy().reset_index(drop=True)
    day = out["time"].dt.tz_convert(IST).dt.date
    h, l = out["high"].to_numpy(dtype=float), out["low"].to_numpy(dtype=float)
    o, c = out["open"].to_numpy(dtype=float), out["close"].to_numpy(dtype=float)
    tr = true_range(h, l, c)
    for d in day.unique():
        idx = np.flatnonzero((day == d).to_numpy())[:cfg.opening_tick_bars]
        for i in idx:
            atr = atr_before(tr, i, 14)
            if atr <= 0:
                continue
            body_hi, body_lo = max(o[i], c[i]), min(o[i], c[i])
            if h[i] - body_hi > cfg.opening_tick_atr_mult * atr:
                logger.info("opening_tick_clip symbol=%s time=%s high %.2f -> %.2f (body top, %.1fx ATR14)",
                            symbol, out["time"].iloc[i], h[i], body_hi, (h[i] - body_hi) / atr)
                out.loc[i, "high"] = body_hi
            if body_lo - l[i] > cfg.opening_tick_atr_mult * atr:
                logger.info("opening_tick_clip symbol=%s time=%s low %.2f -> %.2f (body bottom, %.1fx ATR14)",
                            symbol, out["time"].iloc[i], l[i], body_lo, (body_lo - l[i]) / atr)
                out.loc[i, "low"] = body_lo
    return out


def find_zones(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, v: np.ndarray, direction: int, start: int, cfg: ZoneConfig = CFG) -> list[dict[str, Any]]:
    """Every zone of one direction (+1 bullish / -1 bearish) whose impulse is at candle ``start`` or later. Earlier candles only warm up ATR and the prior-extreme window."""
    tr, up, zones, prev_imp = true_range(h, l, c), direction > 0, [], False
    for i in range(max(start, cfg.break_bars + 1), len(c)):
        a = atr_before(tr, i, cfg.atr_len)
        coloured = c[i] > o[i] if up else c[i] < o[i]
        prior = h[i - cfg.break_bars:i].max() if up else l[i - cfg.break_bars:i].min()
        broke = c[i] > prior if up else c[i] < prior
        rng = float(h[i] - l[i])
        imp = bool(coloured and broke and a > 0 and rng >= cfg.impulse_atr * a)
        if imp and not prev_imp:
            vols = v[max(0, i - 20):i]
            avg_v = float(vols.mean()) if len(vols) else 0.0
            for k in range(i - 1, max(-1, i - 1 - cfg.back_bars), -1):
                if (c[k] < o[k]) if up else (c[k] > o[k]):
                    lo, hi = float(min(o[k], c[k])), float(max(o[k], c[k]))
                    status, touch = "fresh", None
                    for m in range(i + 1, len(c)):
                        if up:
                            if c[m] < lo:
                                status, touch = "mitigated", m
                                break
                            if l[m] <= hi:
                                status = "tested"
                        else:
                            if c[m] > hi:
                                status, touch = "mitigated", m
                                break
                            if h[m] >= lo:
                                status = "tested"
                    zones.append({"direction": direction, "impulse": i, "bar": k, "lo": lo, "hi": hi, "status": status, "touch": touch, "atr": a, "range": rng,
                                  "break_level": float(prior), "vol_x": (float(v[i]) / avg_v) if avg_v > 0 else None})
                    break
        prev_imp = imp
    return zones


def swing_levels(h: np.ndarray, l: np.ndarray, last: float, cfg: ZoneConfig = CFG) -> dict[str, list[dict[str, Any]]]:
    """Support and resistance from confirmed swing points (two candles each side) plus the session high and low; nearest two each side of the last close, merged when within ``level_gap``."""
    hi = [(float(h[i]), "swing high") for i in range(2, len(h) - 2) if h[i] > h[i - 1] and h[i] > h[i - 2] and h[i] >= h[i + 1] and h[i] >= h[i + 2]]
    lo = [(float(l[i]), "swing low") for i in range(2, len(l) - 2) if l[i] < l[i - 1] and l[i] < l[i - 2] and l[i] <= l[i + 1] and l[i] <= l[i + 2]]
    hi.append((float(h.max()), "session high"))
    lo.append((float(l.min()), "session low"))

    def pick(items: list[tuple[float, str]], above: bool) -> list[dict[str, Any]]:
        ok = sorted([x for x in items if (x[0] > last * 1.0005 if above else x[0] < last * 0.9995)], key=lambda x: x[0] if above else -x[0])
        out: list[tuple[float, str]] = []
        for p, kind in ok:
            if not out or abs(p - out[-1][0]) / p > cfg.level_gap:
                out.append((p, kind))
        return [{"price": px(p), "kind": kind} for p, kind in out[:2]]
    return {"resistance": pick(hi, True), "support": pick(lo, False)}


def vwap_series(h: np.ndarray, l: np.ndarray, c: np.ndarray, v: np.ndarray) -> list[float | None]:
    cum_v = np.cumsum(v)
    cum_pv = np.cumsum((h + l + c) / 3 * v)
    return [float(pv / cv) if cv > 0 else None for pv, cv in zip(cum_pv, cum_v)]


def volume_nodes(total: np.ndarray) -> tuple[list[int], list[int]]:
    """High and low volume nodes as bin indices, on the profile smoothed 1-2-1: an HVN is a local peak at 60% or more of the
    biggest bin; an LVN is the quietest bin between two neighbouring HVNs when it holds at most half of the smaller of them."""
    if len(total) < 3:
        return [], []
    pad = np.concatenate(([total[0]], total, [total[-1]]))
    sm = pad[:-2] / 4 + total / 2 + pad[2:] / 4
    mx = float(sm.max())
    hvn = [i for i in range(1, len(sm) - 1) if sm[i] >= sm[i - 1] and sm[i] >= sm[i + 1] and sm[i] >= 0.6 * mx]
    lvn = []
    for a, b in zip(hvn, hvn[1:]):
        m = a + int(sm[a:b + 1].argmin())
        if sm[m] <= 0.5 * min(sm[a], sm[b]):
            lvn.append(m)
    return hvn, lvn


def volume_profile(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, v: np.ndarray, bins: int) -> dict[str, Any] | None:
    lo, hi = float(l.min()), float(h.max())
    if not (hi > lo) or v.sum() <= 0:
        return None
    step = (hi - lo) / bins
    up, down = np.zeros(bins), np.zeros(bins)
    for oo, hh, ll, cc, vv in zip(o, h, l, c, v):
        if vv <= 0:
            continue
        a, b = min(bins - 1, int((ll - lo) / step)), min(bins - 1, int((hh - lo) / step))
        share = vv / (b - a + 1)
        if cc > oo:
            up[a:b + 1] += share
        elif cc < oo:
            down[a:b + 1] += share
        else:
            up[a:b + 1] += share / 2
            down[a:b + 1] += share / 2
    poc = int((up + down).argmax())
    hvn, lvn = volume_nodes(up + down)
    return {"low": px(lo), "high": px(hi), "step": px(step) if step >= 0.005 else str(round(step, 6)), "up": [int(round(x)) for x in up], "down": [int(round(x)) for x in down], "poc": poc,
            "hvn": hvn, "lvn": lvn,
            "poc_price": px(lo + (poc + 0.5) * step), "_lo": lo, "_step": step, "method": "Each minute's volume is spread over the bins between its low and high; up/down is the minute's close against its open. An approximation: tick volume is not stored."}


def zone_checks(z: dict[str, Any], last: float, vwap_last: float | None, prof: dict[str, Any] | None, cfg: ZoneConfig = CFG) -> list[dict[str, Any]]:
    bull = z["direction"] > 0
    poc_ok = bool(prof and (z["lo"] - prof["_step"]) <= prof["_lo"] + (prof["poc"] + 0.5) * prof["_step"] <= (z["hi"] + prof["_step"]))
    vwap_ok = None if vwap_last is None else (last > vwap_last if bull else last < vwap_last)
    return [
        {"key": "impulse", "label": f"Impulse range is at least {cfg.impulse_atr:g} x ATR({cfg.atr_len})", "pass": True},
        {"key": "impulse_volume", "label": f"Impulse volume is at least {cfg.vol_x:g} x its 20-candle average", "pass": None if z["vol_x"] is None else z["vol_x"] >= cfg.vol_x},
        {"key": "fresh", "label": "Zone is fresh: price has not traded back into it", "pass": z["status"] == "fresh"},
        {"key": "vwap_side", "label": f"Price is on the {'upper' if bull else 'lower'} side of VWAP", "pass": vwap_ok},
        {"key": "at_poc", "label": "Zone sits within one price bin of the volume point of control", "pass": poc_ok if prof else None},
    ]


def zone_tradeable(z: dict[str, Any], last: float, adtv_crore: float | None, cfg: ZoneConfig = CFG) -> tuple[bool, list[str]]:
    """Whether a zone is worth listing by default: wide enough to clear costs, priced and liquid enough to actually fill. Reasons are
    plain-language so the "Hidden by data checks" style panel can show them; 'turnover unknown' is treated as untradeable, not a free pass."""
    reasons: list[str] = []
    width = z["hi"] - z["lo"]
    width_pct = (width / last * 100) if last else 0.0
    min_width = max(cfg.min_zone_width_atr * z["atr"] if z["atr"] else 0.0, cfg.min_zone_width_pct / 100 * last)
    if width < min_width:
        reasons.append(f"Zone {width_pct:.2f}% wide, below costs")
    if last < cfg.min_tradeable_price:
        reasons.append(f"Price below ₹{cfg.min_tradeable_price:g}")
    if adtv_crore is None:
        reasons.append("Turnover unknown")
    elif adtv_crore < cfg.min_adtv_crore:
        reasons.append(f"20-session avg turnover ₹{adtv_crore:.1f}cr, below ₹{cfg.min_adtv_crore:g}cr")
    return (len(reasons) == 0, reasons)


def realistic_reward_risk(z: dict[str, Any], last: float, next_price: float | None, cfg: ZoneConfig = CFG) -> float | None:
    """R:R to the next level, with the SAME stop the order-block day-trading backtest uses (zone far edge minus
    0.1 x ATR, plus for bearish), net of round-trip costs on a realistic Rs 2 lakh intraday equity order
    (backend/app/services/transaction_costs.py, Dhan NSE intraday schedule). None (shown as "--") when there is
    no next level, or the reward after costs is not positive - a geometric R:R that ignores costs entirely was
    overstating the opportunity (e.g. a 1:8.7 reading on a stock whose actual edge is below its own costs)."""
    if next_price is None or not z["atr"]:
        return None
    bull = z["direction"] > 0
    stop = z["lo"] - 0.1 * z["atr"] if bull else z["hi"] + 0.1 * z["atr"]
    risk = abs(last - stop)
    if risk <= 0:
        return None
    schedule = transaction_costs.get_schedule()
    side = "long" if bull else "short"
    cost_per_share = float(transaction_costs.per_unit_round_trip(side, Decimal(str(last)), Decimal(str(next_price)), schedule, Decimal("200000")))
    reward = abs(next_price - last) - cost_per_share
    return round(reward / risk, 1) if reward > 0 else None


def mark_between_zones(live: dict[str, Any], cfg: ZoneConfig = CFG) -> None:
    """A stock with BOTH a live bullish and a live bearish zone within ``between_zones_atr`` of price is not a
    directional pick either way (e.g. SCHAEFFLER, KOTARISUG on 9 Dec: overlapping zones a few ticks apart). Shown
    once, not twice: the nearer zone is kept (marked untradeable with a shared reason, so it drops out of its
    column's ranked list by default but stays reachable under "Show untradeable", same mechanism as A1), and the
    farther zone's entry is dropped from ``live`` entirely so it can never also appear in the other column. Mutates
    ``live`` in place."""
    bull, bear = live.get("bullish"), live.get("bearish")
    if bull is None or bear is None:
        return
    ba, be = bull.get("distance_atr"), bear.get("distance_atr")
    if ba is None or be is None or ba > cfg.between_zones_atr or be > cfg.between_zones_atr:
        return
    keep, drop = ("bullish", "bearish") if ba <= be else ("bearish", "bullish")
    live[keep]["tradeable"] = False
    live[keep]["tradeable_reasons"] = ["Between zones: skip"]
    del live[drop]


def _zone_json(z: dict[str, Any], times: list[pd.Timestamp], last: float, checks: list[dict[str, Any]] | None, n: int, start: int,
               adtv_crore: float | None = None, cfg: ZoneConfig = CFG) -> dict[str, Any]:
    bull = z["direction"] > 0
    dist = ((last - z["hi"]) if bull else (z["lo"] - last)) / last * 100
    tradeable, reasons = zone_tradeable(z, last, adtv_crore, cfg)
    out = {"direction": "bullish" if bull else "bearish", "lo": px(z["lo"]), "hi": px(z["hi"]), "status": z["status"], "zone_index": z["bar"] - start, "impulse_index": z["impulse"] - start, "touch_index": None if z["touch"] is None else z["touch"] - start,
           "zone_time": times[z["bar"]].isoformat(), "impulse_time": times[z["impulse"]].isoformat(),
           "touch_time": None if z["touch"] is None else times[z["touch"]].isoformat(), "age_candles": n - 1 - z["bar"], "distance_pct": pct(max(0.0, dist)),
           "distance_atr": pct(max(0.0, (last - z["hi"]) if bull else (z["lo"] - last)) / z["atr"], 1) if z["atr"] else None, "inside": bool(z["lo"] <= last <= z["hi"]),
           "invalidation": px(z["lo"] if bull else z["hi"]), "atr": px(z["atr"]), "impulse_range": px(z["range"]), "range_x_atr": pct(z["range"] / z["atr"]) if z["atr"] else None,
           "break_level": px(z["break_level"]), "volume_x": pct(z["vol_x"]) if z["vol_x"] is not None else None,
           "tradeable": tradeable, "tradeable_reasons": reasons, "adtv_crore": pct(adtv_crore, 1) if adtv_crore is not None else None}
    if checks is not None:
        out["checks"] = checks
        out["passed"] = sum(1 for x in checks if x["pass"])
    return out


def _minute_path(today1: pd.DataFrame, day_open: float, prev_close: float | None = None) -> list[float | None]:
    """Move at each completed 1-minute close, one slot per minute from 09:15, against the PREVIOUS SESSION'S CLOSE
    (same reference every trading terminal uses) when it is known; falls back to the day's own open only for a
    stock with no stored daily history yet (e.g. newly tracked). A minute with no trade carries the last close
    forward (the price did not change); slots before the first bar and after the last stored bar stay unknown."""
    base = prev_close if prev_close else day_open
    t = today1["time"].dt.tz_convert(IST)
    slots = ((t.dt.hour * 60 + t.dt.minute) - 555).to_numpy()
    closes = today1["close"].to_numpy(dtype=float)
    out: list[float | None] = [None] * SESSION_SLOTS
    for k, c in zip(slots, closes):
        if 0 <= k < SESSION_SLOTS:
            out[int(k)] = pct((c / base - 1) * 100, 3)
    seen = [i for i, v in enumerate(out) if v is not None]
    if seen:
        for i in range(seen[0], seen[-1] + 1):
            if out[i] is None:
                out[i] = out[i - 1]
    return out


def buy_share_estimate(h: np.ndarray, l: np.ndarray, c: np.ndarray, v: np.ndarray) -> float | None:
    """An ESTIMATE of the share of today's volume that traded on the buy side, from 1-minute bars only (no tape or depth
    is stored): each minute's volume is split by where its close sits in its own high-low range (close at the high =
    all buying, at the low = all selling). Minutes with no range or no volume are left out; None when nothing is left."""
    rng = h - l
    ok = (rng > 0) & (v > 0)
    if not ok.any():
        return None
    return pct(float(((c[ok] - l[ok]) / rng[ok] * v[ok]).sum() / v[ok].sum() * 100), 1)


def flow_strength(rows: list[dict[str, Any]], direction: str, atr_pct: dict[str, float | None]) -> dict[str, int | None]:
    """Flow strength, 0 to 100, for each stock in one ranked list: the average of three percentile ranks within the list,
    each pointed the list's way (higher = stronger for that side): move from the open in daily ATRs, the estimated buy
    share, and the gap from VWAP. A part with no data is left out of that stock's average; a stock with no part at all
    gets None. A relative ranking for the tiles, not a forecast."""
    sign = 1.0 if direction == "bullish" else -1.0
    parts: dict[str, list[tuple[str, float]]] = {"move": [], "buy": [], "vwap": []}
    for s in rows:
        a = atr_pct.get(s["symbol"])
        if s.get("change_pct") is not None and a:
            parts["move"].append((s["symbol"], sign * s["change_pct"] / a))
        if s.get("buy_share") is not None:
            parts["buy"].append((s["symbol"], sign * (s["buy_share"] - 50)))
        if s.get("vwap_gap_pct") is not None:
            parts["vwap"].append((s["symbol"], sign * s["vwap_gap_pct"]))
    ranks: dict[str, list[float]] = {}
    for vals in parts.values():
        vals.sort(key=lambda x: x[1])
        n = len(vals)
        for i, (sym, _) in enumerate(vals):
            ranks.setdefault(sym, []).append((i + 0.5) / n)
    return {s["symbol"]: (round(100 * sum(ranks[s["symbol"]]) / len(ranks[s["symbol"]])) if s["symbol"] in ranks else None) for s in rows}


MOVE_BUCKETS = list(range(-5, 6))     # histogram of moves from the open: whole percent buckets, the ends hold everything beyond +/-5%
FLAT_PCT = 0.5


def analyse_stock(frame1: pd.DataFrame, cfg: ZoneConfig = CFG, adtv_crore: float | None = None, prev_close: float | None = None) -> dict[str, Any]:
    """One stock from its cleaned 1-minute frame (the latest two sessions). Returns either {"hidden": reason, "detail": text} or the card and the full detail."""
    day = frame1["time"].dt.tz_convert(IST).dt.date
    session = day.iloc[-1]
    today1 = frame1.loc[day == session].reset_index(drop=True)
    c5 = aggregate(frame1, "5m", EQUITY_IN)
    if c5.empty:
        return {"hidden": "no_candles", "detail": "No completed 5-minute candle."}
    c5day = c5["time"].dt.tz_convert(IST).dt.date
    in_session = (c5day == session).to_numpy()
    # argmax of an all-False mask is 0, which would count the previous session's candles as today's
    start = int(np.argmax(in_session)) if in_session.any() else len(c5)
    n_today = len(c5) - start
    if n_today < cfg.min_candles:
        return {"hidden": "too_early", "detail": f"Only {n_today} completed 5-minute candles this session; at least {cfg.min_candles} are needed."}
    zero_share = float((c5["volume"].iloc[start:] <= 0).mean())
    if zero_share > cfg.thin_zero_share:
        return {"hidden": "thin_volume", "detail": f"{round(zero_share * 100)}% of this session's 5-minute candles have no volume (limit {round(cfg.thin_zero_share * 100)}%)."}
    o, h, l, c, v = (c5[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
    times = list(c5["time"])
    last = float(c[-1])
    so, sh, sl, sc, sv = o[start:], h[start:], l[start:], c[start:], v[start:]
    vw = vwap_series(sh, sl, sc, sv)
    prof = volume_profile(*(today1[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume")), cfg.bins)
    zones_all = {1: find_zones(o, h, l, c, v, 1, start, cfg), -1: find_zones(o, h, l, c, v, -1, start, cfg)}
    lv = swing_levels(sh, sl, last, cfg)
    live: dict[str, Any] = {}
    all_zones = []
    for d, zs in zones_all.items():
        for z in zs:
            all_zones.append(_zone_json(z, times, last, None, len(c), start, adtv_crore, cfg))
        cand = [z for z in zs if z["status"] != "mitigated"]
        if cand:
            z = min(cand, key=lambda q: (max(0.0, (last - q["hi"]) if d > 0 else (q["lo"] - last)), -q["bar"]))
            zj = _zone_json(z, times, last, zone_checks(z, last, vw[-1], prof, cfg), len(c), start, adtv_crore, cfg)
            nxt = lv["resistance" if d > 0 else "support"]
            next_price = float(nxt[0]["price"]) if nxt else None
            zj["next_level"] = nxt[0] if nxt else None
            zj["reward_risk"] = realistic_reward_risk(z, last, next_price, cfg)
            live["bullish" if d > 0 else "bearish"] = zj
    mark_between_zones(live, cfg)
    day_open = float(so[0])
    path = _minute_path(today1, day_open, prev_close)
    p_clean = None if prof is None else {k: v_ for k, v_ in prof.items() if not k.startswith("_")}
    day_change_pct = pct((last / prev_close - 1) * 100) if prev_close else None
    card = {"last": px(last), "day_open": px(day_open), "change_pct": pct((last / day_open - 1) * 100), "day_change_pct": day_change_pct,
            "prev_close": px(prev_close) if prev_close else None, "vwap": px(vw[-1]), "zones": live, "path": path[:SESSION_SLOTS],
            "buy_share": buy_share_estimate(*(today1[k].to_numpy(dtype=float) for k in ("high", "low", "close", "volume"))),
            "vwap_gap_pct": pct((last / vw[-1] - 1) * 100) if vw[-1] else None}
    detail = {"session_date": str(session), "candles": [{"t": times[start + i].isoformat(), "o": px(so[i]), "h": px(sh[i]), "l": px(sl[i]), "c": px(sc[i]), "v": int(sv[i])} for i in range(len(sc))],
              "vwap": [px(x) for x in vw], "zones": all_zones, "levels": lv, "profile": p_clean,
              "zero_volume_share": pct(zero_share * 100, 1)}
    return {"card": card, "detail": detail}


# --------------------------------------------------------------------------- market state


def market_state(last_bar: pd.Timestamp | None, now: datetime, bars_in_session: int | None = None) -> dict[str, Any]:
    """Whether the feed is live, closed, or behind, from the clock and the newest stored bar. The board never claims "live" unless a bar from the current session is stored."""
    now_ist = now.astimezone(IST)
    today = now_ist.date()
    trading_today = classify_day(today, "equity_in") == TRADING
    clock = now_ist.time()
    open_now = trading_today and dtime(9, 15) <= clock < dtime(15, 30)
    session = None if last_bar is None else last_bar.tz_convert(IST).date()
    if session is None:
        return {"feed": "none", "session_date": None, "market_open": open_now, "note": "No stored 1-minute bars."}
    if open_now and session == today:
        feed, note = "live", "Completed 5-minute candles from today's session."
    elif open_now:
        feed, note = "behind", f"The market is open but the newest stored bars are from {session:%d %b %Y}. The intraday feed is not connected, so these zones are from that session and are not live."
    elif session == today or not trading_today:
        feed, note = "closed", f"Market closed. Zones are from the {session:%d %b %Y} session."
    else:
        feed, note = "closed", f"Today's bars are loaded after the close. Zones are from the {session:%d %b %Y} session."
    return {"feed": feed, "session_date": str(session), "market_open": open_now, "note": note}


# --------------------------------------------------------------------------- loading and the cached board

_cache: dict[str, Any] = {"at": 0.0, "board": None}
_lock = threading.Lock()


def _window_start(now: datetime) -> datetime:
    """Start of the load window: 14:00 IST on the third most recent trading day (today counts). That covers the latest session, the one before it, and a tail of the one before that,
    from the trading calendar rather than a scan of the bars table. 14:00 sits on a 5-minute candle boundary of the 09:15 session."""
    d, found = now.astimezone(IST).date(), []
    for _ in range(14):
        if classify_day(d, "equity_in") == TRADING or (classify_day(d, "equity_in") == UNKNOWN and d.weekday() < 5):
            found.append(d)
            if len(found) == 3:
                break
        d -= timedelta(days=1)
    return datetime.combine(found[-1] if found else d, dtime(14, 0), IST).astimezone(timezone.utc)


def _load(db: Session, start: datetime) -> pd.DataFrame:
    q = (select(MarketBar.instrument_id, MarketBar.timestamp, *(cast(getattr(MarketBar, k), Float) for k in ("open", "high", "low", "close", "volume")))
         .join(Instrument, Instrument.id == MarketBar.instrument_id)
         .where(MarketBar.interval == "1m", MarketBar.source == "dhan", MarketBar.is_synthetic.is_(False), MarketBar.timestamp >= start,
                Instrument.asset_class == "equity", Instrument.country == "IN", Instrument.is_synthetic.is_(False), Instrument.instrument_kind == "stock"))
    cols = list(zip(*db.execute(q).all()))
    names = ["instrument_id", "time", "open", "high", "low", "close", "volume"]
    frame = pd.DataFrame({n: (cols[i] if cols else []) for i, n in enumerate(names)})
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    return merge_feed_minutes(frame, _load_feed(db, start))


def _load_feed(db: Session, start: datetime) -> pd.DataFrame:
    """Finished 1-minute candles built from the live feed (zone_feed), same columns as _load. Only complete minutes with a known volume."""
    from app.models.live_minute_bar import LiveMinuteBar as L
    q = (select(L.instrument_id, L.minute, *(cast(getattr(L, k), Float) for k in ("open", "high", "low", "close", "volume")))
         .join(Instrument, Instrument.id == L.instrument_id)
         .where(L.complete.is_(True), L.volume.is_not(None), L.minute >= start,
                Instrument.asset_class == "equity", Instrument.country == "IN", Instrument.is_synthetic.is_(False), Instrument.instrument_kind == "stock"))
    cols = list(zip(*db.execute(q).all()))
    names = ["instrument_id", "time", "open", "high", "low", "close", "volume"]
    feed = pd.DataFrame({n: (cols[i] if cols else []) for i, n in enumerate(names)})
    feed["time"] = pd.to_datetime(feed["time"], utc=True)
    return feed


def merge_feed_minutes(official: pd.DataFrame, feed: pd.DataFrame) -> pd.DataFrame:
    """Adds feed-built minutes only where Dhan's own candle for that stock and minute is not stored yet, so an official candle always replaces a feed one."""
    if feed.empty:
        return official
    if official.empty:
        return feed.sort_values(["instrument_id", "time"], kind="stable").reset_index(drop=True)
    keys = pd.MultiIndex.from_frame(official[["instrument_id", "time"]].astype({"instrument_id": str}))
    fkeys = pd.MultiIndex.from_frame(feed[["instrument_id", "time"]].astype({"instrument_id": str}))
    extra = feed[~fkeys.isin(keys)]
    if extra.empty:
        return official
    return pd.concat([official, extra], ignore_index=True).sort_values(["instrument_id", "time"], kind="stable").reset_index(drop=True)


def _daily_stats(db: Session, ids: list[Any], session: Any) -> tuple[dict[Any, float | None], dict[Any, float | None]]:
    """From stored daily bars (any stored source; Dhan is what's actually stored here today), for each instrument:
    (20-session average daily turnover in INR crore, previous close strictly before the board's session). Both None
    when there isn't enough stored history - "unknown" is never silently treated as liquid or as a zero change.
    Bounded to the 45 calendar days before ``session`` (comfortably >= the 20 trading bars this ever uses) instead
    of scanning every daily bar ever stored - measured at ~3.4s for the full ~400-stock universe unbounded against
    production data, most of it rows this function discards. This query runs on every cold cache build, so its
    cost sits directly in the user-facing path the first time the board loads after a deploy/restart."""
    cutoff = datetime.combine(session - timedelta(days=45), dtime.min, tzinfo=timezone.utc)
    rows = db.execute(select(MarketBar.instrument_id, MarketBar.timestamp, cast(MarketBar.close, Float), cast(MarketBar.volume, Float))
                       .where(MarketBar.instrument_id.in_(ids), MarketBar.interval == "1d", MarketBar.timestamp >= cutoff)
                       .order_by(MarketBar.instrument_id, MarketBar.timestamp.desc())).all()
    by_inst: dict[Any, list[tuple[Any, float, float]]] = {}
    for iid, ts, close, vol in rows:
        ts = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts     # a naive value from the DB is always UTC here, never assume local system time
        bucket = by_inst.setdefault(iid, [])
        if len(bucket) < 20 and close and vol:
            bucket.append((ts, close, vol))
    adtv = {iid: (sum(c * v for _t, c, v in vals) / len(vals) / 1e7 if len(vals) >= 10 else None) for iid, vals in by_inst.items()}
    prev_close = {}
    for iid, vals in by_inst.items():
        before = [c for t, c, _v in vals if t.astimezone(IST).date() < session]
        prev_close[iid] = before[0] if before else None
    return adtv, prev_close


def _meta(db: Session, ids: list[Any]) -> tuple[dict[Any, Instrument], dict[Any, str | None], set[str]]:
    from app.models.derivatives import DerivativeInstrument
    inst = {i.id: i for i in db.scalars(select(Instrument).where(Instrument.id.in_(ids)))}
    # same order as valuation.classification: Dhan's sector (stored for the whole tracked universe), then Yahoo's, then the legacy
    # snapshot column (only refreshed for watchlist and ledger stocks, which left ~50 board stocks "Unclassified")
    from app.models import ValuationProviderInput
    sectors: dict[Any, str | None] = {}
    rank = {"dhan": 0, "yfinance": 1}
    best: dict[Any, tuple[int, str]] = {}
    for iid, provider, text in db.execute(select(ValuationProviderInput.instrument_id, ValuationProviderInput.provider, ValuationProviderInput.text_value).where(
            ValuationProviderInput.instrument_id.in_(ids), ValuationProviderInput.metric == "sector", ValuationProviderInput.provider.in_(tuple(rank)))):
        if text and (iid not in best or rank[provider] < best[iid][0]):
            best[iid] = (rank[provider], text)
    sectors.update({iid: text for iid, (_r, text) in best.items()})
    for iid, sector in db.execute(select(InstrumentSnapshot.instrument_id, InstrumentSnapshot.sector).where(InstrumentSnapshot.instrument_id.in_(ids))):
        if sectors.get(iid) is None:
            sectors[iid] = sector
    fno = {str(s).upper() for s in db.scalars(select(DerivativeInstrument.underlying_symbol).where(DerivativeInstrument.category == "stock", DerivativeInstrument.has_futures.is_(True), DerivativeInstrument.status == "active"))}
    return inst, sectors, fno


def _last_fetch() -> dict[str, Any] | None:
    """The newest live candle pass in this process (zone_live_refresh): when it ran, how many stocks it stored and failed, and the commonest failure."""
    try:
        from app.zone_live_refresh import last_pass
        return last_pass()
    except Exception:  # noqa: BLE001 - extra detail for the banner only
        return None


def build_board(db: Session, now: datetime | None = None, cfg: ZoneConfig = CFG) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    base: dict[str, Any] = {"built_at": now.isoformat(), "state": {**market_state(None, now), "fetch": _last_fetch()}, "stocks": {}, "hidden": [], "params": _params(cfg)}
    frame = _load(db, _window_start(now))
    if frame.empty:
        return base
    frame["_date"] = frame["time"].dt.tz_convert(IST).dt.date
    last_by = frame.groupby("instrument_id")["_date"].max()
    per_date = last_by.value_counts()
    need = min(10, int(last_by.size))
    session = max([d for d, n in per_date.items() if n >= need] or [last_by.max()])
    state = market_state(frame.loc[frame["_date"] == session, "time"].max(), now)
    state["fetch"] = base["state"]["fetch"]
    base["state"] = state
    inst, sectors, fno = _meta(db, list(last_by.index))
    adtv, prev_close = _daily_stats(db, list(last_by.index), session)
    pd_now = pd.Timestamp(now)
    for iid, g in frame.groupby("instrument_id", sort=False):
        i = inst.get(iid)
        if i is None:
            continue
        sym = i.symbol
        days = sorted(g["_date"].unique())
        if days[-1] != session:
            base["hidden"].append({"symbol": sym, "reason": "behind", "detail": f"Newest bars are from {days[-1]:%d %b %Y}, not {session:%d %b %Y}."})
            continue
        cols = ["time", "open", "high", "low", "close", "volume"]
        clean, report = clean_and_validate(g.loc[g["_date"] == session, cols].reset_index(drop=True), EQUITY_IN, now=pd_now, max_missing_pct=DEFAULT_REFUSE_MISSING_PCT)
        if report["status"] == "refuse":
            base["hidden"].append({"symbol": sym, "reason": "incomplete", "detail": "; ".join(report.get("issues", []))[:200]})
            continue
        last_close = clean["time"].iloc[-1] + pd.Timedelta(minutes=1)
        if state["feed"] == "live":
            fv = freshness_view({"last_bar_close": last_close.isoformat(), "stale_after_minutes": cfg.stale_minutes}, now)
            if fv["state"] != "fresh":
                base["hidden"].append({"symbol": sym, "reason": "stale", "detail": f"Last 1-minute bar closed {fv['age_minutes']} minutes ago (limit {cfg.stale_minutes})."})
                continue
        elif last_close.tz_convert(IST).time() < dtime(15, 28):
            base["hidden"].append({"symbol": sym, "reason": "partial_session", "detail": f"The session's bars stop at {last_close.tz_convert(IST):%H:%M}, before the close."})
            continue
        prev = [d for d in days if d < session]
        warm = g.loc[g["_date"] == prev[-1], cols] if prev else g.iloc[0:0][cols]
        warm = warm[(warm[["open", "high", "low", "close"]] > 0).all(axis=1) & (warm["high"] >= warm["low"]) & (warm["volume"] >= 0)]
        combined = clip_opening_tick_wicks(pd.concat([warm, clean], ignore_index=True).sort_values("time", kind="stable").reset_index(drop=True), sym, cfg)
        res = analyse_stock(combined, cfg, adtv.get(iid), prev_close.get(iid))
        if "hidden" in res:
            base["hidden"].append({"symbol": sym, "reason": res["hidden"], "detail": res["detail"]})
            continue
        base["stocks"][sym] = {"instrument_id": str(iid), "symbol": sym, "name": i.display_name, "sector": sectors.get(iid) or None, "fno": sym.upper() in fno,
                               **res["card"], "_detail": res["detail"], "_report": {k: report.get(k) for k in ("missing_pct", "zero_volume_bars", "status")}}
    seen: set[str] = set(base["stocks"])        # a stock stored under more than one row (one per venue name) is shown once, and an older duplicate row is not listed as hidden
    hidden = []
    for h in base["hidden"]:
        if h["symbol"] not in seen:
            seen.add(h["symbol"])
            hidden.append(h)
    base["hidden"] = hidden
    return base


NSE_VENUES = {"NSE", "XNSE", "NSI", "NSE_EQ"}


def stock_ids(db: Session, symbols: list[str] | set[str]) -> dict[str, Any]:
    """One instrument row per stock symbol. The instruments table can hold the same stock several times (one row per venue name). Picks, in order: the row
    Dhan is mapped to, the row with the newest stored Dhan 1-minute bar (last 7 days), an NSE venue. Symbols with no stock row are left out."""
    from app.models import InstrumentProviderIdentifier
    wanted = sorted({str(s).upper() for s in symbols if s})
    if not wanted:
        return {}
    rows = db.execute(select(Instrument.id, Instrument.symbol, Instrument.venue).where(Instrument.symbol.in_(wanted), Instrument.asset_class == "equity", Instrument.country == "IN",
                                                                                      Instrument.is_synthetic.is_(False), Instrument.instrument_kind == "stock")).all()
    if not rows:
        return {}
    ids = [r.id for r in rows]
    mapped = set(db.scalars(select(InstrumentProviderIdentifier.instrument_id).where(InstrumentProviderIdentifier.provider == "dhan", InstrumentProviderIdentifier.instrument_id.in_(ids))))
    latest: dict[Any, datetime] = {}
    if len({r.symbol for r in rows}) < len(rows):         # only duplicated symbols need the bar look-up
        dup = [r.id for r in rows if sum(1 for x in rows if x.symbol == r.symbol) > 1]
        since = datetime.now(timezone.utc) - timedelta(days=7)
        latest = {iid: ts for iid, ts in db.execute(select(MarketBar.instrument_id, func.max(MarketBar.timestamp)).where(
            MarketBar.instrument_id.in_(dup), MarketBar.interval == "1m", MarketBar.source == "dhan", MarketBar.timestamp >= since).group_by(MarketBar.instrument_id))}
    floor = datetime(1970, 1, 1, tzinfo=timezone.utc)
    best: dict[str, tuple[tuple[Any, ...], Any]] = {}
    for r in rows:
        ts = latest.get(r.id) or floor
        ts = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts
        key = (r.id in mapped, ts, (r.venue or "").upper() in NSE_VENUES, str(r.id))
        if r.symbol not in best or key > best[r.symbol][0]:
            best[r.symbol] = (key, r.id)
    return {sym: v[1] for sym, v in best.items()}


def _params(cfg: ZoneConfig) -> dict[str, Any]:
    return {"impulse_atr": cfg.impulse_atr, "atr_len": cfg.atr_len, "break_bars": cfg.break_bars, "back_bars": cfg.back_bars, "volume_x": cfg.vol_x, "profile_bins": cfg.bins,
            "max_distance_pct": cfg.max_distance_pct, "thin_zero_share": cfg.thin_zero_share, "stale_minutes": cfg.stale_minutes, "candle": "5m", "ranking_rule": RANKING_RULE}


STORED_KIND = "zone_board"


def _json_default(x: Any) -> Any:
    if isinstance(x, np.generic):
        return x.item()
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    if isinstance(x, (Decimal, UUID)):
        return str(x)
    if isinstance(x, (set, tuple)):
        return list(x)
    raise TypeError(f"not storable: {type(x).__name__}")


def _store(db: Session, board: dict[str, Any], seconds: float) -> None:
    """Keep the last built board in the database, so a restart or another web worker serves it at once. A failed save is logged; the board still serves from memory."""
    try:
        payload = json.loads(json.dumps(board, default=_json_default))
        with Session(bind=db.get_bind()) as s:
            row = s.get(ComputedBoard, STORED_KIND) or ComputedBoard(kind=STORED_KIND)
            row.built_at, row.build_seconds, row.payload = datetime.now(timezone.utc), round(seconds, 3), payload
            s.add(row)
            s.commit()
    except Exception:
        logging.getLogger(__name__).warning("zone board could not be stored", exc_info=True)


def _load_stored(db: Session) -> dict[str, Any] | None:
    try:
        with Session(bind=db.get_bind()) as s:
            row = s.get(ComputedBoard, STORED_KIND)
            return row.payload if row is not None else None
    except Exception:
        logging.getLogger(__name__).warning("stored zone board could not be read", exc_info=True)
        return None


def get_board(db: Session, now: datetime | None = None) -> dict[str, Any]:
    """The computed board. Fresh for ``CACHE_SECONDS``; after that the OLD board is returned at once while one background thread rebuilds it (stale-while-revalidate),
    so no request waits for the build and the web threads are not tied up. With nothing in memory (a restart, another worker) the last STORED board is returned at once
    and rebuilt in the background; only a first-ever call with nothing stored waits. ``built_at`` on the board says how old it is.

    In the web process of a split deployment (PROCESS_ROLE=web) the board is built by the worker's zone_live loop and only READ here: the build is pure
    CPU over every stock's 1-minute bars, and running it in the web process held Python's lock while pages and the live feed waited."""
    from app import process_role
    if process_role.role() == "web":
        return _get_board_readonly(db, now)
    with _lock:
        board, age = _cache["board"], _time.monotonic() - _cache["at"]
        if board is not None and age < CACHE_SECONDS:
            return board
        if board is None:
            board = _load_stored(db)
            if board is not None:
                _cache.update(at=0.0, board=board)          # served now, counted as stale so it is rebuilt straight away
        if board is not None:
            if not _cache.get("building"):
                _cache["building"] = True
                threading.Thread(target=_rebuild, args=(now,), name="zone-board-rebuild", daemon=True).start()
            return board
        started = _time.monotonic()
        board = build_board(db, now)
        _cache.update(at=_time.monotonic(), board=board)
    _store(db, board, _time.monotonic() - started)
    return board


def _stored_built_at(db: Session) -> datetime | None:
    try:
        with Session(bind=db.get_bind()) as s:
            return s.scalar(select(ComputedBoard.built_at).where(ComputedBoard.kind == STORED_KIND))
    except Exception:
        logging.getLogger(__name__).warning("stored zone board time could not be read", exc_info=True)
        return None


def _get_board_readonly(db: Session, now: datetime | None) -> dict[str, Any]:
    """Web process: serve the stored board, reloading it only when the worker stored a newer one (one small query every READ_CHECK_SECONDS)."""
    with _lock:
        board, age = _cache["board"], _time.monotonic() - _cache["at"]
        if board is not None and age < READ_CHECK_SECONDS:
            return board
        loaded_at = _cache.get("stored_at")
    stored_at = _stored_built_at(db)
    if board is not None and stored_at is not None and stored_at == loaded_at:
        with _lock:
            _cache["at"] = _time.monotonic()
        return board
    stored = _load_stored(db) if stored_at is not None else None
    if stored is not None:
        with _lock:
            _cache.update(at=_time.monotonic(), board=stored, stored_at=stored_at)
        return stored
    if board is not None:
        return board
    # Nothing stored yet (first start of a new database): build once here so the page is not empty; the worker keeps it current from then on.
    started = _time.monotonic()
    board = build_board(db, now)
    with _lock:
        _cache.update(at=_time.monotonic(), board=board)
    _store(db, board, _time.monotonic() - started)
    return board


_strength_cache: dict[tuple[Any, ...], dict[str, Any]] = {}


def strength_board_cached(db: Session, board: dict[str, Any], universe: str, held: set[str]) -> dict[str, Any]:
    """strength_board's inputs (the board and the daily bars) change only when the board is rebuilt: compute it once per build and selection."""
    key = (board.get("built_at"), universe, frozenset(held))
    hit = _strength_cache.get(key)
    if hit is None:
        hit = strength_board(db, board, universe, held)
        if len(_strength_cache) > 16:
            _strength_cache.clear()
        _strength_cache[key] = hit
    return hit


def refresh_now(db: Session, now: datetime | None = None) -> dict[str, Any]:
    """Build a new board, store it and swap it in; readers keep getting the previous board until the swap, so nobody waits for the build."""
    started = _time.monotonic()
    board = build_board(db, now)
    with _lock:
        _cache.update(at=_time.monotonic(), board=board)
    _store(db, board, _time.monotonic() - started)
    return board


def warm(now: datetime | None = None) -> None:
    """At startup: put the stored (or, if none, a freshly built) board in memory before the first visitor asks. Errors are logged, never raised."""
    from app.db import engine
    try:
        with Session(engine) as db:
            get_board(db, now)
    except Exception:
        logging.getLogger(__name__).warning("zone board warm-up failed", exc_info=True)


def _rebuild(now: datetime | None) -> None:
    from app.db import engine
    try:
        with Session(engine) as db:
            refresh_now(db, now)
    except Exception:  # keep serving the old board; the next request after the window tries again
        import logging
        logging.getLogger(__name__).warning("zone board rebuild failed", exc_info=True)
    finally:
        with _lock:
            _cache["building"] = False


def clear_cache() -> None:
    with _lock:
        _cache.update(at=0.0, board=None)


RANKING_RULE = "Ranked by: checks, then closeness, then liquidity"


def _rank_key(s: dict[str, Any], direction: str) -> tuple[Any, ...]:
    """One rule for both lists (B2): tradeable first, then checks passed (desc), then distance in ATR (asc),
    then turnover (desc). A missing distance_atr sorts last (treated as farthest, never as nearest); missing
    turnover sorts last within its tradeable/checks group (never assumed liquid)."""
    z = s["zones"][direction]
    passed = z.get("passed") or 0
    dist_atr = z.get("distance_atr")
    adtv = z.get("adtv_crore")
    return (0 if z.get("tradeable", True) else 1, -passed, dist_atr if dist_atr is not None else float("inf"),
            -adtv if adtv is not None else float("inf"), s["symbol"])


def rank(board: dict[str, Any], direction: str, universe: str, held: set[str], cfg: ZoneConfig = CFG, show_untradeable: bool = False) -> list[dict[str, Any]]:
    """Stocks with a live zone of this direction within ``max_distance_pct`` of the last close. Sorted by
    ``RANKING_RULE`` (checks passed, then closeness in ATR, then liquidity), same rule for both directions.
    Untradeable zones (too narrow, too cheap, or too illiquid to clear costs) are excluded unless ``show_untradeable``."""
    out = []
    for s in board["stocks"].values():
        if not _in_universe(s, universe, held):
            continue
        z = s["zones"].get(direction)
        if z is None or z["distance_pct"] is None or z["distance_pct"] > cfg.max_distance_pct:
            continue
        if not show_untradeable and not z.get("tradeable", True):
            continue
        out.append(s)
    out.sort(key=lambda s: _rank_key(s, direction))
    return out


def untradeable_count(board: dict[str, Any], direction: str, universe: str, held: set[str], cfg: ZoneConfig = CFG) -> int:
    """How many additional stocks the untradeable filter is hiding for this direction/universe, for the "Show untradeable (n)" toggle label."""
    shown = {s["symbol"] for s in rank(board, direction, universe, held, cfg, show_untradeable=False)}
    return len(rank(board, direction, universe, held, cfg, show_untradeable=True)) - len(shown)


def _in_universe(s: dict[str, Any], universe: str, held: set[str]) -> bool:
    return universe == "all" or (universe == "fno" and s["fno"]) or (universe == "held" and s["symbol"] in held)


def pulse(board: dict[str, Any], universe: str, held: set[str]) -> dict[str, Any]:
    """Market picture over the stocks in the universe: up/down counts from the day's open, sector averages (coarse classification, 'Unclassified' where unknown), leaders and laggards."""
    rows = [s for s in board["stocks"].values() if _in_universe(s, universe, held) and s["change_pct"] is not None]
    by: dict[str, list[float]] = {}
    for s in rows:
        by.setdefault(s["sector"] or "Unclassified", []).append(s["change_pct"])
    sectors = sorted(({"sector": k, "avg_pct": pct(sum(v) / len(v)), "median_pct": pct(float(np.median(v))), "share_up": round(sum(1 for x in v if x >= 0) / len(v), 3), "n": len(v)}
                      for k, v in by.items()), key=lambda x: -x["avg_pct"])
    known = [x for x in sectors if x["sector"] != "Unclassified" and x["n"] >= 3]
    hist = {b: 0 for b in MOVE_BUCKETS}
    for s in rows:
        hist[max(MOVE_BUCKETS[0], min(MOVE_BUCKETS[-1], int(round(s["change_pct"]))))] += 1
    return {"up": sum(1 for s in rows if s["change_pct"] >= 0), "down": sum(1 for s in rows if s["change_pct"] < 0), "total": len(rows), "sectors": sectors,
            "flat": sum(1 for s in rows if abs(s["change_pct"]) <= FLAT_PCT), "flat_pct": FLAT_PCT,
            "histogram": [{"pct": b, "n": hist[b]} for b in MOVE_BUCKETS],
            "leading": known[0] if known else None, "lagging": known[-1] if known else None, "points": [{"symbol": s["symbol"], "pct": s["change_pct"]} for s in rows]}


STRENGTH_DISCLAIMER = ("Strength = move from today's open, divided by the stock's own ATR(14) as a percent of "
                       "price - a relative, same-day ranking (same idea as order-block.com's own stated formula), "
                       "not a return forecast and not validated against forward returns.")


def _daily_atr_pct(db: Session, ids: list[UUID], *, now: datetime | None = None) -> dict[UUID, float | None]:
    """ATR(14) from the last 15 stored daily bars per instrument, expressed as a percent of the latest close
    (so it is comparable across stocks of very different prices). None when fewer than 15 bars are stored -
    unknown is never treated as zero volatility. Bounded to the last 45 calendar days (comfortably >= 15
    trading days even across weekends/holidays) so this scans a bounded recent slice per instrument instead
    of every stored daily bar ever recorded - the unbounded version measured at ~4s for 200 stocks against
    production data, most of it scanning years of rows this function only ever uses the newest 15 of."""
    if not ids:
        return {}
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=45)
    rows = db.execute(select(MarketBar.instrument_id, MarketBar.timestamp, cast(MarketBar.high, Float), cast(MarketBar.low, Float), cast(MarketBar.close, Float))
                       .where(MarketBar.instrument_id.in_(ids), MarketBar.interval == "1d", MarketBar.timestamp >= cutoff)
                       .order_by(MarketBar.instrument_id, MarketBar.timestamp.desc())).all()
    by_inst: dict[UUID, list[tuple[float, float, float]]] = {}
    for iid, _ts, high, low, close in rows:
        bucket = by_inst.setdefault(iid, [])
        if len(bucket) < 15 and high and low and close:
            bucket.append((high, low, close))
    out: dict[UUID, float | None] = {}
    for iid, vals in by_inst.items():
        if len(vals) < 15:
            out[iid] = None
            continue
        vals = list(reversed(vals))  # oldest first, so true_range's "previous close" lines up chronologically
        h, l, c = (np.array([v[i] for v in vals], dtype=float) for i in range(3))
        tr = true_range(h, l, c)
        atr = float(tr[-14:].mean())
        out[iid] = pct(atr / c[-1] * 100) if c[-1] else None
    return out


def _recent_adtv_crore(db: Session, ids: list[UUID], *, now: datetime | None = None) -> dict[UUID, float | None]:
    """20-session average daily turnover in INR crore, same definition as _daily_stats's adtv but scoped to
    a bounded recent window (last 45 calendar days) instead of a full unbounded history scan - this is a
    display-only figure for the strength board, not the liquidity gate `zone_tradeable` uses elsewhere, so
    it does not need to share `_daily_stats`'s exact unbounded query (which build_board already pays for
    once per cycle; a second unbounded scan here just to re-derive the same display number was redundant
    and was the other half of what made this feature slow)."""
    if not ids:
        return {}
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=45)
    rows = db.execute(select(MarketBar.instrument_id, cast(MarketBar.close, Float), cast(MarketBar.volume, Float))
                       .where(MarketBar.instrument_id.in_(ids), MarketBar.interval == "1d", MarketBar.timestamp >= cutoff,
                              MarketBar.close.is_not(None), MarketBar.volume.is_not(None))
                       .order_by(MarketBar.instrument_id, MarketBar.timestamp.desc())).all()
    by_inst: dict[UUID, list[tuple[float, float]]] = {}
    for iid, close, vol in rows:
        bucket = by_inst.setdefault(iid, [])
        if len(bucket) < 20 and close and vol:
            bucket.append((close, vol))
    return {iid: (sum(c * v for c, v in vals) / len(vals) / 1e7 if len(vals) >= 10 else None) for iid, vals in by_inst.items()}


def strength_board(db: Session, board: dict[str, Any], universe: str, held: set[str], *, now: datetime | None = None) -> dict[str, Any]:
    """Order-block.com-style leaderboard: ranks the universe by (move from today's open) / (normal daily
    range), split bullish/bearish - always populated, unlike the sparse live-zone count above. Reuses
    change_pct (already computed per stock in analyse_stock) and the same sector-aggregation shape as
    pulse(). The differentiator: each row also says whether the stock is ALSO sitting at a live order-block
    zone right now, tying the pure momentum reading back into the zone analysis this app already does -
    order-block.com has no equivalent for that."""
    candidates = []
    for s in board["stocks"].values():
        if not _in_universe(s, universe, held) or s["change_pct"] is None:
            continue
        try:
            candidates.append((s, UUID(s["instrument_id"])))
        except (ValueError, AttributeError, TypeError):
            continue  # not a real instrument id (e.g. a test double) - skip rather than crash the board
    ids = [iid for _s, iid in candidates]
    atr_pct = _daily_atr_pct(db, ids, now=now)
    adtv = _recent_adtv_crore(db, ids, now=now)
    rows = []
    for s, iid in candidates:
        a = atr_pct.get(iid)
        strength = pct(s["change_pct"] / a) if a else None
        rows.append({"symbol": s["symbol"], "instrument_id": s["instrument_id"], "sector": s["sector"], "fno": s["fno"],
                     "change_pct": s["change_pct"], "daily_atr_pct": a, "strength": strength,
                     "adtv_crore": pct(adtv.get(iid), 1), "has_live_zone": bool(s.get("zones"))})
    scored = [r for r in rows if r["strength"] is not None]
    bullish = sorted((r for r in scored if r["strength"] > 0), key=lambda r: -r["strength"])
    bearish = sorted((r for r in scored if r["strength"] < 0), key=lambda r: r["strength"])

    def sectors_for(rs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by: dict[str, list[float]] = {}
        for r in rs:
            by.setdefault(r["sector"] or "Unclassified", []).append(r["strength"])
        return sorted(({"sector": k, "avg_strength": pct(sum(v) / len(v)), "n": len(v)} for k, v in by.items() if k != "Unclassified" and len(v) >= 3),
                      key=lambda x: -abs(x["avg_strength"]))

    return {"bullish": bullish, "bearish": bearish, "unscored": len(rows) - len(scored),
            "sectors_bullish": sectors_for(bullish), "sectors_bearish": sectors_for(bearish),
            "methodology": STRENGTH_DISCLAIMER}
