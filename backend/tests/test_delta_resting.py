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
        self.prices, self.queries, self.bracket_reply, self.bracket_appears = [], [], 200, True

    def handler(self, request):
        path, method = request.url.path, request.method
        ok = lambda result: httpx.Response(200, json={"success": True, "result": result})
        if method == "GET" and path.startswith("/v2/orders/"):
            return ok(self.orders[int(path.rsplit("/", 1)[1])])
        if method == "GET" and path == "/v2/tickers/BTCUSD" and self.prices:
            self.price = self.prices.pop(0)
        if method == "GET" and path == "/v2/orders":
            self.queries.append(request.url.query.decode())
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
        if path == "/v2/orders/bracket":
            if self.bracket_reply != 200:
                return httpx.Response(self.bracket_reply, json={"success": False, "error": {"code": "immediate_execution_stop_order"}})
            if self.bracket_appears:
                self.legs = [{"product_id": body["product_id"], "reduce_only": True, "stop_order_type": k} for k in ("stop_loss_order", "take_profit_order")]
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
    assert not any(k.startswith("bracket_") for k in body)           # Delta drops them on a stop order: added after the fill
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
    delta.bracket_appears = False                                     # only what `legs` says Delta holds
    with Session(engine) as db:
        live.protection_pass(db, delta.factory())
    status, response = _rows(setup)[0]
    assert status == "placed" and response["protection"] == expected
    assert bool(_closes(delta)) is (expected == "closed_unprotected")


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


# ── stop and target are added AFTER the fill (Delta drops bracket fields on a stop order, 30 Nov 2026) ──
def _buy(level, low, minutes=30):
    return {"buy": (D(level), D(low), datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=minutes)), "sell": None}


def _both_ways(setup):
    with Session(setup[0]) as db:
        ft = db.get(CryptoForwardTest, setup[2])
        ft.params = {**(ft.params or {}), "direction": 0}
        db.commit()


def _fill(setup, size):
    delta = setup[-1]
    next(iter(delta.orders.values())).update(unfilled_size=0, state="closed")
    delta.positions = [{"product_id": 27, "size": size}]


def _pass(setup):
    with Session(setup[0]) as db:
        live.protection_pass(db, setup[-1].factory())


def _brackets(delta):
    return [w[2] for w in delta.writes if w[1] == "/v2/orders/bracket"]


def _closes(delta):
    return [w[2] for w in delta.entries() if w[2].get("reduce_only")]


@pytest.mark.parametrize("side,alerts,size,stop,target", [("sell", ("99900", "100100"), -1, "100100", "99300"), ("buy", ("100100", "99900"), 1, "99900", "100700")])
def test_after_the_fill_the_stop_and_target_are_added_and_read_back(setup, side, alerts, size, stop, target):
    _both_ways(setup)
    _sync(setup, (_sell if side == "sell" else _buy)(*alerts))
    delta = setup[-1]
    assert delta.entries()[0][2]["side"] == side and not _brackets(delta)
    _fill(setup, size)
    _pass(setup)
    _pass(setup)                                                      # never added twice
    assert len(_brackets(delta)) == 1 and not _closes(delta)
    body = _brackets(delta)[0]
    assert body["stop_loss_order"] == {"order_type": "market_order", "stop_price": stop} and body["take_profit_order"]["stop_price"] == target
    assert _rows(setup)[0][1]["protection"] == "protected"
    assert all("states=open,pending" in q for q in delta.queries)     # untriggered legs are "pending" on Delta


@pytest.mark.parametrize("reply,appears", [(400, True), (200, False)])
def test_a_stop_that_never_reaches_delta_closes_the_position_and_says_why(setup, reply, appears):
    delta = setup[-1]
    delta.bracket_reply, delta.bracket_appears = reply, appears
    _sync(setup, _sell("99900", "100100"))
    _fill(setup, -1)
    _pass(setup)
    assert len(_closes(delta)) == 1 and _closes(delta)[0]["side"] == "buy"
    with Session(setup[0]) as db:
        row = db.scalar(select(DeltaLiveOrder))
        assert row.response["protection"] == "closed_unprotected" and "closed the position" in row.block_reason
        assert ("refused" if reply != 200 else "did not appear") in row.block_reason


def test_replay_11_50_the_trigger_was_passed_before_sending_so_it_is_skipped(setup):
    _both_ways(setup)
    delta = setup[-1]
    delta.prices = ["60009", "60052.5"]                              # read while deciding, then at the moment of sending
    _sync(setup, _buy("60015.5", "59919"))
    assert delta.entries() == []                                      # nothing sent, nothing chased
    with Session(setup[0]) as db:
        row = db.scalar(select(DeltaLiveOrder))
        assert row.status == "blocked" and row.block_reason.startswith("trigger already passed")


def test_replay_12_05_the_sell_that_filled_bare_now_gets_its_stop_and_target(setup):
    delta = setup[-1]
    delta.price = "60071"
    _sync(setup, _sell("60053.5", "60178.5"))
    assert not any(k.startswith("bracket_") for k in delta.entries()[0][2])
    delta.price = "60050"
    _fill(setup, -1)
    with Session(setup[0]) as db:
        live.watch_resting(db, delta.factory())                       # the every-second path
    body = _brackets(delta)[0]
    assert body["stop_loss_order"]["stop_price"] == "60178.5" and body["take_profit_order"]["stop_price"] == "59678.5"
    assert _rows(setup)[0][1]["protection"] == "protected" and not _closes(delta)


def test_cancelling_a_waiting_entry_touches_only_that_order(setup):
    engine, user_id, *_, delta = setup
    _sync(setup, _sell("99900", "100100"))
    entry_id = next(iter(delta.orders))
    with Session(engine) as db:
        live.disarm(db, user_id, client_factory=delta.factory())
    assert [w[2]["id"] for w in delta.writes if w[0] == "DELETE"] == [entry_id] and not _brackets(delta)


@pytest.mark.parametrize("hit,other,expected", [("take_profit_order", "stop_loss_order", "target_hit"), ("stop_loss_order", "take_profit_order", "stop_hit")])
def test_when_one_leg_fills_delta_cancels_the_other_and_the_outcome_says_which(hit, other, expected):
    leg = lambda i, kind, state, price: {"id": i, "product_id": 27, "bracket_order": True, "reduce_only": True, "stop_order_type": kind, "state": state,
                                         "average_fill_price": price, "created_at": "2026-11-30T03:20:01Z"}
    orders = [{"id": 1, "client_order_id": "c", "product_id": 27, "side": "sell", "state": "closed", "created_at": "2026-11-30T03:05:03Z"},
              leg(2, hit, "closed", "99"), leg(3, other, "cancelled", None)]
    fills = [{"order_id": 1, "size": 1, "price": "100", "commission": "0.1", "created_at": "2026-11-30T03:20:00Z"},
             {"order_id": 2, "size": 1, "price": "99", "commission": "0.1", "created_at": "2026-11-30T03:30:00Z"}]
    assert lifecycle.classify("c", orders, fills, [], False)["outcome"] == expected
