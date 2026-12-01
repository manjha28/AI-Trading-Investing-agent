"""Dhan session: renewal rules, pasted web token, owner alerts, and the news linking rewrite. All tokens and rows here are test data."""
import base64
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import broker_adapters, dhan_token_keepalive as keepalive
from app.api import brokers
from app.broker_adapters import BrokerReconnectRequired, DhanAdapter
from app.models import BrokerCredential, Instrument, NewsItem
from app.news_ingestion import _link_nse_news
from tests.test_brokers import (clients, complete_broker_gate, csrf, encryption_key, register, test_engine,  # noqa: F401
                                two_factor_encryption_key)


def jwt(consumer: str, expires: datetime, client_id: str = "1000000001") -> str:
    claims = {"exp": int(expires.timestamp()), "tokenConsumerType": consumer, "dhanClientId": client_id}
    return "test." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".signature"


def later(hours: float) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def test_renewal_is_a_get_and_never_tried_for_login_button_tokens(monkeypatch):
    calls = []
    new = jwt("SELF", later(24))
    monkeypatch.setattr(broker_adapters, "_request", lambda method, url, **kw: calls.append(method) or {"accessToken": new})
    with pytest.raises(BrokerReconnectRequired):
        DhanAdapter().refresh_token({"access_token": jwt("APP", later(3)), "client_id": "1000000001"})
    assert calls == []
    tokens, expires = DhanAdapter().refresh_token({"access_token": jwt("SELF", later(3)), "client_id": "1000000001"})
    assert calls == ["GET"] and tokens["access_token"] == new and expires > later(23)


def test_web_token_is_checked_stored_and_never_echoed(clients, test_engine, encryption_key, monkeypatch):  # noqa: F811
    client = clients[0]
    register(client, "owner@example.com")
    complete_broker_gate(client, test_engine)
    monkeypatch.setattr(DhanAdapter, "get_profile", lambda self, token, tokens: {})
    monkeypatch.setattr(DhanAdapter, "enabled", property(lambda self: True))

    def post(token):
        return client.post("/api/v1/brokers/dhan/token", json={"access_token": token}, headers=csrf(client))

    assert client.post("/api/v1/brokers/dhan/token", json={"access_token": jwt("SELF", later(20))}).status_code == 403   # no CSRF
    for bad in (jwt("APP", later(20)), jwt("SELF", later(-1)), "x" * 40):
        reply = post(bad)
        assert reply.status_code == 422 and bad not in reply.text
    good = jwt("SELF", later(20))
    reply = post(good)
    assert reply.status_code == 200 and reply.json()["auto_renews"] is True and good not in reply.text
    with Session(test_engine) as db:
        stored = db.scalars(select(BrokerCredential)).one()
        assert good not in stored.encrypted_tokens and brokers.decrypt_tokens(stored.encrypted_tokens)["client_id"] == "1000000001"
    other = post(jwt("SELF", later(20), client_id="2000000002"))
    assert other.status_code == 409


def test_owner_is_told_once_before_and_once_after_expiry(clients, test_engine, encryption_key, monkeypatch):  # noqa: F811
    client = clients[0]
    register(client, "owner@example.com")
    complete_broker_gate(client, test_engine)
    sent: list[str] = []
    monkeypatch.setattr(keepalive, "engine", test_engine)
    monkeypatch.setattr(keepalive.telegram, "send", lambda text: sent.append(text) or True)
    expires = later(1)
    with Session(test_engine) as db:
        from app.models import User
        brokers._save_credential(db, db.scalar(select(User.id)), "dhan", {"access_token": jwt("APP", expires), "client_id": "1000000001"}, expires)
    keepalive.run_cycle()
    keepalive.run_cycle()
    assert len(sent) == 1 and "expires" in sent[0]
    keepalive.run_cycle(now=expires + timedelta(minutes=5))
    keepalive.run_cycle(now=expires + timedelta(minutes=35))
    assert len(sent) == 2 and "expired" in sent[1]


def test_nse_news_links_only_unambiguous_symbols(test_engine):  # noqa: F811
    with Session(test_engine) as db:
        def instrument(symbol, venue="NSE"):
            row = Instrument(symbol=symbol, venue=venue, display_name=symbol, asset_class="equity", currency="INR", country="IN", timezone="Asia/Kolkata", created_at=later(0))
            db.add(row)
            db.flush()
            return row
        wanted = instrument("TESTA")
        for index, symbol in enumerate(("testa", "NOSUCH")):
            db.add(NewsItem(source="nse", external_id=f"t{index}", headline="test", symbol_raw=symbol, published_at=later(-1), retrieved_at=later(0), raw_payload={}))
        db.commit()
        _link_nse_news(db)
        found = {row.symbol_raw: row.instrument_id for row in db.scalars(select(NewsItem))}
        assert found == {"testa": wanted.id, "NOSUCH": None}


