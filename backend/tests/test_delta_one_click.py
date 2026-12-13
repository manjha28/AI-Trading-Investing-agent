"""One-click Delta live switch, reset at start, simulated paper steps (owner, 30 Nov 2026). TEST DATA on a mocked transport; nothing leaves this process."""
from decimal import Decimal as D

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.delta_execution import service as live
from app.delta_execution.paper_steps import MockDeltaAdapter, paper_steps
from app.models import User, UserSession
from app.models.crypto_delta import CryptoForwardTest, DeltaLiveOrder
from app.models.delta_scanner import DeltaScanner
from app.models.execution import ExecutionAuditEvent
from tests.test_crypto_delta import _live_fixture, client, engine, login  # noqa: F401

BASE = "/api/v1/crypto-delta/live"



@pytest.fixture(autouse=True)
def _paper_record_passes(monkeypatch):
    """These tests cover the other live rules; the live gate (paper record first) has its own tests in test_live_gate.py."""
    from app.services import live_gate
    monkeypatch.setattr(live_gate, "dhan_test_block", lambda *_a, **_k: None)
    monkeypatch.setattr(live_gate, "delta_test_block", lambda *_a, **_k: None)

def _two_factor(engine, on=True):
    with Session(engine) as db:
        db.scalar(select(User)).two_factor_enabled = on
        for s in db.scalars(select(UserSession)):
            s.two_factor_verified = on
        db.commit()


def _setup(client, engine, monkeypatch, *, two_factor=True):
    headers = login(client, engine, "one@example.com")
    user_id, ft_id, _ = _live_fixture(engine, monkeypatch, armed=False)
    with Session(engine) as db:
        db.get(CryptoForwardTest, ft_id).execute_live = False
        db.commit()
    if two_factor:
        _two_factor(engine)
    return headers, user_id, ft_id


def _state(engine, user_id, ft_id):
    with Session(engine) as db:
        return live.get_state(db, user_id).armed, db.get(CryptoForwardTest, ft_id).execute_live


def test_one_request_arms_and_switches_that_test_on_and_only_that_one(client, engine, monkeypatch):
    headers, user_id, ft_id = _setup(client, engine, monkeypatch)
    with Session(engine) as db:
        first = db.get(CryptoForwardTest, ft_id)
        other = CryptoForwardTest(user_id=user_id, name="o", symbol="ETHUSD", resolution="15m", params=first.params, contracts=1, slippage_bps=D("5"),
                                  start_time=first.start_time, status="active", execute_live=True, created_at=first.created_at, updated_at=first.updated_at)
        db.add(other)
        db.commit()
        other_id = other.id
    got = client.put(f"{BASE}/tests/{ft_id}", headers=headers, json={"enabled": True})
    assert got.status_code == 200 and got.json()["status"]["execution"]["effective"]["state"] == "LIVE"
    assert _state(engine, user_id, ft_id) == (True, True) and _state(engine, user_id, other_id)[1] is False
    with Session(engine) as db:
        events = [e.payload.get("event") for e in db.scalars(select(ExecutionAuditEvent))]
        assert "Delta live execution ARMED by owner" in events and "per-test execute_live" in events

    off = client.put(f"{BASE}/tests/{ft_id}", headers=headers, json={"enabled": False})
    assert off.status_code == 200 and _state(engine, user_id, ft_id) == (False, False)


def test_turning_on_still_needs_two_factor_csrf_and_the_deployment_flag(client, engine, monkeypatch):
    headers, user_id, ft_id = _setup(client, engine, monkeypatch, two_factor=False)
    assert client.put(f"{BASE}/tests/{ft_id}", headers=headers, json={"enabled": True}).status_code == 403
    _two_factor(engine)
    assert client.put(f"{BASE}/tests/{ft_id}", json={"enabled": True}).status_code == 403          # no CSRF
    from app.config import settings
    monkeypatch.setattr(settings, "delta_live_execution_enabled", False)
    assert client.put(f"{BASE}/tests/{ft_id}", headers=headers, json={"enabled": True}).status_code == 409
    assert _state(engine, user_id, ft_id) == (False, False)


