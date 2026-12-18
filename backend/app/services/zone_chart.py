"""Zone board chart data for one stock: candles by candle size (5m, 15m, 1h, 1 day) with session VWAP, an anchored VWAP and futures build-up per candle,
and the option walls from the latest stored option chain. Read-only, from stored Dhan data only. Missing data stays None with a stated reason; nothing is
estimated. Every price leaves as a two-place string built from a string (never Decimal(float)). Decision support, not investment advice."""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import Float, cast, func, select
from sqlalchemy.orm import Session

from app.models import Instrument, MarketBar, OptionContract, OptionQuote
from app.models.derivatives import DerivativeContract, FuturesCandle1d, FuturesCandle1m, OptionChainSnapshot
from app.services.timeframes import EQUITY_IN, aggregate
from app.services.trading_calendar import TRADING, UNKNOWN, classify_day
from app.services.zone_board import CFG, IST, clip_opening_tick_wicks, pct, px

# candle size -> (1-minute aggregation timeframe or None for daily bars, trading sessions or daily bars to load)
TIMEFRAMES: dict[str, tuple[str | None, int]] = {"5m": ("5m", 3), "15m": ("15m", 10), "1h": ("60m", 25), "1d": (None, 250)}
CHAIN_STALE_MINUTES = 15          # a chain older than this while the market is open is shown greyed and marked stale
CHAIN_LOOKBACK_DAYS = 7           # snapshots older than this are not used at all
CHAIN_STRIKES_EACH_SIDE = 15
ROLL_JUMP_PCT = 40.0              # same rule as zone_context: a one-day OI jump this large on the rolled series is a roll, not positioning
BUILD_UP = {"LB": "Long build-up", "SC": "Short covering", "SB": "Short build-up", "LU": "Long unwinding"}


def _sessions_start(now: datetime, n: int) -> datetime:
    """09:00 IST on the n-th most recent trading day (today counts), from the trading calendar."""
    d, found = now.astimezone(IST).date(), []
    for _ in range(n * 2 + 14):
        kind = classify_day(d, "equity_in")
        if kind == TRADING or (kind == UNKNOWN and d.weekday() < 5):
            found.append(d)
            if len(found) == n:
                break
        d -= timedelta(days=1)
    return datetime.combine(found[-1] if found else d, dtime(9, 0), IST).astimezone(timezone.utc)


def _instrument_id(db: Session, symbol: str) -> Any:
    """The same row the board and the live refresh use, when the stock is stored under more than one row."""
    from app.services.zone_board import stock_ids
    return stock_ids(db, [symbol]).get(symbol.upper())


def _bars(db: Session, iid: Any, interval: str, start: datetime | None, limit: int | None = None) -> pd.DataFrame:
    q = (select(MarketBar.timestamp, *(cast(getattr(MarketBar, k), Float) for k in ("open", "high", "low", "close", "volume")))
         .where(MarketBar.instrument_id == iid, MarketBar.interval == interval, MarketBar.source == "dhan", MarketBar.is_synthetic.is_(False)))
    if start is not None:
        q = q.where(MarketBar.timestamp >= start)
    q = q.order_by(MarketBar.timestamp.desc())
    if limit:
        q = q.limit(limit)
    rows = db.execute(q).all()
    f = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"]).iloc[::-1].reset_index(drop=True)
    f["time"] = pd.to_datetime(f["time"], utc=True)
    f = f[(f[["open", "high", "low", "close"]] > 0).all(axis=1) & (f["high"] >= f["low"]) & (f["volume"] >= 0)]
    return f.reset_index(drop=True)


def _feed_minutes(db: Session, iid: Any, start: datetime, now: datetime) -> tuple[pd.DataFrame, pd.DataFrame]:
    """1-minute candles built from the live feed for one stock since ``start``: (finished minutes with a known volume, every minute up to now including the
    one still forming). The second is only used to draw the forming candle, never in the overlays."""
    from app.models.live_minute_bar import LiveMinuteBar as L
    cols = ["time", "open", "high", "low", "close", "volume"]
    rows = db.execute(select(L.minute, *(cast(getattr(L, k), Float) for k in ("open", "high", "low", "close", "volume")), L.complete)
                      .where(L.instrument_id == iid, L.minute >= start, L.minute <= now).order_by(L.minute)).all()
    f = pd.DataFrame(rows, columns=[*cols, "complete"])
    f["time"] = pd.to_datetime(f["time"], utc=True)
    f = f[(f[["open", "high", "low", "close"]] > 0).all(axis=1) & (f["high"] >= f["low"])]
    done = f[f["complete"].astype(bool) & f["volume"].notna()][cols].reset_index(drop=True)
    return done, f[cols].reset_index(drop=True)


