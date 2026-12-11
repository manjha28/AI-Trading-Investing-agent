"""Order-block Telegram watcher: candle-boundary sleep timing, and the liquidity/tradeability gate
added to one_pass so an alert only fires for a zone the board itself would call tradeable."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Instrument, MarketBar
from app.research.order_block_alerts import watch
from app.services.zone_board import IST

NOW = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)


def test_seconds_until_next_candle_close_is_always_bounded_and_aligned_to_a_5_minute_boundary():
    # Exactly on a boundary: a full candle away, plus the buffer.
    on_boundary = datetime(2026, 11, 20, 4, 30, 0, tzinfo=timezone.utc)  # 10:00:00 IST
    assert watch.seconds_until_next_candle_close(on_boundary) == pytest.approx(300 + 15)
    # One second into a candle: almost a full candle still owed, plus the buffer.
    one_second_in = datetime(2026, 11, 20, 4, 30, 1, tzinfo=timezone.utc)
    assert watch.seconds_until_next_candle_close(one_second_in) == pytest.approx(299 + 15)
    # One second before the next close: the shortest possible wait, plus the buffer.
    one_second_before = datetime(2026, 11, 20, 4, 34, 59, tzinfo=timezone.utc)
    assert watch.seconds_until_next_candle_close(one_second_before) == pytest.approx(1 + 15)
    # Always within (buffer, candle+buffer] - never unbounded, never negative.
    for minute in range(60):
        for second in (0, 17, 44, 59):
            t = datetime(2026, 11, 20, 4, minute, second, tzinfo=timezone.utc)
            s = watch.seconds_until_next_candle_close(t)
            assert 15 < s <= 315


def arrays(rows):
    a = np.array(rows, dtype=float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4]


def quiet(n, price=100.0):
    out = []
    for i in range(n):
        o, c = (price, price + 0.2) if i % 2 else (price + 0.2, price)
        out.append((o, price + 0.6, price - 0.4, c, 1000.0))
    return out


def with_zone(after, impulse_volume=3000.0):
    """20 quiet candles, a red candle (99-100), a big green impulse, then ``after`` - same shape test_zone_board.py uses."""
    return quiet(20) + [(100.0, 100.2, 98.8, 99.0, 1000.0), (99.0, 103.2, 98.9, 103.0, impulse_volume)] + after


def candles_frame(rows: list[tuple[float, float, float, float, float]]) -> pd.DataFrame:
    """rows -> a 5-minute-candle DataFrame whose LAST row sits at real "now" (one_pass calls
    datetime.now(IST) directly, not injectable), so the synthetic impulse lands on today's real date."""
    anchor = datetime.now(timezone.utc)
    n = len(rows)
    times = [anchor - timedelta(minutes=5 * (n - 1 - i)) for i in range(n)]
    o, h, l, c, v = arrays(rows)
    return pd.DataFrame({"time": pd.to_datetime(times, utc=True), "open": o, "high": h, "low": l, "close": c, "volume": v})


@pytest.fixture
def db():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    with Session(e) as s:
        yield s
    Base.metadata.drop_all(e)
    e.dispose()


def _seed_instrument(db: Session, symbol: str) -> Instrument:
    inst = Instrument(id=uuid4(), symbol=symbol, display_name=symbol, asset_class="equity", venue="NSE",
                       currency="INR", country="IN", timezone="Asia/Kolkata", created_at=NOW, is_synthetic=False)
    db.add(inst)
    db.commit()
    return inst


def _seed_daily_bars(db: Session, inst: Instrument, closes_and_turnover_cr: list[float]) -> None:
    """20 daily bars whose close*volume averages to roughly the given crore figure (crude but deterministic)."""
    for i, turnover_cr in enumerate(closes_and_turnover_cr):
        ts = NOW - timedelta(days=len(closes_and_turnover_cr) - i)
        close = Decimal("100.00")
        volume = Decimal(str(turnover_cr * 1e7)) / close  # crore INR / price = share volume
        db.add(MarketBar(instrument_id=inst.id, interval="1d", timestamp=ts, open=close, high=close, low=close,
                          close=close, volume=volume, source="dhan", is_synthetic=False, retrieved_at=ts))
    db.commit()


def test_one_pass_does_not_alert_a_zone_the_board_would_call_untradeable_for_thin_turnover(db, monkeypatch):
    """Same zone, same distance - only the stock's liquidity differs. Illiquid (below CFG.min_adtv_crore)
    must be suppressed; liquid must fire. This is the gate added to meet the board's own tradeable bar."""
    inst = _seed_instrument(db, "THINCO")
    frame = candles_frame(with_zone(quiet(5, 101.5)))
    monkeypatch.setattr(watch, "load_1m", lambda *a, **k: pd.DataFrame({"time": [NOW], "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1.0]}))
    monkeypatch.setattr(watch, "aggregate", lambda *a, **k: frame)

    _seed_daily_bars(db, inst, [1.0] * 20)  # far below CFG.min_adtv_crore -> untradeable -> no alert
    found_illiquid = watch.one_pass(db, [inst], fno_set=set(), send=False)
    assert found_illiquid == 0

    inst2 = _seed_instrument(db, "LIQCO")
    _seed_daily_bars(db, inst2, [50.0] * 20)  # comfortably above the floor -> tradeable -> alerts
    found_liquid = watch.one_pass(db, [inst2], fno_set=set(), send=False)
    assert found_liquid == 1
