"""Resting stop entry (owner approval 30 Nov 2026). All prices and broker replies are TEST DATA on a mocked transport; nothing leaves this process."""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crypto_delta.candles import Candle
from app.delta_execution import client as dclient, lifecycle, service as live
from app.models.crypto_delta import CryptoForwardTest, DeltaLiveOrder
from tests.test_crypto_delta import _live_fixture, client, engine, login  # noqa: F401


class Delta:
    def __init__(self):
        self.price, self.positions, self.legs, self.orders, self.writes, self.next = "100000", [], [], {}, [], 900

    def handler(self, request):
        path, method = request.url.path, request.method
        ok = lambda result: httpx.Response(200, json={"success": True, "result": result})
        if method == "GET" and path.startswith("/v2/orders/"):
            return ok(self.orders[int(path.rsplit("/", 1)[1])])
        if method == "GET":
            live_orders = [o for o in self.orders.values() if o["state"] == "pending"]
            return ok({"/v2/wallet/balances": [{"asset_symbol": "USD", "available_balance": "100", "balance": "100"}], "/v2/positions/margined": self.positions,
                       "/v2/orders": live_orders + self.legs, "/v2/wallet/transactions": [], "/v2/tickers/BTCUSD": {"close": self.price}}[path])
        body = json.loads(request.content or b"{}")
        self.writes.append((method, path, body))
        if method == "POST" and path == "/v2/orders":
            self.next += 1
            self.orders[self.next] = {"id": self.next, "product_id": 27, "size": 1, "unfilled_size": 1, "state": "pending", "reduce_only": False}
            return ok({"id": self.next})
        if method == "DELETE":
            self.orders[body["id"]]["state"] = "cancelled"
        return ok({})

    def factory(self):
        return lambda: dclient.DeltaOrderClient(transport=httpx.MockTransport(self.handler))

    def entries(self):
        return [w for w in self.writes if w[:2] == ("POST", "/v2/orders")]


@pytest.fixture
def setup(client, engine, monkeypatch):
    monkeypatch.setattr(live, "_sleep", lambda _s: None)
    login(client, engine, "rest@example.com")
    user_id, ft_id, spec = _live_fixture(engine, monkeypatch, armed=True)
    now = datetime.now(timezone.utc)
    close = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 15)
    candles = [Candle(close - timedelta(minutes=15), D("100000"), D("100100"), D("99800"), D("100000"), D("1"))]
    return engine, user_id, ft_id, spec, candles, close + timedelta(seconds=3), Delta()


def _sync(setup, alerts):
    engine, _, ft_id, spec, candles, at, delta = setup
    with Session(engine) as db:
        live.sync_resting(db, db.get(CryptoForwardTest, ft_id), spec, alerts, candles, at, delta.factory())


def _rows(setup):
    with Session(setup[0]) as db:
        return [(r.status, r.response) for r in db.scalars(select(DeltaLiveOrder).order_by(DeltaLiveOrder.created_at))]


def _sell(level, high, minutes=30):
    return {"sell": (D(level), D(high), datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=minutes)), "buy": None}


def test_one_stop_entry_waits_at_the_alert_level_with_stop_and_target(setup):
    alerts = _sell("99900", "100100")
    _sync(setup, alerts)
    _sync(setup, alerts)                                              # same alert again: kept, not duplicated
    delta = setup[-1]
    assert len(delta.entries()) == 1
    body = delta.entries()[0][2]
    assert body["stop_order_type"] == "stop_loss_order" and body["stop_price"] == "99900" and body["side"] == "sell" and body["size"] == 1
    assert body["bracket_stop_loss_price"] == "100100" and body["bracket_take_profit_price"] == "99300"
    assert [s for s, _ in _rows(setup)] == ["resting"]


def test_a_new_alert_replaces_it_and_a_crossed_level_is_never_chased(setup):
    _sync(setup, _sell("99900", "100100", 45))
    _sync(setup, _sell("99950", "100100", 30))
    delta = setup[-1]
    assert [w[0] for w in delta.writes if w[1] == "/v2/orders"] == ["POST", "DELETE", "POST"]
    delta.price = "99000"                                             # already below the level: nothing new, the waiting one is withdrawn
    _sync(setup, _sell("99960", "100100", 15))
    assert len(delta.entries()) == 2 and [s for s, _ in _rows(setup)] == ["withdrawn", "withdrawn"]


@pytest.mark.parametrize("why", ["switch_off", "disarm"])
def test_switching_off_or_disarming_cancels_the_waiting_entry(setup, why):
    engine, user_id, ft_id, *_, delta = setup
    _sync(setup, _sell("99900", "100100"))
    with Session(engine) as db:
        if why == "disarm":
            live.disarm(db, user_id, client_factory=delta.factory())
        else:
            db.get(CryptoForwardTest, ft_id).execute_live = False
            db.commit()
            live.watch_resting(db, delta.factory())
    assert delta.writes[-1][0] == "DELETE" and [s for s, _ in _rows(setup)] == ["withdrawn"]


@pytest.mark.parametrize("legs,expected", [(["stop_loss_order", "take_profit_order"], "protected"), ([], "closed_unprotected")])
def test_a_triggered_entry_is_checked_for_its_stop_and_target(setup, legs, expected):
    engine, *_, delta = setup
    _sync(setup, _sell("99900", "100100"))
    order = next(iter(delta.orders.values()))
    order.update(unfilled_size=0, state="closed")
    delta.positions = [{"product_id": 27, "size": -1}]
    delta.legs = [{"product_id": 27, "reduce_only": True, "stop_order_type": t} for t in legs]
    with Session(engine) as db:
        live.protection_pass(db, delta.factory())
    status, response = _rows(setup)[0]
    assert status == "placed" and response["protection"] == expected
    assert delta.writes[-1][2].get("reduce_only") is (True if expected == "closed_unprotected" else False)


def test_a_held_position_means_nothing_waits(setup):
    delta = setup[-1]
    delta.positions = [{"product_id": 27, "size": -1}]
    _sync(setup, _sell("99900", "100100"))
    assert delta.writes == []


def test_outcome_finds_the_legs_of_an_entry_that_waited_before_filling():
    leg = lambda i, kind, state, price: {"id": i, "product_id": 27, "bracket_order": True, "reduce_only": True, "stop_order_type": kind, "state": state,
                                         "average_fill_price": price, "created_at": "2026-11-30T03:20:00.1Z"}
    orders = [{"id": 1, "client_order_id": "c", "product_id": 27, "side": "sell", "state": "closed", "created_at": "2026-11-30T03:05:03Z"},
              leg(2, "stop_loss_order", "closed", "101"), leg(3, "take_profit_order", "cancelled", None)]
    fills = [{"order_id": 1, "size": 1, "price": "100", "commission": "0.1", "created_at": "2026-11-30T03:20:00Z"},
             {"order_id": 2, "size": 1, "price": "101", "commission": "0.1", "created_at": "2026-11-30T03:30:00Z"}]
    got = lifecycle.classify("c", orders, fills, [], False)
    assert got["outcome"] == "stop_hit" and got["bracket_leg_ids"] == [2, 3]