def _merge_minutes(official: pd.DataFrame, feed: pd.DataFrame) -> pd.DataFrame:
    """Official Dhan minutes plus feed minutes for minutes Dhan has not stored yet; the official candle always wins."""
    if feed.empty:
        return official
    extra = feed[~feed["time"].isin(set(official["time"]))] if not official.empty else feed
    if extra.empty:
        return official
    return pd.concat([official, extra], ignore_index=True).sort_values("time", kind="stable").reset_index(drop=True)


def forming_candle(minutes: pd.DataFrame, done: pd.DataFrame, size: int, now: datetime) -> dict[str, Any] | None:
    """The candle of ``size`` minutes that is still forming at ``now``, from the minutes stored for it so far (feed minutes included), or None. Shown on the
    chart only: it is not in the candles list, the VWAP lines or the zones. Only drawn when it follows the last finished candle with no gap."""
    now_ist = now.astimezone(IST)
    rel = now_ist.hour * 60 + now_ist.minute - (9 * 60 + 15)
    if minutes.empty or not 0 <= rel < 375:
        return None
    start = pd.Timestamp(datetime.combine(now_ist.date(), dtime(9, 15), IST) + timedelta(minutes=rel // size * size)).tz_convert("UTC")
    if start > pd.Timestamp(datetime.combine(now_ist.date(), dtime(9, 15), IST)).tz_convert("UTC"):
        if done.empty or done["bar_end"].iloc[-1] != start:
            return None
    m = minutes[(minutes["time"] >= start) & (minutes["time"] <= pd.Timestamp(now))]
    if m.empty:
        return None
    v = m["volume"].dropna()
    return {"t": start.isoformat(), "o": px(float(m["open"].iloc[0])), "h": px(float(m["high"].max())), "l": px(float(m["low"].min())),
            "c": px(float(m["close"].iloc[-1])), "v": int(v.sum()) if len(v) else None}


def session_vwap(days: list[date], h: np.ndarray, l: np.ndarray, c: np.ndarray, v: np.ndarray) -> list[float | None]:
    """Volume-weighted typical price from each session's open; restarts when the IST date changes."""
    out: list[float | None] = []
    pv = vol = 0.0
    for i in range(len(c)):
        if i == 0 or days[i] != days[i - 1]:
            pv = vol = 0.0
        pv += (h[i] + l[i] + c[i]) / 3 * v[i]
        vol += v[i]
        out.append(pv / vol if vol > 0 else None)
    return out


def anchored_vwap(h: np.ndarray, l: np.ndarray, c: np.ndarray, v: np.ndarray, anchor: int) -> list[float | None]:
    out: list[float | None] = [None] * anchor
    pv = vol = 0.0
    for i in range(anchor, len(c)):
        pv += (h[i] + l[i] + c[i]) / 3 * v[i]
        vol += v[i]
        out.append(pv / vol if vol > 0 else None)
    return out


def build_up(close: np.ndarray, oi: list[float | None]) -> list[str | None]:
    """Each candle's price change against the previous close and its futures OI change: long build-up (up, OI up), short covering (up, OI down),
    short build-up (down, OI up), long unwinding (down, OI down). Unknown when either OI is missing or either change is exactly zero."""
    out: list[str | None] = [None]
    for i in range(1, len(close)):
        a, b = oi[i - 1], oi[i]
        dp = close[i] - close[i - 1]
        if a is None or b is None or a <= 0 or dp == 0 or b == a or abs(b - a) / a * 100 >= ROLL_JUMP_PCT:
            out.append(None)
            continue
        out.append(("LB" if b > a else "SC") if dp > 0 else ("SB" if b > a else "LU"))
    return out


def _near_future(db: Session, symbol: str, on: date) -> Any:
    return db.scalar(select(DerivativeContract.id).where(DerivativeContract.instrument_type == "FUTSTK", DerivativeContract.underlying_symbol == symbol.upper(),
                                                          DerivativeContract.expiry >= on, DerivativeContract.valid_to.is_(None))
                     .order_by(DerivativeContract.expiry).limit(1))


def _intraday_oi(db: Session, symbol: str, ends: pd.Series, start: datetime) -> tuple[list[float | None], str | None]:
    """Near-month futures OI as at each candle's close (the last stored 1-minute OI inside the candle). One contract only, so a roll never shows as a move."""
    if ends.empty:
        return [], None
    cid = _near_future(db, symbol, ends.iloc[-1].tz_convert(IST).date())
    if cid is None:
        return [None] * len(ends), "No near-month stock future is stored for this symbol."
    rows = db.execute(select(FuturesCandle1m.ts, FuturesCandle1m.open_interest).where(FuturesCandle1m.contract_id == cid, FuturesCandle1m.ts >= start,
                                                                                      FuturesCandle1m.open_interest.is_not(None)).order_by(FuturesCandle1m.ts)).all()
    if not rows:
        return [None] * len(ends), "No intraday futures OI is stored for this period."
    f = pd.DataFrame(rows, columns=["ts", "oi"])
    f["at"] = pd.to_datetime(f["ts"], utc=True) + pd.Timedelta(minutes=1)
    e = pd.DataFrame({"at": ends.reset_index(drop=True), "i": range(len(ends))})
    m = pd.merge_asof(e.sort_values("at"), f[["at", "oi"]].sort_values("at"), on="at", direction="backward", tolerance=pd.Timedelta(minutes=10))
    m = m.sort_values("i")
    return [None if pd.isna(x) else float(x) for x in m["oi"]], None


def _daily_oi(db: Session, symbol: str, days: list[date]) -> tuple[list[float | None], str | None]:
    sec = select(DerivativeContract.security_id).where(DerivativeContract.instrument_type == "FUTSTK", DerivativeContract.underlying_symbol == symbol.upper()).distinct()
    rows = db.execute(select(FuturesCandle1d.day, FuturesCandle1d.open_interest).where(FuturesCandle1d.security_id.in_(sec), FuturesCandle1d.series_kind == "provider_rolled",
                                                                                       FuturesCandle1d.expiry_code == 0, FuturesCandle1d.open_interest.is_not(None))
                      .where(FuturesCandle1d.day >= (days[0] if days else date.today()))).all()
    if not rows:
        return [None] * len(days), "No daily futures OI is stored for this symbol."
    by = {d: float(o) for d, o in rows}
    return [by.get(d) for d in days], None


def chart(db: Session, symbol: str, tf: str, direction: str, zone_time: str | None, now: datetime | None = None) -> dict[str, Any]:
    """Candles of one candle size with the overlays the zone chart draws. Intraday sizes come from stored 1-minute Dhan bars aggregated from the 09:15 open
    and, until Dhan's own candle is stored, 1-minute candles built from the live feed. The candle still forming is never in ``candles``; it is returned apart as
    ``forming`` for drawing only. The daily size comes from stored daily Dhan bars."""
    now = now or datetime.now(timezone.utc)
    tfm, n = TIMEFRAMES[tf]
    iid = _instrument_id(db, symbol)
    base: dict[str, Any] = {"symbol": symbol.upper(), "tf": tf, "candles": [], "forming": None, "vwap": [], "anchored_vwap": [], "anchor": None, "build_up": [], "build_up_note": None}
    if iid is None:
        base["note"] = "No stored bars for this symbol."
        return base
    if tfm:
        # count the sessions back from the newest stored minute, so a gap in the feed (a long weekend, a stale feed) still shows the last sessions there are
        newest = db.scalar(select(func.max(MarketBar.timestamp)).where(MarketBar.instrument_id == iid, MarketBar.interval == "1m", MarketBar.source == "dhan",
                                                                        MarketBar.timestamp <= now))
        if newest is None:
            base["note"] = "No completed candles are stored for this candle size."
            return base
        newest = newest if newest.tzinfo else newest.replace(tzinfo=timezone.utc)
        start = _sessions_start(newest, n)
        f1 = _bars(db, iid, "1m", start)
        done_feed, open_feed = _feed_minutes(db, iid, start, now)
        f1 = _merge_minutes(f1, done_feed)           # finished feed minutes fill in until Dhan's own candle for that minute is stored
        f1 = clip_opening_tick_wicks(f1, symbol.upper(), CFG) if not f1.empty else f1
        c = aggregate(f1, tfm, EQUITY_IN) if not f1.empty else pd.DataFrame()
        c = c[c["bar_end"] <= pd.Timestamp(now)] if not c.empty else c
        base["forming"] = forming_candle(_merge_minutes(f1, open_feed), c, int(tfm.rstrip("m")), now)
    else:
        c = _bars(db, iid, "1d", None, limit=n)
    if c.empty:
        base["note"] = "No completed candles are stored for this candle size."
        return base
    c = c.reset_index(drop=True)
    o, h, l, cl, v = (c[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close", "volume"))
    days = list(c["time"].dt.tz_convert(IST).dt.date)
    vw = session_vwap(days, h, l, cl, v) if tfm else [None] * len(cl)
    # anchor: the live zone's own candle when it is on this chart, else the lowest low (bullish) or highest high (bearish) of the latest session or 60 days
    anchor, rule = None, None
    if zone_time and tfm:
        zt = pd.Timestamp(zone_time)
        idx = np.flatnonzero((c["time"] <= zt).to_numpy())
        if len(idx) and zt < c["time"].iloc[idx[-1]] + pd.Timedelta(minutes=int(tfm.rstrip("m"))):
            anchor, rule = int(idx[-1]), "From the order block candle"
    if anchor is None:
        span = np.flatnonzero(np.array(days) == days[-1]) if tfm else np.arange(max(0, len(cl) - 60), len(cl))
        k = span[int(np.argmin(l[span]))] if direction == "bullish" else span[int(np.argmax(h[span]))]
        anchor, rule = int(k), ("From the session low" if direction == "bullish" else "From the session high") if tfm else ("From the 60-day low" if direction == "bullish" else "From the 60-day high")
    av = anchored_vwap(h, l, cl, v, anchor)
    if tfm:
        oi, note = _intraday_oi(db, symbol, c["bar_end"], start)
    else:
        oi, note = _daily_oi(db, symbol, days)
    bu = build_up(cl, oi)
    base.update({
        "candles": [{"t": c["time"].iloc[i].isoformat(), "o": px(o[i]), "h": px(h[i]), "l": px(l[i]), "c": px(cl[i]), "v": int(v[i])} for i in range(len(cl))],
        "vwap": [px(x) for x in vw], "anchored_vwap": [px(x) for x in av], "anchor": {"index": anchor, "rule": rule},
        "build_up": bu, "build_up_note": note if all(x is None for x in bu) else None,
        "source": "Dhan 1-minute bars, aggregated from the 09:15 open" if tfm else "Dhan daily bars",
    })
    return base


def _dec(x: Decimal | None) -> str | None:
    return None if x is None else format(Decimal(str(x)).normalize(), "f")


def max_pain(strikes: list[float], calls: list[int], puts: list[int]) -> int | None:
    """Index of the strike at which option buyers would be paid least at expiry (call and put OI weighted payout)."""
    if not strikes:
        return None
    best, best_pay = None, None
    for i, k in enumerate(strikes):
        pay = sum(c * max(0.0, k - s) + p * max(0.0, s - k) for s, c, p in zip(strikes, calls, puts))
        if best_pay is None or pay < best_pay:
            best, best_pay = i, pay
    return best


def option_walls(db: Session, symbol: str, spot: float | None, market_open: bool, now: datetime | None = None) -> dict[str, Any]:
    """Call and put open interest by strike from the newest stored option chain of the nearest expiry, with the biggest walls each side of price,
    max pain and the put/call OI ratio. ``stale`` when the snapshot is older than 15 minutes while the market is open, or from an earlier day."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(IST).date()
    snaps = db.execute(select(OptionChainSnapshot.id, OptionChainSnapshot.expiry, OptionChainSnapshot.captured_at, OptionChainSnapshot.underlying_price)
                       .where(OptionChainSnapshot.underlying_symbol == symbol.upper(), OptionChainSnapshot.expiry >= today,
                              OptionChainSnapshot.captured_at >= now - timedelta(days=CHAIN_LOOKBACK_DAYS))).all()
    if not snaps:
        return {"available": False, "note": "No option chain is stored for this stock in the last 7 days."}
    expiry = min(s[1] for s in snaps)
    sid, _, captured, under = max((s for s in snaps if s[1] == expiry), key=lambda s: s[2])
    captured = captured if captured.tzinfo else captured.replace(tzinfo=timezone.utc)
    rows = db.execute(select(OptionContract.strike, OptionContract.option_type, OptionQuote.open_interest, OptionQuote.previous_open_interest)
                      .join(OptionContract, OptionContract.id == OptionQuote.contract_id).where(OptionQuote.snapshot_id == sid)).all()
    by: dict[Decimal, dict[str, int | None]] = {}
    for k, t, oi, prev in rows:
        d = by.setdefault(Decimal(str(k)), {"c": None, "p": None, "cp": None, "pp": None})
        side = "c" if t.upper().startswith("C") else "p"
        d[side], d[side + "p"] = oi, prev
    keys = sorted(by)
    if not keys:
        return {"available": False, "note": "The newest option chain has no quotes that match the contract master."}
    price = float(under) if under is not None else spot
    if price is None:
        return {"available": False, "note": "No underlying price for the option chain."}
    centre = min(range(len(keys)), key=lambda i: abs(float(keys[i]) - price))
    keys = keys[max(0, centre - CHAIN_STRIKES_EACH_SIDE):centre + CHAIN_STRIKES_EACH_SIDE + 1]
    fk = [float(k) for k in keys]
    calls = [by[k]["c"] or 0 for k in keys]
    puts = [by[k]["p"] or 0 for k in keys]
    step = min((b - a for a, b in zip(fk, fk[1:])), default=0.0)

    def wall(above: bool, exclude: float | None = None) -> str | None:
        cand = [(calls[i] if above else puts[i], i) for i, k in enumerate(fk) if (k > price if above else k < price) and (exclude is None or abs(k - exclude) >= 2 * step)]
        cand = [x for x in cand if x[0] > 0]
        return _dec(keys[max(cand)[1]]) if cand else None
    cw, pw = wall(True), wall(False)
    cw2, pw2 = wall(True, float(cw) if cw else None), wall(False, float(pw) if pw else None)
    mp = max_pain(fk, calls, puts)
    age = (now - captured).total_seconds() / 60
    stale = captured.astimezone(IST).date() < today or (market_open and age > CHAIN_STALE_MINUTES)
    tc, tp = sum(calls), sum(puts)
    return {
        "available": True, "expiry": expiry.isoformat(), "captured_at": captured.isoformat(), "age_minutes": int(age), "stale": stale,
        "underlying_price": px(price), "step": _dec(Decimal(str(step))) if step else None,
        "strikes": [{"strike": _dec(k), "call_oi": by[k]["c"], "put_oi": by[k]["p"], "call_prev_oi": by[k]["cp"], "put_prev_oi": by[k]["pp"]} for k in keys],
        "call_wall": cw, "put_wall": pw, "call_wall_2": cw2, "put_wall_2": pw2, "max_pain": _dec(keys[mp]) if mp is not None else None,
        "pcr": pct(tp / tc, 2) if tc > 0 else None,
        "method": "Walls are the strikes with the most call OI above price and the most put OI below it; the second wall is at least two strikes away. "
                  "Max pain is the strike where option buyers would be paid least at expiry. OI change is OI now minus the previous session's close.",
    }


# --------------------------------------------------------------------------- eight-signal radar and six-signal score

SPOKES = ("oi", "options", "vwap", "profile", "rsi", "price_action", "calm", "room")
SPOKE_LABEL = {"oi": "Futures OI", "options": "Options", "vwap": "VWAP", "profile": "Volume profile", "rsi": "RSI", "price_action": "Price action",
               "calm": "Volatility calm", "room": "Room to next level"}
SCORE_PARTS = ("oi", "options", "vwap", "profile", "rsi", "price_action")    # the six that make the -10..+10 score, as Tredye's


def _clip(x: float) -> float:
    return float(max(-2.0, min(2.0, x)))


def rsi_wilder(close: np.ndarray, n: int = 14) -> float | None:
    if len(close) < n + 1:
        return None
    d = np.diff(close)
    up, dn = np.where(d > 0, d, 0.0), np.where(d < 0, -d, 0.0)
    au, ad = up[:n].mean(), dn[:n].mean()
    for i in range(n, len(d)):
        au, ad = (au * (n - 1) + up[i]) / n, (ad * (n - 1) + dn[i]) / n
    if au == 0 and ad == 0:
        return 50.0
    return 100.0 if ad == 0 else 100 - 100 / (1 + au / ad)


def _daily_atr(db: Session, iid: Any, session: date) -> float | None:
    f = _bars(db, iid, "1d", None, limit=20)
    f = f[f["time"].dt.tz_convert(IST).dt.date < session]
    if len(f) < 15:
        return None
    h, l, c = (f[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    tr = np.maximum.reduce([h[1:] - l[1:], np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])])
    return float(tr[-14:].mean())


def signals(db: Session, stock: dict[str, Any], oi_ctx: dict[str, Any] | None, chain: dict[str, Any] | None, session: date | None) -> dict[str, Any]:
    """Eight spokes on 0..100 (50 neutral, above 50 leans bullish), each from one stored input with a one-line reason. Each spoke is a component from -2 to +2
    mapped as 50 + 25 x component. A spoke with no data is None and is left out of every count. The six-signal score adds the six components and scales the
    sum to -10..+10 (x10/12 when all six are known; with fewer known, x10 over twice the number known). Conviction is the share of signal strength that
    agrees with the score's direction. The expected range is price +/- daily ATR(14) x the square root of the sessions to the option expiry (5 when none)."""
    d = stock["_detail"]
    cs = d["candles"]
    h = np.array([float(x["h"]) for x in cs]); l = np.array([float(x["l"]) for x in cs]); c = np.array([float(x["c"]) for x in cs])
    last = float(stock["last"])
    tr = np.maximum.reduce([h - l, np.abs(h - np.concatenate(([c[0]], c[:-1]))), np.abs(l - np.concatenate(([c[0]], c[:-1])))]) if len(c) else np.array([])
    atr5 = float(tr[-14:].mean()) if len(tr) >= 5 else None
    comp: dict[str, float | None] = dict.fromkeys(SPOKES)
    why: dict[str, str] = {}
    # futures OI: the four build-up groups from the day's OI change and price change
    oi = (oi_ctx or {}).get("oi") if stock.get("fno") else None
    day_chg = stock.get("day_change_pct")
    if oi and oi.get("current") and oi.get("change_pct") is not None and day_chg is not None and day_chg != 0:
        m = min(1.0, abs(oi["change_pct"]) / 5)
        up_oi = oi["change_pct"] > 0
        comp["oi"] = (2 * m if up_oi else 1 * m) if day_chg > 0 else (-2 * m if up_oi else -1 * m)
        why["oi"] = f"{BUILD_UP['LB' if day_chg > 0 and up_oi else 'SC' if day_chg > 0 else 'SB' if up_oi else 'LU']}: price {day_chg:+.2f}%, futures OI {oi['change_pct']:+.1f}%"
    else:
        why["oi"] = "Not in F&O" if not stock.get("fno") else "No current futures OI change stored"
    # options: put/call OI ratio of the nearest expiry
    if chain and chain.get("available") and not chain.get("stale") and chain.get("pcr") is not None:
        comp["options"] = _clip((chain["pcr"] - 1) * 2)
        why["options"] = f"Put/call OI ratio {chain['pcr']:.2f} ({'puts' if chain['pcr'] >= 1 else 'calls'} outweigh) for the {chain['expiry']} expiry"
    else:
        why["options"] = "Not in F&O" if not stock.get("fno") else ("Option chain is stale" if chain and chain.get("stale") else "No option chain stored")
    vw = stock.get("vwap")
    if vw is not None and atr5:
        dv = (last - float(vw)) / atr5
        comp["vwap"] = _clip(dv)
        why["vwap"] = f"Price {'above' if dv >= 0 else 'below'} VWAP {vw} by {abs(dv):.1f} x the 5-minute ATR"
    else:
        why["vwap"] = "No VWAP or ATR yet"
    prof = d.get("profile")
    if prof and atr5:
        dp = (last - float(prof["poc_price"])) / atr5
        comp["profile"] = _clip(dp)
        why["profile"] = f"Price {'above' if dp >= 0 else 'below'} today's busiest price {prof['poc_price']} by {abs(dp):.1f} x ATR"
    else:
        why["profile"] = "No volume profile yet"
    r = rsi_wilder(c)
    if r is not None:
        comp["rsi"] = _clip((r - 50) / 10)
        why["rsi"] = f"RSI(14) on 5-minute candles is {r:.0f}"
    else:
        why["rsi"] = "Fewer than 15 candles today"
    if len(c) >= 12 and atr5:
        y = c[-12:]
        slope = float(np.polyfit(np.arange(12), y, 1)[0])
        comp["price_action"] = _clip(slope * 12 / atr5 / 2)
        hh = int(np.sum(h[-12:][1:] > h[-12:][:-1])); hl = int(np.sum(l[-12:][1:] > l[-12:][:-1]))
        why["price_action"] = f"Last hour moved {slope * 12:+.2f} ({slope * 12 / atr5:+.1f} x ATR); {hh} of 11 candles made a higher high, {hl} a higher low"
    else:
        why["price_action"] = "Fewer than 12 candles today"
    # volatility calm: today's 5-minute ATR against the first hour's; calmer than the open reads as steadier (above 50)
    if len(tr) >= 24:
        early, late = float(tr[:12].mean()), float(tr[-12:].mean())
        if early > 0:
            ratio = late / early
            comp["calm"] = _clip((1 - ratio) * 4)
            why["calm"] = f"Last hour's candle range is {ratio:.2f} x the first hour's"
    why.setdefault("calm", "Not enough candles to compare")
    lv = d.get("levels") or {}
    res, sup = lv.get("resistance") or [], lv.get("support") or []
    if res and sup and atr5:
        up_room, dn_room = float(res[0]["price"]) - last, last - float(sup[0]["price"])
        if up_room > 0 and dn_room > 0:
            comp["room"] = _clip(float(np.log(up_room / dn_room)))
            why["room"] = f"{up_room / atr5:.1f} ATR up to resistance {res[0]['price']}, {dn_room / atr5:.1f} ATR down to support {sup[0]['price']}"
    why.setdefault("room", "No level on one side")
    spokes = [{"key": k, "label": SPOKE_LABEL[k], "value": None if comp[k] is None else round(50 + 25 * comp[k]), "component": None if comp[k] is None else round(comp[k], 2),
               "reason": why[k]} for k in SPOKES]
    parts = [comp[k] for k in SCORE_PARTS if comp[k] is not None]
    score = round(sum(parts) * 10 / (2 * len(parts)), 1) if parts else None
    agree = sum(abs(x) for x in parts if (x > 0) == ((score or 0) > 0) and x != 0)
    total = sum(abs(x) for x in parts)
    conviction = round(agree / total * 100) if total > 0 and score else None
    datr = _daily_atr(db, UUID(str(stock["instrument_id"])), session) if session else None
    rng = None
    if datr:
        sessions = 5
        if chain and chain.get("available"):
            exp = date.fromisoformat(chain["expiry"])
            k, dd = 0, session
            while dd < exp and k < 40:
                dd += timedelta(days=1)
                if classify_day(dd, "equity_in") == TRADING or (classify_day(dd, "equity_in") == UNKNOWN and dd.weekday() < 5):
                    k += 1
            sessions = max(1, k)
        half = datr * float(np.sqrt(sessions))
        rng = {"lo": px(last - half), "hi": px(last + half), "sessions": sessions, "daily_atr": px(datr), "to": chain["expiry"] if chain and chain.get("available") else None}
    return {"spokes": spokes, "score": score, "score_known": len(parts), "conviction": conviction, "range": rng,
            "method": "Each spoke maps one input to -2..+2 and shows 50 + 25 x that value, so 50 is neutral. The score adds the six order-flow spokes "
                      "(futures OI, options, VWAP, volume profile, RSI, price action) and scales the sum to -10..+10. A spoke with no data is left out, never counted as zero."}
