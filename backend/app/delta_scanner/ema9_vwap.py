"""9 EMA + VWAP retest, built as shown in the reel prachi shared (tqe_fifi_trades, "The 9 EMA + VWAP strategy"; owner request 30 Nov 2026 IST). PAPER ONLY.

From the video (on-screen text and the worked chart):
  * 3-minute candles, 9 EMA (yellow) and VWAP (blue).
  * The indicator marks every EMA/VWAP cross (green dot). "EMA about to cross up" = long setup, "cross down" = short setup.
  * "Chop zone" (EMA weaving across VWAP) = don't trade.
  * Entry on the RETEST: after the cross, price pulls back to the lines and a candle closes back through them ("enter when candle closes through VWAP").
  * "Exit when candle closes through EMA": the first candle that closes back across the 9 EMA (red triangle on the chart).
Not stated in the video, so chosen here (shown in the UI note):
  * VWAP resets at 00:00 UTC (crypto has no session open); typical price x volume of the 3m candles.
  * Chop = the 9 EMA crossed VWAP another time in the 20 candles before this cross.
  * Retest = within 10 candles of the cross, a candle's wick touches the 9 EMA (low <= EMA for a long) and it closes beyond both the EMA and VWAP.
    The setup is cancelled if a candle closes back across VWAP first. One entry per cross.
  * No stop or target is shown. The scanner needs a distance to size a position, so the retest candle's opposite extreme is used for SIZING ONLY; it is not an exit.
  * Fills at the next candle's open, Delta taker fee + 18% GST on both fills, plus the scanner's slippage setting. Funding is ignored (holds are minutes).
The 30 Nov backtest (reports in the project folder) found no edge for this family after costs; this exists so the owner can watch it on paper.
Not on the live allowlist: a scanner running it can never place an order."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import numpy as np

from app.crypto_delta.candles import CandleDataError, load_candles, sync_candles

KEY = "ema9_vwap_retest"
RESOLUTION = "3m"
GST = Decimal("1.18")
CHOP_LOOKBACK = 20
RETEST_WINDOW = 10


def session_vwap(times: list[datetime], h, lo, c, v) -> np.ndarray:
    tp = (h + lo + c) / 3
    out = np.zeros(len(c))
    day, num, den = None, 0.0, 0.0
    for i, t in enumerate(times):
        d = t.astimezone(timezone.utc).date()
        if d != day:
            day, num, den = d, 0.0, 0.0
        num += tp[i] * v[i]
        den += v[i]
        out[i] = num / den if den > 0 else tp[i]
    return out


def ema(c: np.ndarray, n: int = 9) -> np.ndarray:
    out = np.zeros(len(c))
    k = 2 / (n + 1)
    for i in range(len(c)):
        out[i] = c[i] if i == 0 else out[i - 1] + k * (c[i] - out[i - 1])
    return out


def positions(times, o, h, lo, c, v) -> list[tuple[int, int, int | None, float, int]]:
    """(entry bar, side, exit bar or None while open, sizing stop, cross bar). Decisions on a completed candle, fills at the next candle's open."""
    e, w = ema(c), session_vwap(times, h, lo, c, v)
    rel = np.sign(e - w)
    held = rel.copy()                # a touch (EMA exactly on VWAP) is not a cross: carry the last side forward
    for i in range(1, len(held)):
        if held[i] == 0:
            held[i] = held[i - 1]
    cross = np.r_[False, (held[1:] != held[:-1]) & (held[:-1] != 0) & (held[1:] != 0)]
    rel = held
    n, out = len(c), []
    setup = None                     # (side, cross bar)
    side, start, stop, crossbar = 0, None, 0.0, 0
    for i in range(CHOP_LOOKBACK, n - 1):
        if side != 0:                # in a trade: exit on the first close back through the 9 EMA
            if (side > 0 and c[i] < e[i]) or (side < 0 and c[i] > e[i]):
                out.append((start, side, i + 1, stop, crossbar))
                side, start = 0, None
            continue
        if cross[i]:
            chop = bool(cross[i - CHOP_LOOKBACK:i].any())
            setup = None if chop else (int(rel[i]), i)
            continue
        if setup is None:
            continue
        s, cb = setup
        if i - cb > RETEST_WINDOW or (s > 0 and c[i] < w[i]) or (s < 0 and c[i] > w[i]):
            setup = None
            continue
        touched = lo[i] <= e[i] if s > 0 else h[i] >= e[i]
        closed_through = (c[i] > e[i] and c[i] > w[i]) if s > 0 else (c[i] < e[i] and c[i] < w[i])
        if touched and closed_through:
            side, start, stop, crossbar = s, i + 1, (lo[i] if s > 0 else h[i]), cb
            setup = None
    if side != 0 and start is not None:
        out.append((start, side, None, stop, crossbar))
    return out


def trades(db, symbol: str, spec, start: datetime, now: datetime, slippage_bps: Decimal, transport=None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    step = timedelta(minutes=3)
    warm = datetime.combine((start - timedelta(days=1)).date(), datetime.min.time(), tzinfo=timezone.utc)   # a full UTC day for VWAP and the EMA
    have = load_candles(db, symbol, RESOLUTION, warm, now, now=now)
    sync_from = warm if not have or have[0].open_time > warm + step else max(warm, have[-1].open_time - step)
    sync_candles(db, symbol, RESOLUTION, sync_from, now, now=now, transport=transport)
    candles = load_candles(db, symbol, RESOLUTION, warm, now, now=now)
    if len(candles) < CHOP_LOOKBACK + 5:
        raise CandleDataError("Not enough completed 3-minute candles yet.")
    t = [x.open_time if x.open_time.tzinfo else x.open_time.replace(tzinfo=timezone.utc) for x in candles]
    o, h, lo, c, v = (np.array([float(getattr(x, k)) for x in candles]) for k in ("open", "high", "low", "close", "volume"))
    cv, fee, slip = spec.contract_value, spec.taker_fee * GST, slippage_bps / Decimal(10000)
    closed, open_ = [], []
    for a, side, b, stop, cb in positions(t, o, h, lo, c, v):
        if t[a] < start:             # a forward test never back-dates an entry
            continue
        entry = Decimal(str(o[a])) * (1 + slip * side)
        row = {"symbol": symbol, "side": "buy" if side > 0 else "sell", "signal_time": t[a - 1].isoformat(), "entry_time": t[a].isoformat(),
               "cross_time": t[cb].isoformat(), "entry_fill": str(entry), "stop_initial": str(Decimal(str(round(stop, 8))))}
        if b is None:
            open_.append({**row, "mark": str(c[-1])})
            continue
        exit_ = Decimal(str(o[b])) * (1 - slip * side)
        net = (exit_ - entry) * cv * side - (entry + exit_) * cv * fee
        closed.append({**row, "exit_time": t[b].isoformat(), "exit_fill": str(exit_), "net_pnl": str(net), "exit_reason": "close through 9 EMA"})
    return closed, open_
