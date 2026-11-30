"""Order punching safety (owner approval 30 Nov 2026). All prices and broker replies are TEST DATA on a mocked transport; nothing leaves this process."""

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.delta_execution import client as dclient, policy, service as live
from app.models.crypto_delta import DeltaLiveOrder
from tests.test_crypto_delta import client, engine, login  # noqa: F401
from tests.test_delta_scanner_live import Broker, _place, _setup


class Filled(Broker):
    """The entry fills; `legs` are the reduce-only orders Delta holds afterwards."""
    def __init__(self, legs, last="99800", size=-1):
        super().__init__()
        self.legs, self.last, self.size, self.sent = legs, last, size, False

    def handler(self, request):
        path = request.url.path
        if request.method == "GET" and path == "/v2/orders/777":
            return httpx.Response(200, json={"success": True, "result": {"id": 777, "size": 1, "unfilled_size": 0, "state": "closed"}})
        if request.method == "GET" and self.sent and path == "/v2/positions/margined":
            return httpx.Response(200, json={"success": True, "result": [{"product_id": 27, "size": self.size}]})
        if request.method == "GET" and self.sent and path == "/v2/orders":
            return httpx.Response(200, json={"success": True, "result": [{"product_id": 27, "reduce_only": True, "stop_order_type": t} for t in self.legs]})
        if request.method == "POST" and path == "/v2/orders":
            self.sent = True
        return super().handler(request)


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(live, "_sleep", lambda _s: None)


def _row(engine):
    with Session(engine) as db:
        return db.scalar(select(DeltaLiveOrder).order_by(DeltaLiveOrder.created_at.desc()))


@pytest.mark.parametrize("last", ["200000", "1"])
def test_no_order_is_sent_when_price_is_already_past_the_stop_or_target(engine, monkeypatch, last):
    _uid, sid = _setup(engine, monkeypatch, execute_live=True, email=f"p{last}@example.com")
    broker = Filled([], last=last)
    status, _, reason = _place(engine, sid, broker)
    assert status == "blocked" and reason.startswith("live_price:")
    assert "/v2/orders" not in [w[1] for w in broker.writes]


def test_a_position_with_both_legs_is_left_alone(engine, monkeypatch):
    _uid, sid = _setup(engine, monkeypatch, execute_live=True, email="prot@example.com")
    broker = Filled(["stop_loss_order", "take_profit_order"])
    assert _place(engine, sid, broker)[0] == "placed"
    assert len(broker.writes) == 2                                   # leverage + entry, no close
    assert _row(engine).response["protection"] == "protected"


@pytest.mark.parametrize("legs", [[], ["take_profit_order"]])
def test_a_filled_position_missing_a_leg_is_closed_reduce_only(engine, monkeypatch, legs):
    _uid, sid = _setup(engine, monkeypatch, execute_live=True, email=f"bare{len(legs)}@example.com")
    broker = Filled(legs)
    _place(engine, sid, broker)
    close = broker.writes[-1]
    assert close[1] == "/v2/orders" and '"reduce_only":true' in close[2] and '"side":"buy"' in close[2] and len(broker.writes) == 3
    row = _row(engine)
    assert row.response["protection"] == "closed_unprotected" and "closed the position" in row.block_reason
    with Session(engine) as db:
        assert live.protection_pass(db, broker.factory()) == 0      # done: it is never closed twice


def test_an_unreadable_delta_never_triggers_a_close():
    class Row:
        delta_order_id, product_id, side, response, user_id = "777", 27, "sell", {"protection": "pending"}, None

    class DB:
        def commit(self): pass

    writes = []

    def handler(request):
        writes.append(request.method)
        return httpx.Response(500, json={})

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(settings, "delta_live_execution_enabled", True)
        mp.setattr(settings, "delta_api_key", SecretStr("k"))
        mp.setattr(settings, "delta_api_secret", SecretStr("s"))
        mp.setattr(policy, "environment_block", lambda: None)
        mp.setattr(live, "_sleep", lambda _s: None)
        row = Row()
        assert live.confirm_protection(DB(), row, lambda: dclient.DeltaOrderClient(transport=httpx.MockTransport(handler))) == "unknown"
    assert set(writes) == {"GET"} and row.response["protection"] == "pending"


def test_the_general_pass_leaves_live_tests_to_the_fast_loop(engine, monkeypatch):
    from app.delta_scanner import service as scanner

    _setup(engine, monkeypatch, execute_live=True, email="route@example.com")
    ran = []
    monkeypatch.setattr(scanner, "run_once", lambda db, sc, now=None, **_: ran.append(sc.execute_live))
    from datetime import datetime, timezone
    from app.delta_execution import live_loop
    with Session(engine) as db:
        assert scanner.run_pass(db, datetime.now(timezone.utc))["ran"] == 0
        assert live_loop.run_live_pass(db) == 1 and ran == [True]
