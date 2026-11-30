"""Paper forward test of EPES VERSION A (strict). PAPER ONLY, and ahead of any research verdict (owner's instruction, 30 Nov 2026).

Nothing here imports delta_execution: no order client, live switch or allowlist entry. Detection, entry, exits, costs and filters are the frozen
research functions of delta_lab.epes (detect, run_event, trade), which this file does not modify. Every definition, timeframe and exit of version A is
tracked, so no combination is chosen before results exist. Only pump events from START count.
"""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crypto_delta import failed_breakout_paper as feed
from app.delta_lab import epes
from app.models.crypto_delta import CryptoForwardTest
from app.models.crypto_paper import CryptoPaperSignal

START = datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)           # pump events from here count
PREFIX = "epesA"
LABEL = "EPES version A (strict), paper only, no verdict yet"
FROZEN_ON = "2026-11-30"
HISTORY_DAYS, WATCH = 45, pd.Timedelta("250h")                        # entries up to 72 h after an event, held up to 7 days
RULE = ("Paper tracking ahead of the research verdict. Nothing here can be promoted on its own: if the research (training, validation, holdout) does not pass "
        "version A, this test is retired whatever it shows.")
_last_hour: int | None = None


def code_hash() -> str:
    digest = hashlib.sha256()
    for path in (Path(__file__), Path(epes.__file__)):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def assemble(symbol: str, p: dict, m15: pd.DataFrame, fund: pd.DataFrame | None, oi: pd.DataFrame | None) -> dict | None:
    """The dictionary epes.load() builds from files, from frames instead (same keys, same time conventions; checked by a test)."""
    m15 = m15[["o", "h", "l", "c", "v"]].astype(float)
    if not (m15.v > 0).any():
        return None
    m15 = m15[: m15.index[m15.v > 0][-1]]
    if len(m15) < 400:
        return None
    interval = p["interval_h"]
    f8 = pd.Series(dtype=float) if fund is None else pd.Series(fund.c.to_numpy(float) * 8 / interval, index=fund.index + epes.H).dropna()
    q = pd.Series(dtype=float) if oi is None else pd.Series(oi.c.to_numpy(float), index=oi.index + epes.H)
    q = q[q > 0]
    h1 = epes.resample(m15, 60)
    pct90 = f8.rolling(720, min_periods=720).quantile(0.90).shift(1)
    return {"symbol": symbol, "cv": p["cv"], "interval": interval, "expired": p.get("expired", False), "m15": m15, "h1": h1, "f8": f8, "f90": pct90, "q": q,
            "usd1h": h1.v * p["cv"] * h1.c, "usd15": m15.v * p["cv"] * m15.c, "tf": {k: epes.indicators(epes.resample(m15, m)) for k, m in epes.TFS.items()}}


def recent_events(events: dict, now: pd.Timestamp) -> list[tuple[str, pd.Timestamp]]:
    return [(name, e["T"]) for name, evs in events.items() for e in evs if e["T"] >= START and now - e["T"] <= WATCH]


def rows_for(x: dict, btc: pd.Series, now: pd.Timestamp) -> list[dict[str, Any]]:
    """One row per detected event, and one per (event, timeframe, exit) once version A has entered."""
    out: list[dict[str, Any]] = []
    for name, T in recent_events(epes.detect(x), now):
        out.append({"strategy": f"{PREFIX}:{name}:event", "signal_time": T, "status": "not_triggered", "level": 0.0, "stop": 0.0})
        for tf in epes.TFS:
            result = epes.run_event(x, T, tf, btc, np.random.default_rng(1))             # the generator only feeds the research benchmarks, unused here
            entry = result.get("entries", {}).get("A")
            if not entry:
                continue
            for exit_name in epes.EXITS:
                t = epes.trade(result["ev"], entry["i"], entry["stop"], entry["level"], exit_name)
                if not t:
                    continue
                row = {"strategy": f"{PREFIX}:{name}:{tf}:{exit_name}", "signal_time": t["entry_t"], "level": entry["level"], "stop": t["stop"], "fill": t["entry"]}
                if t["reason"] in ("data_end", "delisted"):
                    row["status"] = "open"
                else:
                    row |= {"status": "closed", "exit_time": t["exit_t"], "exit_price": t["exit"], "exit_reason": t["reason"], "net_bps": t["net_pct"] * 100,
                            "gross_bps": (t["net_pct"] + t["fees_pct"] + t["slip_pct"] - t["funding_pct"]) * 100}
                out.append(row)
    return out


def _dec(value: float | None, places: str = "0.00000001") -> Decimal | None:
    return None if value is None else Decimal(repr(float(value))).quantize(Decimal(places))