SEED = "JBSWY3DPEHPK3PXP"          # a published example key, test data only


def test_hands_free_login_is_proven_before_storing_and_survives_reconnect(clients, test_engine, encryption_key, monkeypatch, caplog):  # noqa: F811
    client = clients[0]
    register(client, "owner@example.com")
    complete_broker_gate(client, test_engine)
    monkeypatch.setattr(DhanAdapter, "enabled", property(lambda self: True))
    monkeypatch.setattr(DhanAdapter, "get_profile", lambda self, token, tokens: {})
    issued = jwt("SELF", later(24))
    seen: list[dict] = []

    def fake_post(url, params=None, timeout=None):
        seen.append(params)
        body = {"accessToken": issued} if params["pin"] == "4321" else {"status": "error", "message": "Invalid PIN"}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(broker_adapters.httpx, "post", fake_post)

    def save(pin):
        return client.post("/api/v1/brokers/dhan/auto-login", json={"mpin": pin, "totp_secret": SEED, "client_id": "1000000001"}, headers=csrf(client))

    refused = save("9999")
    assert refused.status_code == 422 and "9999" not in refused.text and SEED not in refused.text
    with Session(test_engine) as db:
        assert db.scalars(select(BrokerCredential)).first() is None
    saved = save("4321")
    assert saved.status_code == 200 and "4321" not in saved.text.replace(saved.json()["expires_at"], "") and SEED not in saved.text
    assert len(seen[-1]["totp"]) == 6
    assert client.post("/api/v1/brokers/dhan/token", json={"access_token": jwt("SELF", later(20))}, headers=csrf(client)).status_code == 200
    with Session(test_engine) as db:
        stored = db.scalars(select(BrokerCredential)).one()
        assert SEED not in stored.encrypted_tokens and brokers.decrypt_tokens(stored.encrypted_tokens)["totp_secret"] == SEED
    row = next(b for b in client.get("/api/v1/brokers").json() if b["slug"] == "dhan")
    assert row["client_id"] == "1000000001" and row["auto_login"] is True and SEED not in client.get("/api/v1/brokers").text
    assert client.delete("/api/v1/brokers/dhan/auto-login", headers=csrf(client)).status_code == 204
    with Session(test_engine) as db:
        assert "totp_secret" not in brokers.decrypt_tokens(db.scalars(select(BrokerCredential)).one().encrypted_tokens)


def test_expired_session_logs_in_by_itself_and_stops_after_two_refusals(clients, test_engine, encryption_key, monkeypatch):  # noqa: F811
    client = clients[0]
    register(client, "owner@example.com")
    complete_broker_gate(client, test_engine)
    sent: list[str] = []
    monkeypatch.setattr(keepalive, "engine", test_engine)
    monkeypatch.setattr(keepalive.telegram, "send", lambda text: sent.append(text) or True)
    fresh = later(24)
    monkeypatch.setattr(keepalive, "dhan_pin_login", lambda *args: (jwt("SELF", fresh), fresh))
    old = later(-1)
    with Session(test_engine) as db:
        from app.models import User
        brokers._save_credential(db, db.scalar(select(User.id)), "dhan",
                                 {"access_token": jwt("APP", old), "client_id": "1000000001", "login_pin": "4321", "totp_secret": SEED}, old)
    assert keepalive.run_cycle()["renewed"] == 1 and sent == []

    calls: list[int] = []

    def refuse(*args):
        calls.append(1)
        raise BrokerReconnectRequired("Invalid PIN")

    monkeypatch.setattr(keepalive, "dhan_pin_login", refuse)
    for minutes in (0, 15, 30, 45):
        keepalive.run_cycle(now=fresh + timedelta(minutes=5 + minutes))
    assert len(calls) == 2
    assert any("switched off" in text for text in sent)


def test_login_url_secrets_never_reach_the_log():
    record = logging.LogRecord("httpx", logging.INFO, "x", 1, "HTTP Request: %s %s",
                               ("POST", "https://auth.dhan.co/app/generateAccessToken?dhanClientId=1&pin=4321&totp=123456"), None)
    broker_adapters._MaskDhanLogin().filter(record)
    assert "4321" not in record.getMessage() and "123456" not in record.getMessage()


def test_event_log_keeps_only_the_newest_ten_thousand(tmp_path):
    from app.delta_research.store import DeltaResearchStore

    path = tmp_path / "test.db"
    with DeltaResearchStore(path) as store:
        with store.connection:
            store.connection.executemany("INSERT INTO market_events (event_type,received_at,payload_json) VALUES ('test','2026-01-01','{}')", [()] * 10_005)
    with DeltaResearchStore(path) as store:
        store.save_event("test", {})
        low, high, count = store.connection.execute("SELECT MIN(id), MAX(id), COUNT(*) FROM market_events").fetchone()
        assert count == 10_000 and high == 10_006 and low == 7
