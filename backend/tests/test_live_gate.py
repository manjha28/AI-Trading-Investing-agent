"""Live gate: a strategy goes live only after a paper record of 100+ closed trades with net P&L after charges above zero.
All records below are test data written straight into the test database."""
from datetime import date, datetime, timezone
from decimal import Decimal as D

from sqlalchemy.orm import Session

from app.models import User
from app.models.crypto_delta import CryptoForwardTest
from app.models.forward_live import ForwardTest
from app.services import live_gate
from tests.test_crypto_delta import engine  # noqa: F401

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def test_record_rules():
    assert live_gate.record_block(None, None).startswith("No paper record yet")
    assert live_gate.record_block(99, "50").startswith("Only 99 closed paper trades")
    assert "loses money after charges" in live_gate.record_block(5417, "-2846.69", "₹")
    assert live_gate.record_block(100, "0") is not None
    assert live_gate.record_block(100, "0.01") is None


def test_scanner_uses_its_own_paper_run():
    assert live_gate.scanner_block(None) is not None
    assert live_gate.scanner_block({"trades": [{}] * 150, "total_net_pnl": "-3"}) is not None
    assert live_gate.scanner_block({"trades": [{}] * 150, "total_net_pnl": "3"}) is None


def _user(db: Session, email: str) -> User:
    user = User(email=email, password_hash="x", email_verified=True, created_at=T0)
    db.add(user)
    db.flush()
    return user


def _dhan(db, user, key, digest, trades, net):
    db.add(ForwardTest(user_id=user.id, name="t", strategy_key=key, definition={}, definition_hash=digest, instrument_ids=[], start_date=date(2026, 11, 23),
                       created_at=T0, updated_at=T0, snapshot={"summary": {"closed_trades": trades, "net_pnl": net}}))


def test_dhan_gate_reads_the_same_strategy_and_definition_only(engine):  # noqa: F811
    with Session(engine) as db:
        user, other = _user(db, "gate-a@example.com"), _user(db, "gate-b@example.com")
        _dhan(db, user, "five_ema_alert", "h1", 5417, "-2846.69")           # losing record of this exact strategy
        _dhan(db, user, "five_ema_alert", "h2", 500, "900")                 # different definition: does not count
        _dhan(db, other, "five_ema_alert", "h1", 500, "900")                # another user's record: does not count
        db.commit()
        reason = live_gate.dhan_test_block(db, user.id, "five_ema_alert", "h1")
        assert reason is not None and "5417 trades" in reason
        _dhan(db, user, "five_ema_alert", "h1", 140, "35.50")               # a second paper run of the same definition that is profitable
        db.commit()
        assert live_gate.dhan_test_block(db, user.id, "five_ema_alert", "h1") is None


def test_delta_gate_matches_candle_size_and_parameters(engine):  # noqa: F811
    with Session(engine) as db:
        user = _user(db, "gate-c@example.com")
        params = {"ema": 5, "rr": "3", "direction": -1, "stop_buffer_pct": "0"}
        def add(resolution, p, trades, net):
            db.add(CryptoForwardTest(user_id=user.id, name="t", symbol="BTCUSD", resolution=resolution, params=p, contracts=1, slippage_bps=D(5),
                                     start_time=T0, status="active", created_at=T0, updated_at=T0, snapshot={"summary": {"closed_trades": trades, "net_pnl": net}}))
        add("5m", params, 300, "12")                                         # profitable, but on 5m candles
        add("15m", {**params, "rr": "2"}, 300, "12")                         # profitable, but different reward-to-risk
        add("15m", params, 80, "4")                                          # right strategy, too few trades
        db.commit()
        assert live_gate.delta_test_block(db, user.id, "15m", params).startswith("Only 80 closed paper trades")
        assert live_gate.delta_test_block(db, user.id, "5m", {"ema": 5, "rr": 3, "direction": -1}) is None