def _utc(value) -> datetime | None:
    if value is None:
        return None
    value = value.to_pydatetime() if hasattr(value, "to_pydatetime") else value
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def store(db: Session, owner, symbol: str, rows: list[dict[str, Any]]) -> int:
    have = {(r.strategy, _utc(r.signal_time)): r for r in db.scalars(select(CryptoPaperSignal).where(CryptoPaperSignal.user_id == owner, CryptoPaperSignal.symbol == symbol,
                                                                                                      CryptoPaperSignal.strategy.startswith(PREFIX)))}
    added = 0
    for row in rows:
        key = (row["strategy"], _utc(row["signal_time"]))
        item = have.get(key)
        if item is not None and item.status != "open":
            continue
        if item is None:
            item = CryptoPaperSignal(user_id=owner, strategy=row["strategy"], symbol=symbol, signal_time=key[1])
            db.add(item)
            have[key] = item
            added += 1
        item.status, item.entry_level, item.stop_price, item.fill_price = row["status"], _dec(row["level"]), _dec(row["stop"]), _dec(row.get("fill"))
        item.entry_time = key[1] if row.get("fill") is not None else None
        item.exit_time, item.exit_price, item.exit_reason = _utc(row.get("exit_time")), _dec(row.get("exit_price")), row.get("exit_reason")
        item.gross_bps, item.net_bps = _dec(row.get("gross_bps"), "0.000001"), _dec(row.get("net_bps"), "0.000001")
    db.commit()
    return added


def _series(client: httpx.Client, symbol: str, resolution: str, start: int, end: int) -> pd.DataFrame | None:
    step = {"15m": 900, "1h": 3600}[resolution]
    rows: list = []
    for a in range(start, end, 1990 * step):
        rows += feed._get(client, "/v2/history/candles", {"symbol": symbol, "resolution": resolution, "start": a, "end": min(a + 1990 * step, end)})
    return feed.frame(rows, end, step)


def run_pass(db: Session, now: datetime | None = None, *, transport: httpx.BaseTransport | None = None, force: bool = False) -> int:
    """Once an hour. Cheap first look: hourly candles for every coin; only coins with a recent event get the full data."""
    global _last_hour
    now = now or datetime.now(timezone.utc)
    hour = int(now.timestamp() - 90) // 3600
    if not force and (hour == _last_hour or now < START):
        return 0
    owner = db.scalar(select(CryptoForwardTest.user_id))
    if owner is None:
        return 0
    stamp, when = int(now.timestamp()), pd.Timestamp(now)
    since = stamp - HISTORY_DAYS * 86400
    open_symbols = set(db.scalars(select(CryptoPaperSignal.symbol).where(CryptoPaperSignal.user_id == owner, CryptoPaperSignal.strategy.startswith(PREFIX), CryptoPaperSignal.status == "open")))
    with httpx.Client(timeout=30, transport=transport, headers={"User-Agent": "FinByteNexus/1.0 (research)"}) as client:
        prods = feed.products(client, now.strftime("%Y-%m-%d"))

        def screen(symbol: str) -> tuple[str, bool]:
            if symbol in open_symbols:
                return symbol, True
            try:
                h1 = _series(client, symbol, "1h", since, stamp)
                return symbol, h1 is not None and len(h1) >= 100 and bool(recent_events(epes.detect({"h1": h1}), when))
            except (httpx.HTTPError, ValueError):
                return symbol, False

        with ThreadPoolExecutor(5) as pool:
            wanted = [s for s, yes in pool.map(screen, sorted(prods)) if yes]
        added = 0
        if wanted:
            btc_15 = _series(client, "BTCUSD", "15m", stamp - 6 * 86400, stamp)
            h1 = epes.resample(btc_15, 60)
            btc = h1.c / h1.c.reindex(h1.index - 24 * epes.H).to_numpy() - 1
            btc.index = btc.index + epes.H
            for symbol in wanted:
                try:
                    m15 = _series(client, symbol, "15m", since, stamp)
                    fund = _series(client, f"FUNDING:{symbol}", "1h", since, stamp)
                    oi = _series(client, f"OI:{symbol}", "1h", stamp - 12 * 86400, stamp)
                except (httpx.HTTPError, ValueError):
                    continue
                x = None if m15 is None else assemble(symbol, prods[symbol], m15, fund, oi)
                if x is not None:
                    added += store(db, owner, symbol, rows_for(x, btc, when))
    _last_hour = hour
    return added


def summarise(rows: list[CryptoPaperSignal]) -> dict[str, Any]:
    events = [r for r in rows if r.strategy.endswith(":event")]
    trades = [r for r in rows if not r.strategy.endswith(":event")]
    by_exit = []
    for name in epes.EXITS:
        mine = [r for r in trades if r.strategy.endswith(f":{name}")]
        closed = [r for r in mine if r.status == "closed"]
        row: dict[str, Any] = {"exit": name, "closed": len(closed), "open": len(mine) - len(closed)}
        if len(closed) >= 30:
            row |= {"gross_bps": round(sum(float(r.gross_bps) for r in closed) / len(closed), 2), "net_bps": round(sum(float(r.net_bps) for r in closed) / len(closed), 2),
                    "win_pct": round(100 * sum(float(r.net_bps) > 0 for r in closed) / len(closed), 1)}
        by_exit.append(row)
    return {"events": len({(r.symbol, r.signal_time) for r in events}), "coins_with_events": len({r.symbol for r in events}),
            "entries": len({(r.symbol, r.signal_time, r.strategy.rsplit(":", 1)[0]) for r in trades}), "by_exit": by_exit}
