"""Paper forward test of the FROZEN 5 EMA short (study verdict B, 30 Nov 2026). PAPER ONLY.

Nothing here imports delta_execution: there is no order client, no live switch and no allowlist entry, so this cannot send an order.
The trade logic is the study's own functions (delta_lab.five_ema_close.orders and delta_lab.five_ema_final.actual), not a copy of the rules.
Only signal candles from 30 Nov 2026 count; earlier candles are read for the EMA warm-up. Do not change this file or the two study files while the
test runs: `code_hash()` is shown with the results and recorded in reports/five_ema_final/forward_test.md.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto_delta.candles import CandleDataError, sync_candles
from app.delta_lab import five_ema_close, five_ema_final
from app.models.crypto_delta import CryptoCandle, CryptoForwardTest
from app.models.five_ema_paper import FiveEmaFrozenSignal

SYMBOL, TARGETS = "BTCUSD", (5, 6)
START = datetime(2026, 11, 30, tzinfo=timezone.utc)
WARMUP = timedelta(days=1)
TAKER_WITH_GST = 0.0005 * 1.18
LABEL = "5 EMA short, frozen (Unproven)"
FROZEN_ON = "2026-11-30"
MIN_TRADES, REVIEW_AT = 100, 300
RULE = ("Review at 300 closed trades per variant. Bring it back only if net bps per trade (after fees and 1 bp entry slippage) is above zero AND still above "
        "zero without the best 10 trades. Otherwise retire it. Nothing is re-tuned before then.")
_last_bucket: int | None = None


def code_hash() -> str:
    """One fingerprint of this file and the two study files whose functions it runs."""
    digest = hashlib.sha256()
    for path in (Path(__file__), Path(five_ema_close.__file__), Path(five_ema_final.__file__)):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def build(frame: pd.DataFrame) -> tuple:
    """1-minute candles (t epoch seconds, o, h, l, c) -> the same tuple five_ema_close.load() gives the study, whole 5-minute candles only."""
    frame = frame[frame.t < (int(frame.t.iloc[-1]) + 60) // 300 * 300]                # drop the minutes of the 5-minute candle still forming
    m = frame.set_index(pd.to_datetime(frame.t, unit="s", utc=True))[["o", "h", "l", "c"]].astype(float)
    b = m.resample("5min").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna()
    tr = np.maximum(b.h - b.l, np.maximum((b.h - b.c.shift()).abs(), (b.l - b.c.shift()).abs()))
    b["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    b["ema"] = b.c.ewm(span=5, adjust=False).mean()
    mt, bt = m.index.as_unit("s").asi8, b.index.as_unit("s").asi8
    b["a"], b["z"] = np.searchsorted(mt, bt), np.searchsorted(mt, bt + 300)
    return m, mt, b, bt, np.empty(0, dtype=np.int64), np.empty(0)


def replay(frame: pd.DataFrame, rr: int, since: int) -> list[dict[str, Any]]:
    """Every signal whose candle opens at or after `since` and whose entry candle has completed: filled (closed or still open) or not."""
    data = build(frame)
    m, mt, b, bt = data[0], data[1], data[2], data[3]
    first = int(np.searchsorted(bt, since))
    plan = [o for o in five_ema_close.orders(b, "whole candle", "ema") if o[2] < 0]
    # the study holds one position at a time from the start of its data: here the forward test starts flat at `since`
    k_from = int(b.a.iat[first]) if first < len(b) else len(mt)
    trimmed = (m, mt, b.assign(z=np.where(np.arange(len(b)) < first, -1, b.z)), bt, data[4], data[5])
    trades = {}
    if k_from < len(mt):
        got = five_ema_final.actual(trimmed, rr)
        for t in got.itertuples():
            bar = int(np.searchsorted(bt, t.t, side="right")) - 1              # the 5-minute candle holding the entry minute
            if bar - 1 >= first:
                trades[bar - 1] = t
    h, low = m.h.to_numpy(), m.l.to_numpy()
    out, busy = [], -1
    for _first, _last, _side, s in plan:
        if s < first:
            continue
        level, stop = float(b.l.iat[s]), float(b.h.iat[s]) * 1.0005
        row: dict[str, Any] = {"signal_time": int(bt[s]), "entry_level": level, "stop": stop, "fill": None, "target": level - rr * (stop - level)}
        t = trades.get(s)
        if t is None:
            row["status"] = "position_open" if int(b.z.iat[s]) <= busy else "not_triggered"
            out.append(row)
            continue
        q, entry = int(t.exit), float(t.entry)
        target = entry - rr * (stop - entry)
        hit_stop = h[q] >= t.stop
        hit_target = q > t.k and low[q] <= target
        still_open = q == len(mt) - 1 and not hit_stop and not hit_target and q - t.k < five_ema_final.HOLD - 1
        busy = len(mt) if still_open else q
        row |= {"fill": entry, "target": target, "entry_time": int(mt[t.k])}
        if still_open:
            row["status"] = "open"
        else:
            price = entry * (1 - float(t.gross))
            gross = float(t.gross)
            fees = TAKER_WITH_GST * (1 + price / entry)                       # taker both ways, GST included
            row |= {"status": "closed", "exit_time": int(mt[q]), "exit_price": price, "exit_reason": "stop" if hit_stop else "target" if hit_target else "time",
                    "gross_bps": gross * 1e4, "net_bps_1": (gross - fees - 0.0001) * 1e4, "net_bps_2": (gross - fees - 0.0002) * 1e4, "r": gross / float(t.risk)}
        out.append(row)
    return out


def _dec(value: float | None, places: str) -> Decimal | None:
    return None if value is None else Decimal(repr(float(value))).quantize(Decimal(places))


def _when(value: int | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, timezone.utc)


def store(db: Session, user_id: UUID, rr: int, rows: list[dict[str, Any]]) -> int:
    variant = f"{rr}R"
    have = {int((r.signal_time if r.signal_time.tzinfo else r.signal_time.replace(tzinfo=timezone.utc)).timestamp()): r
            for r in db.scalars(select(FiveEmaFrozenSignal).where(FiveEmaFrozenSignal.user_id == user_id, FiveEmaFrozenSignal.variant == variant))}
    added = 0
    for row in rows:
        item = have.get(row["signal_time"])
        if item is not None and item.status != "open":
            continue                                                          # a finished signal is never rewritten
        if item is None:
            item = FiveEmaFrozenSignal(user_id=user_id, variant=variant, symbol=SYMBOL, signal_time=_when(row["signal_time"]))
            db.add(item)
            added += 1
        item.entry_level, item.stop_price = _dec(row["entry_level"], "0.0001"), _dec(row["stop"], "0.0001")
        item.fill_price, item.target_price = _dec(row.get("fill"), "0.0001"), _dec(row.get("target"), "0.0001")
        item.status, item.exit_reason = row["status"], row.get("exit_reason")
        item.entry_time, item.exit_time = _when(row.get("entry_time")), _when(row.get("exit_time"))
        item.exit_price = _dec(row.get("exit_price"), "0.0001")
        item.gross_bps, item.net_bps_1, item.net_bps_2 = (_dec(row.get(k), "0.000001") for k in ("gross_bps", "net_bps_1", "net_bps_2"))
        item.r_multiple = _dec(row.get("r"), "0.000001")
    db.commit()
    return added


def minute_frame(db: Session, now: datetime, transport: httpx.BaseTransport | None = None) -> pd.DataFrame | None:
    """Fetch the minutes not stored yet, then read only the columns needed (no ORM objects: this runs every five minutes)."""
    floor = START - WARMUP
    last = db.scalar(select(func.max(CryptoCandle.open_time)).where(CryptoCandle.symbol == SYMBOL, CryptoCandle.resolution == "1m", CryptoCandle.open_time >= floor))
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    since = max(floor, last - timedelta(minutes=5)) if last else floor
    sync_candles(db, SYMBOL, "1m", since, now, now=now, transport=transport)
    got = db.execute(select(CryptoCandle.open_time, CryptoCandle.open, CryptoCandle.high, CryptoCandle.low, CryptoCandle.close)
                     .where(CryptoCandle.symbol == SYMBOL, CryptoCandle.resolution == "1m", CryptoCandle.open_time >= floor).order_by(CryptoCandle.open_time)).all()
    if not got:
        return None
    return pd.DataFrame({"t": [int((r[0] if r[0].tzinfo else r[0].replace(tzinfo=timezone.utc)).timestamp()) for r in got],
                         "o": [float(r[1]) for r in got], "h": [float(r[2]) for r in got], "l": [float(r[3]) for r in got], "c": [float(r[4]) for r in got]})


def run_pass(db: Session, now: datetime | None = None, *, transport: httpx.BaseTransport | None = None, force: bool = False) -> int:
    """Once per completed 5-minute candle. Owners are the users who have a Delta forward test. Returns the signals added."""
    global _last_bucket
    now = now or datetime.now(timezone.utc)
    bucket = int(now.timestamp() - 20) // 300                                  # 20 s for Delta to publish the closed minute
    if not force and (bucket == _last_bucket or now < START):
        return 0
    users = list(db.scalars(select(CryptoForwardTest.user_id).distinct()))
    if not users:
        return 0
    try:
        frame = minute_frame(db, now, transport)
    except (CandleDataError, httpx.HTTPError):
        db.rollback()
        return 0                                                              # nothing is guessed; the next candle tries again
    if frame is None or len(frame) < 200:
        return 0
    _last_bucket = bucket
    added = 0
    for rr in TARGETS:
        rows = replay(frame, rr, int(START.timestamp()))
        for user_id in users:
            added += store(db, user_id, rr, rows)
    return added


def _pf(values: list[float]) -> float | None:
    loss = -sum(v for v in values if v < 0)
    return round(sum(v for v in values if v > 0) / loss, 3) if loss else None


def _without(values: list[float], best: int) -> float | None:
    rest = sorted(values)[: max(0, len(values) - best)]
    return round(sum(rest) / len(rest), 3) if rest else None


def summarise(rows: list[FiveEmaFrozenSignal]) -> dict[str, Any]:
    closed = [r for r in rows if r.status == "closed"]
    out: dict[str, Any] = {"signals": len(rows), "closed_trades": len(closed), "open": sum(r.status == "open" for r in rows),
                           "unfilled": sum(r.status in ("not_triggered", "position_open") for r in rows), "enough": len(closed) >= MIN_TRADES}
    if len(closed) < MIN_TRADES:
        return out
    gross, net, net2 = ([float(getattr(r, k)) for r in closed] for k in ("gross_bps", "net_bps_1", "net_bps_2"))
    mean = lambda v: round(sum(v) / len(v), 3)
    for name, v in (("gross", gross), ("net_1bp", net), ("net_2bp", net2)):
        out[name] = {"bps": mean(v), "profit_factor": _pf(v), "win_pct": round(100 * sum(x > 0 for x in v) / len(v), 1), "without_best_5": _without(v, 5)}
    out["net_1bp_without_best_10"] = _without(net, 10)
    return out