def test_the_header_toggle_picks_the_single_eligible_test(client, engine, monkeypatch):
    headers, user_id, ft_id = _setup(client, engine, monkeypatch)
    assert client.put(f"{BASE}/toggle", headers=headers, json={"enabled": True}).status_code == 200
    assert _state(engine, user_id, ft_id) == (True, True)
    assert client.put(f"{BASE}/toggle", headers=headers, json={"enabled": False}).status_code == 200
    assert _state(engine, user_id, ft_id) == (False, False)


def test_a_restart_turns_everything_off_and_is_audited(client, engine, monkeypatch):
    headers, user_id, ft_id = _setup(client, engine, monkeypatch)
    client.put(f"{BASE}/tests/{ft_id}", headers=headers, json={"enabled": True})
    with Session(engine) as db:
        assert live.reset_all_off(db) == 1
        assert live.reset_all_off(db) == 0
    assert _state(engine, user_id, ft_id) == (False, False)
    with Session(engine) as db:
        assert any(e.payload.get("why") == "application start" for e in db.scalars(select(ExecutionAuditEvent)))
        assert not list(db.scalars(select(DeltaScanner).where(DeltaScanner.execute_live.is_(True))))
        assert not list(db.scalars(select(DeltaLiveOrder)))


def test_the_kill_switch_still_disarms_and_switches_off(client, engine, monkeypatch):
    headers, user_id, ft_id = _setup(client, engine, monkeypatch)
    client.put(f"{BASE}/tests/{ft_id}", headers=headers, json={"enabled": True})
    assert client.post(f"{BASE}/disarm", headers=headers).status_code == 200
    assert _state(engine, user_id, ft_id) == (False, False)


@pytest.mark.parametrize("side,stop,target", [("sell", "101", "97"), ("buy", "99", "103")])
def test_paper_steps_are_marked_simulated_from_entry_to_read_back(side, stop, target):
    steps = paper_steps(side, D("100"), D("100"), D(stop), D(target))
    assert [s["step"] for s in steps] == ["entry", "fill", "bracket", "read_back"]
    assert all(s["ok"] and s["simulated"] for s in steps)


@pytest.mark.parametrize("adapter", [MockDeltaAdapter(refuse=True), MockDeltaAdapter(drop=True)])
def test_paper_steps_record_a_protection_failure(adapter):
    steps = paper_steps("sell", D("100"), D("100"), D("101"), D("97"), adapter)
    assert steps[-1]["step"] == "protection_failure" and steps[-1]["ok"] is False and steps[-1]["simulated"]


def test_the_delta_paper_pass_is_no_longer_inside_the_dhan_pass():
    import inspect

    from app import forward_test_scheduler as s
    assert "crypto_forward" not in inspect.getsource(s.run_pass) and "crypto_forward.run_pass" in inspect.getsource(s.run_paper_pass)


def test_a_telegram_alert_carries_the_message_and_is_off_without_settings(monkeypatch):
    import httpx
    from pydantic import SecretStr

    from app.config import settings
    from app.services import telegram

    sent = []
    transport = httpx.MockTransport(lambda r: (sent.append(r.content.decode()), httpx.Response(200, json={"ok": True}))[1])
    monkeypatch.setattr(settings, "telegram_bot_token", None)
    assert telegram.send("x", transport=transport) is False and not sent
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr("TEST-TOKEN"))
    monkeypatch.setattr(settings, "telegram_chat_id", "1")
    assert telegram.send("no stop on Delta", transport=transport) is True and "no stop on Delta" in sent[0]


def test_a_position_without_stop_or_target_is_closed_and_alerted(client, engine, monkeypatch):
    from tests.test_delta_protection import Filled
    from tests.test_delta_scanner_live import _place, _setup as scanner_setup

    messages = []
    monkeypatch.setattr(live, "_sleep", lambda _s: None)
    monkeypatch.setattr(live.telegram, "send", messages.append)
    _uid, sid = scanner_setup(engine, monkeypatch, execute_live=True, email="tg@example.com")
    _place(engine, sid, Filled([]))
    assert len(messages) == 1 and "WITHOUT stop/target" in messages[0] and "closed the position" in messages[0]


def test_the_live_test_enters_at_candle_close_and_leaves_no_waiting_stop_order():
    import inspect

    from app.crypto_delta import forward

    source = inspect.getsource(forward.run_once)
    assert "live.maybe_place(" in source and "sync_resting" not in source
