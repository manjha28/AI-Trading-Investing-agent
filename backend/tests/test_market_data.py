import asyncio
import base64
import json
import logging
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
import pytest
import time_machine
from fastapi.testclient import TestClient
from fastapi import HTTPException
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.websockets import WebSocketDisconnect

from app.api.market_data import (
    DhanMarketDataProvider,
    MarketDataSourceOption,
    MarketDataProviderChain,
    ProviderCircuitBreaker,
    ReasonCategory,
    get_market_data_provider,
    market_data_provider_for_user,
    _default_market_data_source,
    _resolve_provider_candidate,
)
from app.api import auth, brokers, market_data
from app import broker_adapters
from app.broker_adapters import BrokerReconnectRequired, DhanAdapter
from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.market_data import (
    HistoricalBar,
    InstrumentCandidate,
    MarketDataProviderError,
)
from app.models import (
    CorporateAction,
    ValuationProviderInput,
    BrokerMirror,
    BrokerCredential,
    InstrumentProviderIdentifier,
    Instrument,
    MarketBar,
    MarketDataSync,
    MarketDataSyncAttempt,
    MarketQuote,
    UserMarketDataSettings,
    UserSession,
    WatchlistInstrument,
)
from app.security import hash_token
from app.services.price_freshness import VenueSession
from app.provider_adapters import AngelOneProvider, BinanceProvider, DeltaExchangeProvider, UpstoxProvider
from market_data_fixtures import RecordedMarketDataProvider


def _test_dhan_access_token() -> str:
    payload = base64.urlsafe_b64encode(json.dumps({
        "exp": int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())
    }).encode()).decode().rstrip("=")
    return f"header.{payload}.signature"


def prepare_dhan_quote(client: TestClient, test_engine, monkeypatch) -> None:
    monkeypatch.setattr(settings, "broker_dhan_enabled", True)
    monkeypatch.setattr(settings, "dhan_api_key", SecretStr("test-api-key"))
    monkeypatch.setattr(settings, "dhan_api_secret", SecretStr("test-api-secret"))
    monkeypatch.setattr(
        settings,
        "dhan_redirect_uri",
        "https://app.example.com/api/v1/brokers/dhan/callback",
    )
    monkeypatch.setattr(
        settings, "broker_encryption_key", SecretStr(Fernet.generate_key().decode())
    )
    session_token = client.cookies.get("session_token")
    with Session(test_engine) as session:
        user_session = session.scalar(
            select(UserSession).where(
                UserSession.token_hash == hash_token(session_token)
            )
        )
        assert user_session is not None
        now = datetime.now(timezone.utc)
        session.add(
            BrokerCredential(
                user_id=user_session.user_id,
                broker="dhan",
                encrypted_tokens=brokers.encrypt_tokens({
                    "access_token": _test_dhan_access_token(),
                    "client_id": "test-client-id",
                }),
                expires_at=now + timedelta(hours=1),
                connected_at=now,
            )
        )
        session.commit()


def use_dhan_market_data_provider() -> None:
    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [
            DhanMarketDataProvider(
                DhanAdapter(),
                {"access_token": _test_dhan_access_token(), "client_id": "test-client-id"},
            )
        ]
    )


@pytest.fixture
def test_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def client(test_engine) -> Iterator[TestClient]:
    def override_get_db():
        with Session(test_engine) as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_market_data_provider] = RecordedMarketDataProvider
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def reset_provider_circuit_breaker(monkeypatch) -> None:
    monkeypatch.setattr(
        market_data,
        "_provider_circuit_breaker",
        ProviderCircuitBreaker(threshold=3, cooldown_seconds=30),
    )


def test_missing_market_settings_table_reports_migration_command() -> None:
    class UndefinedTableError(Exception):
        sqlstate = "42P01"

    class MissingSettingsSession:
        def get(self, model, key):
            raise ProgrammingError(
                "SELECT user_market_data_settings",
                {},
                UndefinedTableError(),
            )

    with pytest.raises(HTTPException) as error:
        market_data_provider_for_user(MissingSettingsSession(), uuid4())

    assert error.value.status_code == 503
    assert error.value.detail == {
        "code": "database_migration_required",
        "message": "Database migrations are pending. Run `alembic upgrade head` from the backend directory.",
    }


def test_saved_provider_preference_does_not_reorder_fixed_fallback_priority(
    test_engine, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "market_data_providers", "angel_one,dhan,yfinance")
    sources = [
        MarketDataSourceOption(
            name=name,
            label=name,
            available=True,
            status="connected",
        )
        for name in ("angel_one", "dhan", "yfinance")
    ]
    monkeypatch.setattr(market_data, "_available_market_data_sources", lambda db, user_id: sources)
    monkeypatch.setattr(
        market_data,
        "_market_data_credentials",
        lambda db, user_id, provider_name: (None, None, None),
    )
    monkeypatch.setattr(
        market_data,
        "create_market_data_provider_chain",
        lambda names, **kwargs: MarketDataProviderChain([
            SimpleNamespace(name=name, is_mock=False) for name in names
        ]),
    )
    user_id = uuid4()
    with Session(test_engine) as session:
        session.add(UserMarketDataSettings(
            user_id=user_id,
            selected_provider="dhan",
            updated_at=datetime.now(timezone.utc),
        ))
        session.commit()

        chain = market_data_provider_for_user(session, user_id)
        assert [provider.name for provider in chain.providers] == [
            "angel_one",
            "dhan",
            "yfinance",
        ]
        session.delete(session.get(UserMarketDataSettings, user_id))
        session.commit()
        assert _default_market_data_source(session, user_id) == "dhan"
        assert [provider.name for provider in market_data._providers(chain)] == [
            "dhan",
            "angel_one",
            "yfinance",
        ]
    app.dependency_overrides.clear()


def register(client: TestClient, email: str = "market@example.com") -> None:
    delivered: list[str] = []
    with patch.object(auth, "send_verification_email", lambda _email, token: delivered.append(token)):
        response = client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": "correct-horse-battery"},
        )
        assert response.status_code == 202, response.text
        verified = client.post("/api/v1/auth/verify-email", json={"token": delivered[0]})
        assert verified.status_code == 200, verified.text
    login_response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "correct-horse-battery"},
    )
    assert login_response.status_code == 200, login_response.text
    # Mutating routes (e.g. history/sync) require the CSRF header; the browser client sends it too.
    client.headers["X-CSRF-Token"] = client.cookies.get("csrf_token", "")


def test_market_data_endpoints_require_authentication(client: TestClient) -> None:
    response = client.get("/api/v1/market-data/provider")
    assert response.status_code == 401


def test_watchlist_is_user_scoped_and_reports_cached_quote_provenance(
    client: TestClient,
) -> None:
    register(client)
    instrument = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]
    instrument_id = instrument["id"]

    added = client.post(
        f"/api/v1/market-data/watchlist/{instrument_id}",
        headers={"X-CSRF-Token": client.cookies.get("csrf_token", "")},
    )
    assert added.status_code == 204, added.text
    assert client.get("/api/v1/market-data/watchlist").json() == [
        {
            "instrument_id": instrument_id,
            "symbol": "ALPHA",
            "display_name": instrument["display_name"],
            "asset_class": instrument["asset_class"],
            "venue": instrument["venue"],
            "currency": instrument["currency"],
            "timezone": instrument["timezone"],
            "is_synthetic": False,
            "relink_required": False,
            "quote": None,
        }
    ]

    quote = client.get(f"/api/v1/market-data/instruments/{instrument_id}/quote")
    assert quote.status_code == 200, quote.text
    entry = client.get("/api/v1/market-data/watchlist").json()[0]
    assert entry["quote"]["source"] == "recorded"
    assert entry["quote"]["is_synthetic"] is False
    assert entry["quote"]["is_verified"] is False
    assert entry["quote"]["close"] == quote.json()["bar"]["close"]

    register(client, "other-market@example.com")
    assert client.get("/api/v1/market-data/watchlist").json() == []
    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "market@example.com",
            "password": "correct-horse-battery",
        },
    )
    assert login_response.status_code == 200, login_response.text
    assert len(client.get("/api/v1/market-data/watchlist").json()) == 1


def test_ist_epoch_dhan_tick_is_open_during_nse_session() -> None:
    raw_ltt = int(datetime(2025, 4, 15, 10, 30, tzinfo=timezone.utc).timestamp())
    tick = broker_adapters._dhan_ist_epoch_to_utc(raw_ltt)

    assert tick == datetime(2025, 4, 15, 5, 0, tzinfo=timezone.utc)
    assert market_data._market_session_state(
        SimpleNamespace(country="IN"),
        tick,
    ) == "open"


def test_nse_expected_session_date_skips_weekends_and_holidays() -> None:
    instrument = SimpleNamespace(country="IN", timezone="Asia/Kolkata")
    monday_before_open = datetime(2026, 10, 26, 8, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert market_data._expected_market_session_date(
        instrument, monday_before_open
    ) == date(2026, 10, 23)
    assert market_data._is_current_market_session(
        instrument,
        datetime(2026, 10, 23, 15, 29, tzinfo=ZoneInfo("Asia/Kolkata")),
        monday_before_open,
    )

    nse_holiday = datetime(2026, 10, 20, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert market_data._expected_market_session_date(
        instrument, nse_holiday
    ) == date(2026, 10, 19)


def test_watchlist_suppresses_change_outside_expected_market_session(
    client: TestClient, test_engine, monkeypatch
) -> None:
    monkeypatch.setattr(
        market_data, "_market_session_state", lambda *_args, **_kwargs: "closed"
    )
    register(client, "watchlist-session@example.com")
    instrument = next(
        item
        for item in client.get("/api/v1/market-data/instruments?query=ALPHA").json()
        if item["venue"] == "DEMO_IN"
    )
    instrument_id = UUID(instrument["id"])
    added = client.post(
        f"/api/v1/market-data/watchlist/{instrument_id}",
        headers={"X-CSRF-Token": client.cookies.get("csrf_token", "")},
    )
    assert added.status_code == 204, added.text

    now = datetime.now(timezone.utc)
    with Session(test_engine) as session:
        db_instrument = session.get(Instrument, instrument_id)
        assert db_instrument is not None
        db_instrument.country = "IN"
        db_instrument.timezone = "Asia/Kolkata"
        session.flush()
        session_date = market_data._expected_market_session_date(
            db_instrument, now
        )
        zone = ZoneInfo(db_instrument.timezone)
        previous_session_date = market_data._expected_market_session_date(
            db_instrument,
            datetime.combine(
                session_date, datetime.min.time(), zone
            ).astimezone(timezone.utc),
        )
        for session_day, close in (
            (previous_session_date, Decimal("85")),
            (session_date, Decimal("90")),
        ):
            timestamp = datetime.combine(
                session_day, datetime.min.time(), zone
            ).astimezone(timezone.utc)
            session.add(MarketBar(
                instrument_id=instrument_id,
                interval="1d",
                timestamp=timestamp,
                open=close,
                high=close,
                low=close,
                close=close,
                volume=Decimal("100"),
                source="yfinance",
                retrieved_at=now,
                is_synthetic=False,
            ))
        previous_timestamp = datetime.combine(
            previous_session_date, datetime.min.time(), zone
        ).astimezone(timezone.utc)
        quote_timestamp = datetime.combine(
            session_date, datetime.min.time(), zone
        ).replace(hour=15, minute=29).astimezone(timezone.utc)
        session.add(MarketBar(
            instrument_id=instrument_id,
            interval="1m",
            timestamp=previous_timestamp.replace(hour=10),
            open=Decimal("50"),
            high=Decimal("51"),
            low=Decimal("49"),
            close=Decimal("50"),
            volume=Decimal("100"),
            source="dhan",
            retrieved_at=now,
            is_synthetic=False,
        ))
        session.add(MarketQuote(
            instrument_id=instrument_id,
            timestamp=quote_timestamp,
            open=Decimal("97"),
            high=Decimal("98"),
            low=Decimal("96"),
            close=Decimal("97"),
            volume=Decimal("1000"),
            source="dhan_ws",
            retrieved_at=now,
            is_synthetic=False,
        ))
        user_id = session.scalar(
            select(market_data.WatchlistInstrument.user_id).where(
                market_data.WatchlistInstrument.instrument_id == instrument_id
            )
        )
        assert user_id is not None
        live_change, _, _ = market_data._live_quote_change(
            session,
            user_id,
            db_instrument,
            quote_timestamp,
            Decimal("97"),
            quote_bar_source="yfinance",
        )
        assert live_change == Decimal("12")
        feed_live_change, _, feed_change_basis = market_data._live_quote_change(
            session,
            user_id,
            db_instrument,
            quote_timestamp,
            Decimal("97"),
            feed_previous_close=Decimal("90"),
            quote_bar_source="yfinance",
        )
        assert feed_live_change == Decimal("7")
        assert feed_change_basis is not None
        assert "Dhan previous-close packet" in feed_change_basis
        session.commit()

    response = client.get("/api/v1/market-data/watchlist")
    assert response.status_code == 200, response.text
    row = response.json()[0]
    assert row["timezone"] == "Asia/Kolkata"
    assert row["quote"]["source"] == "yfinance"
    assert row["quote"]["is_current_session"] is False
    assert row["quote"]["absolute_change"] == "5.00000000"
    assert row["quote"]["percent_change"] is not None
    assert "at close" in row["quote"]["change_basis"]
    assert "unadjusted" in row["quote"]["change_basis"]

    with Session(test_engine) as session:
        user_id = session.scalar(
            select(market_data.WatchlistInstrument.user_id).where(
                market_data.WatchlistInstrument.instrument_id == instrument_id
            )
        )
        assert user_id is not None
        session.add(market_data.CorporateAction(
            user_id=user_id,
            instrument_id=instrument_id,
            action_type="split",
            ex_date=session_date,
            ratio=Decimal("2"),
            source="test",
            created_at=now,
        ))
        session.commit()

    adjusted_response = client.get("/api/v1/market-data/watchlist")
    assert adjusted_response.status_code == 200, adjusted_response.text
    adjusted_quote = adjusted_response.json()[0]["quote"]
    assert adjusted_quote["absolute_change"] == "47.50000000"
    assert "adjusted; corporate-action source test" in adjusted_quote["change_basis"]

    with Session(test_engine) as session:
        quote = session.scalar(select(MarketQuote))
        assert quote is not None
        previous_bar = session.scalar(
            select(MarketBar).where(
                MarketBar.instrument_id == instrument_id,
                MarketBar.interval == "1d",
                MarketBar.timestamp == previous_timestamp,
            )
        )
        assert previous_bar is not None
        session.delete(previous_bar)
        quote.timestamp = datetime.combine(
            previous_session_date,
            datetime.min.time(),
            zone,
        ).replace(hour=15, minute=29).astimezone(timezone.utc)
        quote.retrieved_at = datetime.now(timezone.utc)
        session.commit()

    stale_response = client.get("/api/v1/market-data/watchlist")
    assert stale_response.status_code == 200, stale_response.text
    stale_quote = stale_response.json()[0]["quote"]
    assert stale_quote["is_current_session"] is False
    assert stale_quote["absolute_change"] is None
    assert stale_quote["percent_change"] is None
    assert "previous-session daily close unavailable" in stale_quote["change_reason"]


def test_closed_market_session_check_logs_only_for_tick_evaluation(caplog) -> None:
    instrument = SimpleNamespace(country="IN")
    closed_at = datetime(2026, 1, 15, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    with caplog.at_level(logging.INFO, logger="app.api.market_data"):
        assert market_data._market_session_state(instrument, closed_at) == "closed"
    assert not any("NSE session check" in record.message for record in caplog.records)

    with caplog.at_level(logging.INFO, logger="app.api.market_data"):
        market_data._market_session_state(
            instrument,
            closed_at,
            raw_ltt=123,
            parsed_ltt_utc=closed_at.astimezone(timezone.utc),
        )
    assert any("NSE session check" in record.message for record in caplog.records)


def test_watchlist_stream_skips_closed_session_tick_without_closing(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-closed-tick@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    instrument = next(
        item
        for item in client.get("/api/v1/market-data/instruments?query=ALPHA").json()
        if item["venue"] == "DEMO_IN"
    )
    use_dhan_market_data_provider()
    session_token = client.cookies.get("session_token")
    with Session(test_engine) as session:
        user_session = session.scalar(
            select(UserSession).where(
                UserSession.token_hash == hash_token(session_token)
            )
        )
        assert user_session is not None
        user_session.user.two_factor_enabled = True
        user_session.two_factor_verified = True
        session.commit()

    csrf_headers = {"X-CSRF-Token": client.cookies.get("csrf_token", "")}
    watchlist = client.post(
        "/api/v1/market-data/watchlists",
        json={"name": "Closed tick test"},
        headers=csrf_headers,
    )
    assert watchlist.status_code == 201, watchlist.text
    added = client.post(
        f"/api/v1/market-data/watchlists/{watchlist.json()['id']}"
        f"/instruments/{instrument['id']}",
        headers=csrf_headers,
    )
    assert added.status_code == 204, added.text

    monkeypatch.setattr(
        DhanAdapter,
        "find_verified_equity_mapping",
        lambda _self, _symbol, _venue: ("11536", "NSE_EQ"),
    )
    monkeypatch.setattr(
        market_data,
        "_market_session_state",
        lambda _instrument, _now=None, *, raw_ltt=None, parsed_ltt_utc=None: (
            "closed" if raw_ltt is not None else "open"
        ),
    )
    queued_messages: asyncio.Queue[dict[str, object]] = asyncio.Queue()
    queued_messages.put_nowait({"type": "status", "status": "active"})
    queued_messages.put_nowait({
        "type": "tick",
        "instrument_id": instrument["id"],
        "bar": HistoricalBar(
            timestamp=datetime(2025, 4, 15, 5, 0, tzinfo=timezone.utc),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=Decimal("10"),
        ),
    })
    queued_messages.put_nowait({"type": "status", "status": "active"})

    async def join_feed(_feed, _group_id, _subscriptions, _token, _tokens, **_kwargs):
        return queued_messages

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join_feed)
    with client.websocket_connect(
        f"/api/v1/market-data/watchlists/{watchlist.json()['id']}/stream",
        headers={"Origin": settings.frontend_origin},
    ) as stream:
        assert stream.receive_json()["status"] == "active"
        closed_status = stream.receive_json()
        assert closed_status["status"] == "market_closed"
        assert stream.receive_json()["status"] == "active"

    with Session(test_engine) as session:
        assert session.scalar(
            select(MarketQuote).where(MarketQuote.source == "dhan_ws")
        ) is None


def test_watchlist_stream_subscribes_watchlist_and_verified_portfolio_instruments(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-all-instruments@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    use_dhan_market_data_provider()
    session_token = client.cookies.get("session_token")
    now = datetime.now(timezone.utc)
    with Session(test_engine) as session:
        user_session = session.scalar(
            select(UserSession).where(
                UserSession.token_hash == hash_token(session_token)
            )
        )
        assert user_session is not None
        user_session.user.two_factor_enabled = True
        user_session.two_factor_verified = True
        session.commit()
        user_id = user_session.user_id

    watchlist_response = client.post(
        "/api/v1/market-data/watchlists",
        json={"name": "All feed instruments"},
        headers={"X-CSRF-Token": client.cookies.get("csrf_token", "")},
    )
    assert watchlist_response.status_code == 201, watchlist_response.text
    watchlist_id = UUID(watchlist_response.json()["id"])

    instruments = []
    with Session(test_engine) as session:
        for symbol in ("WATCHONE", "WATCHTWO", "PORTFOLIOHOLD", "PORTFOLIOPOS"):
            instruments.append(Instrument(
                symbol=symbol,
                display_name=symbol,
                asset_class="equity",
                venue="NSE",
                currency="INR",
                country="IN",
                timezone="Asia/Kolkata",
                is_synthetic=False,
                relink_required=False,
                created_at=now,
            ))
        session.add_all(instruments)
        session.flush()
        for index, instrument in enumerate(instruments, start=101):
            security_id = str(index)
            session.add(InstrumentProviderIdentifier(
                instrument_id=instrument.id,
                provider="dhan",
                provider_instrument_id=f"{security_id}|NSE_EQ",
                provider_symbol=instrument.symbol,
                is_verified=True,
                last_seen_at=now,
            ))
        session.add_all([
            WatchlistInstrument(
                user_id=user_id,
                watchlist_id=watchlist_id,
                instrument_id=instruments[0].id,
                created_at=now,
            ),
            WatchlistInstrument(
                user_id=user_id,
                watchlist_id=watchlist_id,
                instrument_id=instruments[1].id,
                created_at=now,
            ),
            BrokerMirror(
                user_id=user_id,
                broker="dhan",
                kind="holding",
                symbol="PORTFOLIOHOLD",
                exchange="NSE",
                product="CNC",
                security_id="103",
                quantity=Decimal("2"),
                average_price=Decimal("50"),
                synced_at=now,
            ),
            BrokerMirror(
                user_id=user_id,
                broker="dhan",
                kind="position",
                symbol="PORTFOLIOPOS",
                exchange="NSE",
                product="INTRADAY",
                security_id="104",
                quantity=Decimal("1"),
                average_price=Decimal("60"),
                position_type="LONG",
                synced_at=now,
            ),
        ])
        session.commit()
        watchlist_instrument_id = str(instruments[1].id)
        portfolio_holding_id = str(instruments[2].id)
        all_instrument_ids = {str(instrument.id) for instrument in instruments}
        portfolio_instrument_ids = {
            str(instruments[2].id),
            str(instruments[3].id),
        }

    monkeypatch.setattr(
        market_data,
        "_market_session_state",
        lambda *_args, **_kwargs: "open",
    )
    captured_subscriptions: dict[str, tuple[str, str]] = {}
    feed_events: asyncio.Queue[dict[str, object]] = asyncio.Queue()
    feed_events.put_nowait({"type": "status", "status": "active"})
    feed_events.put_nowait({
        "type": "tick",
        "instrument_id": watchlist_instrument_id,
        "bar": HistoricalBar(
            timestamp=now,
            open=Decimal("60"),
            high=Decimal("61"),
            low=Decimal("59"),
            close=Decimal("60"),
            volume=Decimal("100"),
        ),
    })
    feed_events.put_nowait({
        "type": "tick",
        "instrument_id": portfolio_holding_id,
        "bar": HistoricalBar(
            timestamp=now,
            open=Decimal("50"),
            high=Decimal("52"),
            low=Decimal("49"),
            close=Decimal("51"),
            volume=Decimal("200"),
        ),
    })

    async def join_feed(_feed, _group_id, subscriptions, _token, _tokens, **_kwargs):
        captured_subscriptions.update(subscriptions)
        return feed_events

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join_feed)
    with client.websocket_connect(
        f"/api/v1/market-data/watchlists/{watchlist_id}/stream",
        headers={"Origin": settings.frontend_origin},
    ) as stream:
        assert stream.receive_json()["status"] == "active"
        tick = stream.receive_json()
        assert tick["type"] == "tick"
        assert tick["quote"]["instrument_id"] == watchlist_instrument_id
        assert tick["security_id"] == "102"
        portfolio_tick = stream.receive_json()
        assert portfolio_tick["type"] == "tick"
        assert portfolio_tick["quote"]["instrument_id"] == portfolio_holding_id
        assert portfolio_tick["security_id"] == "103"

    assert set(captured_subscriptions) == all_instrument_ids
    assert portfolio_instrument_ids <= captured_subscriptions.keys()
    with Session(test_engine) as session:
        quote = session.scalar(
            select(MarketQuote).where(
                MarketQuote.instrument_id == UUID(portfolio_holding_id),
                MarketQuote.source == "dhan_ws",
            )
        )
        assert quote is not None
        assert quote.close == Decimal("51")


def test_watchlist_stream_early_return_sends_market_closed_before_clean_close(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-market-closed-early-return@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    instrument = next(
        item
        for item in client.get("/api/v1/market-data/instruments?query=ALPHA").json()
        if item["venue"] == "DEMO_IN"
    )
    use_dhan_market_data_provider()
    session_token = client.cookies.get("session_token")
    with Session(test_engine) as session:
        user_session = session.scalar(
            select(UserSession).where(
                UserSession.token_hash == hash_token(session_token)
            )
        )
        assert user_session is not None
        user_session.user.two_factor_enabled = True
        user_session.two_factor_verified = True
        session.add(MarketQuote(
            instrument_id=UUID(instrument["id"]),
            timestamp=datetime.now(timezone.utc),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=Decimal("10"),
            source="yfinance",
            retrieved_at=datetime.now(timezone.utc),
            is_synthetic=False,
        ))
        session.commit()

    csrf_headers = {"X-CSRF-Token": client.cookies.get("csrf_token", "")}
    watchlist = client.post(
        "/api/v1/market-data/watchlists",
        json={"name": "Closed market early return"},
        headers=csrf_headers,
    )
    assert watchlist.status_code == 201, watchlist.text
    added = client.post(
        f"/api/v1/market-data/watchlists/{watchlist.json()['id']}"
        f"/instruments/{instrument['id']}",
        headers=csrf_headers,
    )
    assert added.status_code == 204, added.text
    monkeypatch.setattr(
        market_data,
        "_market_session_state",
        lambda _instrument, _now=None, *, raw_ltt=None, parsed_ltt_utc=None: "closed",
    )

    async def fail_if_joined(*_args, **_kwargs):
        raise AssertionError("closed-session early return must not join upstream feed")

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", fail_if_joined)
    with client.websocket_connect(
        f"/api/v1/market-data/watchlists/{watchlist.json()['id']}/stream",
        headers={"Origin": settings.frontend_origin},
    ) as stream:
        status = stream.receive_json()
        assert status["status"] == "market_closed"
        assert status["message"] == "Market closed - live feed resumes at 09:15 IST"
        assert status["last_snapshot_at"] is not None
        with pytest.raises(WebSocketDisconnect) as disconnect:
            stream.receive_json()
        assert disconnect.value.code == 1000


def test_search_keeps_same_symbol_in_different_venues_distinct(client: TestClient) -> None:
    register(client)

    response = client.get("/api/v1/market-data/instruments?query=ALPHA&limit=10")

    assert response.status_code == 200, response.text
    instruments = response.json()
    assert len(instruments) == 2
    assert {item["symbol"] for item in instruments} == {"ALPHA"}
    assert {item["venue"] for item in instruments} == {"DEMO_US", "DEMO_IN"}
    assert len({item["id"] for item in instruments}) == 2
    assert all(not item["is_synthetic"] for item in instruments)
    assert all(item["provider_identifiers"][0]["is_verified"] is False for item in instruments)


def test_recorded_fixture_reports_real_data_capabilities(client: TestClient) -> None:
    register(client)

    response = client.get("/api/v1/market-data/provider")

    assert response.status_code == 200
    assert response.json()["provider"]["healthy"] is True
    assert response.json()["provider"]["is_mock"] is False
    assert "historical_ohlcv" in response.json()["provider"]["capabilities"]
    assert response.json()["provider"]["status"] == "recorded_test_fixture"


def test_market_data_source_selection_does_not_reorder_provider_routing(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "source-selection@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)

    initial = client.get("/api/v1/market-data/settings")
    selected = client.put(
        "/api/v1/market-data/settings/provider",
        json={"provider": "yfinance"},
        headers={"X-CSRF-Token": client.cookies.get("csrf_token", "")},
    )
    refreshed = client.get("/api/v1/market-data/settings")

    assert initial.status_code == 200, initial.text
    assert initial.json()["selected_provider"] == "dhan"
    assert selected.status_code == 200, selected.text
    assert selected.json()["selected_provider"] == "yfinance"
    assert refreshed.json()["selected_provider"] == "yfinance"
    with Session(test_engine) as session:
        preference = session.scalar(select(UserMarketDataSettings))
        assert preference is not None
        assert preference.selected_provider == "yfinance"


def test_market_data_settings_default_follows_provider_priority(
    client: TestClient, monkeypatch
) -> None:
    register(client, "source-priority@example.com")
    sources = [
        MarketDataSourceOption(
            name=name,
            label=name,
            available=True,
            status="connected",
        )
        for name in ("yfinance", "dhan", "angel_one")
    ]
    monkeypatch.setattr(
        market_data, "_available_market_data_sources", lambda db, user_id: sources
    )

    response = client.get("/api/v1/market-data/settings")

    assert response.status_code == 200, response.text
    assert response.json()["selected_provider"] == "dhan"


def test_history_sync_is_idempotent_and_returns_provenance_and_freshness(
    client: TestClient, test_engine
) -> None:
    register(client)
    instruments = client.get("/api/v1/market-data/instruments?query=ALPHA").json()
    instrument_id = next(item["id"] for item in instruments if item["venue"] == "DEMO_US")
    url = (
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync"
        "?interval=1d&start=2026-01-01T00:00:00Z&end=2026-01-04T00:00:00Z&limit=10"
    )

    first = client.post(url)
    second = client.post(url)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert len(first.json()["bars"]) == 3
    assert second.json()["bars"] == first.json()["bars"]
    assert first.json()["freshness"]["status"] == "stale"
    assert first.json()["freshness"]["source"] == "recorded"
    assert first.json()["freshness"]["is_synthetic"] is False
    assert first.json()["freshness"]["latest_bar_timestamp"] == "2026-01-03T00:00:00Z"
    assert isinstance(first.json()["provider_attempts"], list)
    with Session(test_engine) as session:
        assert session.scalar(select(func.count()).select_from(MarketBar)) == 3
        assert session.scalar(select(func.count()).select_from(MarketDataSync)) == 1


def test_record_sync_attempt_rejects_unknown_reason_category(test_engine) -> None:
    with Session(test_engine) as session:
        with pytest.raises(ValueError, match="reason_category must be a ReasonCategory"):
            market_data._record_sync_attempt(
                session,
                instrument_id=uuid4(),
                interval="1d",
                provider="angel_one",
                start=datetime(2026, 1, 1, tzinfo=timezone.utc),
                end=datetime(2026, 1, 2, tzinfo=timezone.utc),
                limit=10,
                response_status=500,
                rows_returned=0,
                rows_written=0,
                outcome="unavailable",
                reason="provider_request_failed",
                reason_category="unknown_category",  # type: ignore[arg-type]
                attempted_at=datetime.now(timezone.utc),
            )


def test_history_request_bounds_and_timezone_are_validated(client: TestClient) -> None:
    register(client)
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    base_url = f"/api/v1/market-data/instruments/{instrument_id}/history/sync"

    naive = client.post(
        base_url,
        params={"start": "2026-01-01T00:00:00", "end": "2026-01-02T00:00:00", "interval": "1d"},
    )
    too_long = client.post(
        base_url,
        params={
            "start": "2024-01-01T00:00:00Z",
            "end": "2026-01-01T00:00:00Z",
            "interval": "1h",
        },
    )
    too_many = client.post(
        base_url,
        params={
            "start": "2026-01-01T00:00:00Z",
            "end": "2026-01-02T00:00:00Z",
            "interval": "1d",
            "limit": 501,
        },
    )

    assert naive.status_code == 422
    assert too_long.status_code == 200
    assert too_many.status_code == 422


def test_malformed_interval_is_rejected_without_recording_anything(
    client: TestClient, test_engine
) -> None:
    register(client, "removed-interval@example.com")
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]

    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "0m",           # 25m is a supported derived interval now; a zero-length or malformed one must still be refused
            "start": "2026-01-01T00:00:00Z",
            "end": "2026-01-02T00:00:00Z",
        },
    )

    assert response.status_code == 422
    with Session(test_engine) as session:
        assert session.scalar(
            select(func.count()).select_from(MarketDataSync)
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(MarketDataSyncAttempt)
        ) == 0


def test_unsupported_provider_interval_and_lookback_are_reported_without_requests(
    client: TestClient,
) -> None:
    register(client, "provider-capabilities@example.com")
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]

    class YahooMustNotFetch(RecordedMarketDataProvider):
        name = "yfinance"
        is_mock = False

        def get_historical_bars(self, *_args, **_kwargs):
            raise AssertionError("unsupported Yahoo history must be skipped")

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [YahooMustNotFetch()]
    )
    recent_end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    old_start = recent_end - timedelta(days=15)
    lookback = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1m",
            "start": old_start.isoformat(),
            "end": recent_end.isoformat(),
        },
    )
    class NoMinuteHistoryProvider:
        name = "twelve_data"
        is_mock = False

        def get_historical_bars(self, *_args, **_kwargs):
            raise AssertionError("unsupported history must be skipped")

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [NoMinuteHistoryProvider()]
    )
    unsupported = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "5m",
            "start": "2026-01-01T00:00:00Z",
            "end": "2026-01-02T00:00:00Z",
        },
    )

    assert lookback.status_code == 422
    assert lookback.json()["detail"]["stage"] == "provider_capability_check"
    assert lookback.json()["detail"]["providers"][0]["reason"] == (
        "yfinance_1m_lookback_exceeded_7_days"
    )
    assert unsupported.status_code == 422
    assert unsupported.json()["detail"]["providers"][0]["reason"] == "unsupported_interval"


def test_stored_history_is_unavailable_before_fetch_and_supports_pagination(
    client: TestClient,
) -> None:
    register(client)
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    url = f"/api/v1/market-data/instruments/{instrument_id}/history"

    missing = client.get(url, params={"interval": "1d"})
    synced = client.post(
        f"{url}/sync",
        params={
            "interval": "1d",
            "start": "2026-02-01T00:00:00Z",
            "end": "2026-02-04T00:00:00Z",
        },
    )
    page = client.get(url, params={"interval": "1d", "offset": 1, "limit": 1})

    assert missing.status_code == 200
    assert missing.json()["freshness"]["status"] == "never_fetched"
    assert synced.status_code == 200
    assert len(page.json()["bars"]) == 1
    assert page.json()["offset"] == 1


def test_provider_failure_is_safely_reported_and_freshness_unavailable(client: TestClient) -> None:
    register(client)

    class FailingProvider(RecordedMarketDataProvider):
        def get_historical_bars(self, instrument, interval, start, end, limit):
            raise MarketDataProviderError("secret_token_must_not_be_returned")

    app.dependency_overrides[get_market_data_provider] = FailingProvider
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    sync = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": "2026-03-01T00:00:00Z",
            "end": "2026-03-03T00:00:00Z",
        },
    )
    history = client.get(
        f"/api/v1/market-data/instruments/{instrument_id}/history",
        params={"interval": "1d"},
    )

    assert sync.status_code == 503
    assert "secret_token" not in sync.text
    assert history.json()["freshness"]["status"] == "unavailable"


def test_quote_and_history_fall_back_to_yahoo_without_mixing_sources(
    client: TestClient,
) -> None:
    register(client, "provider-fallback@example.com")
    instrument_id = client.get(
        "/api/v1/market-data/instruments?query=ALPHA"
    ).json()[0]["id"]
    stale_timestamp = datetime.now(timezone.utc) - timedelta(minutes=10)

    class StaleAngelProvider:
        name = "angel_one"
        is_mock = False

        def search_instruments(self, query, limit):
            return [InstrumentCandidate(
                provider=self.name,
                provider_instrument_id="ANGEL-ALPHA",
                provider_symbol="ALPHA",
                symbol="ALPHA",
                display_name="Alpha Fixture Corporation",
                asset_class="equity",
                venue="DEMO_US",
                currency="USD",
                country="US",
                timezone="UTC",
                is_synthetic=False,
                is_verified=True,
            )]

        def get_latest_quote(self, instrument):
            return HistoricalBar(
                timestamp=stale_timestamp,
                open="9",
                high="11",
                low="8",
                close="10",
                volume="100",
            )

        def get_historical_bars(self, instrument, interval, start, end, limit):
            raise MarketDataProviderError("provider_network_error")

    class UnavailableDhanProvider:
        name = "dhan"
        is_mock = False

        def search_instruments(self, query, limit):
            raise MarketDataProviderError("provider_network_error")

    class FreshYahooProvider:
        name = "yfinance"
        is_mock = False

        def get_latest_quote(self, instrument):
            return HistoricalBar(
                timestamp=datetime.now(timezone.utc),
                open="10",
                high="12",
                low="9",
                close="11",
                volume="120",
            )

        def get_historical_bars(self, instrument, interval, start, end, limit):
            return [HistoricalBar(
                timestamp=start,
                open="10",
                high="12",
                low="9",
                close="11",
                volume="120",
            )]

    chain = MarketDataProviderChain([
        StaleAngelProvider(),
        UnavailableDhanProvider(),
        FreshYahooProvider(),
    ])
    app.dependency_overrides[get_market_data_provider] = lambda: chain

    quote = client.get(f"/api/v1/market-data/instruments/{instrument_id}/quote")
    start = datetime.now(timezone.utc) - timedelta(days=2)
    end = datetime.now(timezone.utc)
    history = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": start.isoformat(),
            "end": end.isoformat(),
        },
    )

    assert quote.status_code == 200, quote.text
    assert quote.json()["source"] == "yfinance"
    assert quote.json()["freshness_status"] == "historical"
    assert [attempt["outcome"] for attempt in quote.json()["provider_attempts"]] == [
        "unavailable",
        "stale",
        "stale",
    ]
    assert quote.json()["fallback_reason"] == "provider_network_error"
    assert history.status_code == 200, history.text
    assert history.json()["freshness"]["source"] == "yfinance"
    assert {bar["source"] for bar in history.json()["bars"]} == {"yfinance"}
    assert [attempt["outcome"] for attempt in history.json()["provider_attempts"]] == [
        "unavailable",
        "unavailable",
        "used",
    ]


@pytest.mark.parametrize(
    ("success_provider", "expected_source", "expected_calls"),
    [
        (
            "angel_one",
            "angel_one",
            ["dhan:quote", "angel_one:quote"],
        ),
        (
            "dhan",
            "dhan",
            ["dhan:quote"],
        ),
        (
            "yfinance",
            "yfinance",
            ["dhan:quote", "angel_one:quote", "yfinance:quote"],
        ),
    ],
)
def test_quote_router_uses_fixed_priority_and_stops_after_success(
    client: TestClient,
    monkeypatch,
    success_provider: str,
    expected_source: str,
    expected_calls: list[str],
) -> None:
    register(client, f"provider-order-{success_provider}@example.com")
    instrument_data = client.get(
        "/api/v1/market-data/instruments?query=ALPHA"
    ).json()[0]
    instrument_id = instrument_data["id"]
    call_order: list[str] = []
    monkeypatch.setattr(
        market_data,
        "_provider_circuit_breaker",
        ProviderCircuitBreaker(threshold=3, cooldown_seconds=30),
    )

    class TestProvider:
        is_mock = False

        def __init__(self, name: str):
            self.name = name

        def search_instruments(self, _query, _limit):
            return [InstrumentCandidate(
                provider=self.name,
                provider_instrument_id=f"{self.name}-ALPHA",
                provider_symbol="ALPHA",
                symbol="ALPHA",
                display_name=instrument_data["display_name"],
                asset_class=instrument_data["asset_class"],
                venue=instrument_data["venue"],
                currency=instrument_data["currency"],
                country=instrument_data["country"],
                timezone=instrument_data["timezone"],
                is_synthetic=False,
                is_verified=True,
            )]

        def get_latest_quote(self, _candidate):
            call_order.append(f"{self.name}:quote")
            if self.name != success_provider:
                raise MarketDataProviderError("provider_request_failed")
            return HistoricalBar(
                timestamp=datetime.now(timezone.utc),
                open="10",
                high="12",
                low="9",
                close="11",
                volume="100",
            )

    providers = [
        TestProvider("yfinance"),
        TestProvider("dhan"),
        TestProvider("angel_one"),
    ]
    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(providers)

    response = client.get(
        f"/api/v1/market-data/instruments/{instrument_id}/quote",
        params={"refresh": "true"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["source"] == expected_source
    assert call_order == expected_calls


def test_quote_router_reports_all_provider_failures_without_fabricated_quote(
    client: TestClient, monkeypatch
) -> None:
    register(client, "all-providers-failed@example.com")
    instrument_data = client.get(
        "/api/v1/market-data/instruments?query=ALPHA"
    ).json()[0]
    call_order: list[str] = []
    monkeypatch.setattr(
        market_data,
        "_provider_circuit_breaker",
        ProviderCircuitBreaker(threshold=3, cooldown_seconds=30),
    )

    class FailedProvider:
        is_mock = False

        def __init__(self, name: str):
            self.name = name

        def search_instruments(self, _query, _limit):
            return [InstrumentCandidate(
                provider=self.name,
                provider_instrument_id=f"{self.name}-ALPHA",
                provider_symbol="ALPHA",
                symbol="ALPHA",
                display_name=instrument_data["display_name"],
                asset_class=instrument_data["asset_class"],
                venue=instrument_data["venue"],
                currency=instrument_data["currency"],
                country=instrument_data["country"],
                timezone=instrument_data["timezone"],
                is_synthetic=False,
                is_verified=True,
            )]

        def get_latest_quote(self, _candidate):
            call_order.append(f"{self.name}:quote")
            raise MarketDataProviderError("provider_request_failed")

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain([
        FailedProvider("yfinance"),
        FailedProvider("dhan"),
        FailedProvider("angel_one"),
    ])

    response = client.get(
        f"/api/v1/market-data/instruments/{instrument_data['id']}/quote",
        params={"refresh": "true"},
    )

    assert response.status_code == 503
    assert call_order == [
        "dhan:quote", "angel_one:quote", "yfinance:quote",
    ]
    attempts = response.json()["detail"]["provider_attempts"]
    assert [item["provider"] for item in attempts] == [
        "dhan", "angel_one", "yfinance"
    ]
    assert all(item["reason_category"] == "provider_request_failed" for item in attempts)


def test_provider_circuit_breaker_records_bounded_rate_limit_cooldown() -> None:
    current_time = [10.0]
    breaker = ProviderCircuitBreaker(
        threshold=3,
        cooldown_seconds=45,
        clock=lambda: current_time[0],
    )

    breaker.record_failure("angel_one", cooldown_seconds=30)
    assert breaker.before_attempt("angel_one") == "circuit_breaker_open"
    current_time[0] += 30
    assert breaker.before_attempt("angel_one") is None
    assert breaker.before_attempt("angel_one") == "circuit_breaker_probe_in_progress"
    breaker.record_success("angel_one")
    assert breaker.before_attempt("angel_one") is None


def test_history_provider_rejects_duplicate_or_unsorted_bars() -> None:
    timestamp = datetime(2026, 1, 5, tzinfo=timezone.utc)
    candidate = InstrumentCandidate(
        provider="angel_one",
        provider_instrument_id="ANGEL-ALPHA",
        provider_symbol="ALPHA",
        symbol="ALPHA",
        display_name="Alpha",
        asset_class="equity",
        venue="NSE",
        currency="INR",
        country="IN",
        timezone="Asia/Kolkata",
        is_synthetic=False,
    )

    class MalformedProvider:
        name = "angel_one"
        is_mock = False

        def get_historical_bars(self, *_args):
            return [
                HistoricalBar(
                    timestamp=timestamp,
                    open="10",
                    high="11",
                    low="9",
                    close="10",
                    volume="100",
                ),
                HistoricalBar(
                    timestamp=timestamp,
                    open="10",
                    high="11",
                    low="9",
                    close="10",
                    volume="100",
                ),
            ]

    with pytest.raises(MarketDataProviderError) as error:
        market_data._fetch_provider_history(
            MalformedProvider(),
            candidate,
            "1d",
            timestamp - timedelta(days=1),
            timestamp + timedelta(days=1),
            10,
        )
    assert error.value.code == "provider_returned_duplicate_or_unsorted_bars"


def test_dhan_history_failure_falls_back_to_angel_one_and_reports_provenance(
    client: TestClient, test_engine, caplog
) -> None:
    register(client, "dhan-history-fallback@example.com")
    instrument_data = client.get(
        "/api/v1/market-data/instruments?query=ALPHA"
    ).json()[0]
    instrument_id = instrument_data["id"]
    added = client.post(
        f"/api/v1/market-data/watchlist/{instrument_id}",
        headers={"X-CSRF-Token": client.cookies.get("csrf_token", "")},
    )
    assert added.status_code == 204, added.text

    class DhanHistoryFailure:
        name = "dhan"
        is_mock = False

        def search_instruments(self, _query, _limit):
            return [InstrumentCandidate(
                provider=self.name,
                provider_instrument_id="verified-dhan-alpha",
                provider_symbol="ALPHA",
                symbol="ALPHA",
                display_name=instrument_data["display_name"],
                asset_class="equity",
                venue=instrument_data["venue"],
                currency=instrument_data["currency"],
                country="US",
                timezone="UTC",
                is_synthetic=False,
                is_verified=True,
            )]

        def get_historical_bars(
            self, _instrument, _interval, _start, _end, _limit
        ):
            raise MarketDataProviderError("provider_request_failed")

    class AngelHistoryProvider:
        name = "angel_one"
        is_mock = False

        def search_instruments(self, _query, _limit):
            return [InstrumentCandidate(
                provider=self.name,
                provider_instrument_id="verified-angel-alpha",
                provider_symbol="ALPHA",
                symbol="ALPHA",
                display_name=instrument_data["display_name"],
                asset_class="equity",
                venue=instrument_data["venue"],
                currency=instrument_data["currency"],
                country="US",
                timezone="UTC",
                is_synthetic=False,
                is_verified=True,
            )]

        def get_historical_bars(
            self, _instrument, _interval, start, _end, _limit
        ):
            return [
                HistoricalBar(
                    timestamp=start + timedelta(days=index),
                    open=Decimal("10"),
                    high=Decimal("12"),
                    low=Decimal("9"),
                    close=Decimal("11"),
                    volume=Decimal("100"),
                )
                for index in range(2)
            ]

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [AngelHistoryProvider(), DhanHistoryFailure()]
    )
    start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - timedelta(days=1)
    end = start + timedelta(days=2)
    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": start.isoformat(),
            "end": end.isoformat(),
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["freshness"]["source"] == "angel_one"
    assert {bar["source"] for bar in payload["bars"]} == {"angel_one"}
    assert [item["outcome"] for item in payload["provider_attempts"]] == [
        "unavailable",
        "used",
    ]
    assert [
        item["reason_category"] for item in payload["provider_attempts"]
    ] == ["provider_request_failed", None]
    assert any(
        record.getMessage() == "market_data_provider_failure"
        and getattr(record, "provider", None) == "dhan"
        and getattr(record, "error_category", None) == "provider_request_failed"
        for record in caplog.records
    )

    with Session(test_engine) as session:
        sync = session.scalar(
            select(MarketDataSync).where(
                MarketDataSync.instrument_id == UUID(instrument_id),
                MarketDataSync.source == "angel_one",
            )
        )
        attempts = list(session.scalars(
            select(MarketDataSyncAttempt).where(
                MarketDataSyncAttempt.instrument_id == UUID(instrument_id)
            )
        ))
        bars = list(session.scalars(
            select(MarketBar).where(
                MarketBar.instrument_id == UUID(instrument_id)
            )
        ))
        assert sync is not None
        assert sync.status == "success"
        assert sync.safe_reason == "fallback_after_dhan_provider_request_failed"
        assert any(
            item.provider == "dhan"
            and item.reason == "provider_request_failed"
            and item.reason_category == "provider_request_failed"
            for item in attempts
        )
        assert next(
            item for item in attempts if item.provider == "angel_one"
        ).reason_category is None
        assert {bar.source for bar in bars} == {"angel_one"}

    coverage = client.get("/api/v1/market-data/coverage?source=angel_one")
    assert coverage.status_code == 200, coverage.text
    row = next(
        item for item in coverage.json()["instruments"]
        if item["instrument_id"] == instrument_id
    )
    assert row["last_sync_reason"] == "fallback_after_dhan_provider_request_failed"


def _seed_coverage_daily_bar(
    session: Session, instrument_id: UUID, day: datetime, source: str
) -> None:
    session.add(MarketBar(
        instrument_id=instrument_id,
        interval="1d",
        timestamp=day,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1000"),
        source=source,
        retrieved_at=datetime.now(timezone.utc),
        is_synthetic=False,
    ))


def _watchlisted_coverage_instrument(client: TestClient) -> UUID:
    instrument = next(
        item
        for item in client.get("/api/v1/market-data/instruments?query=ALPHA").json()
        if item["venue"] == "DEMO_IN"
    )
    added = client.post(
        f"/api/v1/market-data/watchlist/{instrument['id']}",
        headers={"X-CSRF-Token": client.cookies.get("csrf_token", "")},
    )
    assert added.status_code == 204, added.text
    return UUID(instrument["id"])


def _coverage_row(client: TestClient, instrument_id: UUID, source: str) -> dict:
    response = client.get(f"/api/v1/market-data/coverage?source={source}")
    assert response.status_code == 200, response.text
    return next(
        item
        for item in response.json()["instruments"]
        if item["instrument_id"] == str(instrument_id)
    )


def test_coverage_never_counts_yfinance_bars_as_dhan(client: TestClient, test_engine) -> None:
    register(client, "coverage-scope-a@example.com")
    instrument_id = _watchlisted_coverage_instrument(client)
    with Session(test_engine) as session:
        _seed_coverage_daily_bar(session, instrument_id, datetime(2026, 10, 28, tzinfo=timezone.utc), "dhan")
        _seed_coverage_daily_bar(session, instrument_id, datetime(2026, 10, 30, tzinfo=timezone.utc), "yfinance")
        session.commit()

    dhan_row = _coverage_row(client, instrument_id, "dhan")
    assert dhan_row["newest_bar"].startswith("2026-10-28")
    assert dhan_row["oldest_bar"].startswith("2026-10-28")
    assert dhan_row["bars_stored"] == 1
    assert dhan_row["freshness_status"] != "fresh"

    yfinance_only = _coverage_row(client, instrument_id, "yfinance")
    assert yfinance_only["newest_bar"].startswith("2026-10-30")


def test_coverage_source_field_matches_counted_bars(client: TestClient, test_engine) -> None:
    register(client, "coverage-source-b@example.com")
    instrument_id = _watchlisted_coverage_instrument(client)
    with Session(test_engine) as session:
        for day in (datetime(2026, 10, 27, tzinfo=timezone.utc), datetime(2026, 10, 28, tzinfo=timezone.utc)):
            _seed_coverage_daily_bar(session, instrument_id, day, "dhan")
        _seed_coverage_daily_bar(session, instrument_id, datetime(2026, 10, 30, tzinfo=timezone.utc), "yfinance")
        session.commit()

    dhan_row = _coverage_row(client, instrument_id, "dhan")
    assert dhan_row["source"] == "dhan"
    assert dhan_row["bars_stored"] == 2

    yfinance_row = _coverage_row(client, instrument_id, "yfinance")
    assert yfinance_row["source"] == "yfinance"
    assert yfinance_row["bars_stored"] == 1

    unsupported = client.get("/api/v1/market-data/coverage?source=unknown_provider")
    assert unsupported.status_code == 422


def test_coverage_unavailable_when_selected_source_has_no_bars(client: TestClient, test_engine) -> None:
    register(client, "coverage-unavailable-c@example.com")
    instrument_id = _watchlisted_coverage_instrument(client)
    with Session(test_engine) as session:
        _seed_coverage_daily_bar(session, instrument_id, datetime(2026, 10, 30, tzinfo=timezone.utc), "yfinance")
        session.commit()

    row = _coverage_row(client, instrument_id, "dhan")
    assert row["bars_stored"] == 0
    assert row["source"] is None
    assert row["oldest_bar"] is None
    assert row["newest_bar"] is None
    assert row["freshness_status"] == "unavailable"
    assert row["last_sync_status"] is None


def test_history_sync_records_all_provider_failures_without_exposing_details(
    client: TestClient, test_engine
) -> None:
    register(client, "sync-all-providers-fail@example.com")
    instrument_id = client.get(
        "/api/v1/market-data/instruments?query=ALPHA"
    ).json()[0]["id"]
    call_order: list[str] = []

    class FailingProvider:
        is_mock = False

        def __init__(self, name: str, error_code: str) -> None:
            self.name = name
            self.error_code = error_code

        def search_instruments(self, _query: str, _limit: int):
            call_order.append(self.name)
            raise MarketDataProviderError(self.error_code)

        def get_historical_bars(
            self, _instrument, _interval, _start, _end, _limit
        ):
            call_order.append(self.name)
            raise MarketDataProviderError(self.error_code)

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [
            FailingProvider("yfinance", "provider_request_failed"),
            FailingProvider("dhan", "provider_request_failed"),
            FailingProvider("angel_one", "provider_response_too_large"),
        ]
    )
    start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - timedelta(days=1)
    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": start.isoformat(),
            "end": (start + timedelta(days=2)).isoformat(),
        },
    )

    assert response.status_code == 503, response.text
    assert response.json()["detail"]["stage"] == "provider_history_fetch"
    assert [
        item["reason"] for item in response.json()["detail"]["providers"]
    ] == [
        "provider_request_failed",
        "provider_response_too_large",
        "provider_request_failed",
    ]
    assert call_order == ["dhan", "angel_one", "yfinance"]
    with Session(test_engine) as session:
        attempts = list(session.scalars(
            select(MarketDataSyncAttempt).where(
                MarketDataSyncAttempt.instrument_id == UUID(instrument_id)
            ).order_by(MarketDataSyncAttempt.attempted_at)
        ))
        assert [item.provider for item in attempts] == [
            "dhan", "angel_one", "yfinance"
        ]
        assert [item.reason_category for item in attempts] == [
            "provider_request_failed",
            "provider_response_too_large",
            "provider_request_failed",
        ]
        assert all(
            item.reason_category in {category.value for category in ReasonCategory}
            for item in attempts
        )


def test_history_sync_falls_back_through_yfinance_and_records_categories(
    client: TestClient, test_engine
) -> None:
    register(client, "sync-yfinance-fallback@example.com")
    instrument_id = client.get(
        "/api/v1/market-data/instruments?query=ALPHA"
    ).json()[0]["id"]
    call_order: list[str] = []

    class SearchFailureProvider:
        is_mock = False

        def __init__(self, name: str, error_code: str) -> None:
            self.name = name
            self.error_code = error_code

        def search_instruments(self, _query: str, _limit: int):
            call_order.append(self.name)
            raise MarketDataProviderError(self.error_code)

    class YahooHistoryProvider:
        name = "yfinance"
        is_mock = False

        def get_historical_bars(
            self, _instrument, _interval, start, _end, _limit
        ):
            call_order.append(self.name)
            return [
                HistoricalBar(
                    timestamp=start + timedelta(days=index),
                    open=Decimal("10"),
                    high=Decimal("12"),
                    low=Decimal("9"),
                    close=Decimal("11"),
                    volume=Decimal("100"),
                )
                for index in range(2)
            ]

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [
            SearchFailureProvider("dhan", "provider_request_failed"),
            SearchFailureProvider("angel_one", "provider_response_too_large"),
            YahooHistoryProvider(),
        ]
    )
    start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - timedelta(days=1)
    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": start.isoformat(),
            "end": (start + timedelta(days=2)).isoformat(),
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["freshness"]["source"] == "yfinance"
    assert {bar["source"] for bar in payload["bars"]} == {"yfinance"}
    assert [
        (attempt["provider"], attempt["outcome"], attempt["reason_category"])
        for attempt in payload["provider_attempts"]
    ] == [
        ("dhan", "unavailable", "provider_request_failed"),
        ("angel_one", "unavailable", "provider_response_too_large"),
        ("yfinance", "used", None),
    ]
    assert call_order == ["dhan", "angel_one", "yfinance"]
    with Session(test_engine) as session:
        attempts = list(session.scalars(
            select(MarketDataSyncAttempt).where(
                MarketDataSyncAttempt.instrument_id == UUID(instrument_id)
            )
        ))
        assert {item.provider: item.reason_category for item in attempts} == {
            "angel_one": "provider_response_too_large",
            "dhan": "provider_request_failed",
            "yfinance": None,
        }


def test_history_reports_unsupported_provider_interval(client: TestClient) -> None:
    register(client, "provider-interval@example.com")
    instrument_id = client.get(
        "/api/v1/market-data/instruments?query=ALPHA"
    ).json()[0]["id"]

    class NoMinuteHistoryProvider:      # intraday intervals are derived from 1-minute candles, so a provider without 1m cannot serve any of them
        name = "twelve_data"
        is_mock = False

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [NoMinuteHistoryProvider()]
    )
    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "5m",
            "start": "2026-04-01T00:00:00Z",
            "end": "2026-04-01T01:00:00Z",
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"]["providers"] == [
        {"provider": "twelve_data", "reason": "unsupported_interval"}
    ]


def test_malformed_provider_bars_are_rejected_without_partial_storage(
    client: TestClient, test_engine
) -> None:
    register(client, "malformed-market@example.com")

    class MalformedProvider(RecordedMarketDataProvider):
        def get_historical_bars(self, instrument, interval, start, end, limit):
            return [
                {
                    "timestamp": start,
                    "open": "10",
                    "high": "9",
                    "low": "8",
                    "close": "9",
                    "volume": "1",
                }
            ]

    app.dependency_overrides[get_market_data_provider] = MalformedProvider
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": "2026-03-01T00:00:00Z",
            "end": "2026-03-03T00:00:00Z",
        },
    )

    assert response.status_code == 503
    with Session(test_engine) as session:
        assert session.scalar(select(func.count()).select_from(MarketBar)) == 0
        sync = session.scalar(select(MarketDataSync))
        assert sync is not None
        assert sync.status == "unavailable"
        assert sync.safe_error_code == "provider_unavailable_or_invalid_response"


def test_provider_mapping_lookup_and_quote_are_instrument_specific(client: TestClient) -> None:
    register(client)
    instruments = client.get("/api/v1/market-data/instruments?query=ALPHA").json()
    us_instrument = next(item for item in instruments if item["venue"] == "DEMO_US")

    response = client.get(f"/api/v1/market-data/instruments/{us_instrument['id']}/quote")

    assert response.status_code == 200, response.text
    assert response.json()["symbol"] == "ALPHA"
    assert response.json()["currency"] == "USD"
    assert response.json()["is_synthetic"] is False
    assert response.json()["freshness"] == "stale"
    assert response.json()["freshness_status"] == "unverified"
    assert response.json()["delivery_mode"] == "on_demand_rest"
    assert response.json()["stream_status"] == "not_configured"
    assert response.json()["provider_configured"] is True
    assert response.json()["provider_request_status"] == "succeeded"
    assert response.json()["provider_connection_status"] == "not_applicable_rest"
    assert response.json()["feed_active"] is False
    assert response.json()["is_cached"] is False
    assert response.json()["is_verified"] is False


def test_provider_mapping_conflict_does_not_poison_session(client: TestClient, test_engine) -> None:
    register(client)
    instruments = client.get("/api/v1/market-data/instruments?query=ALPHA").json()
    us_id = next(item["id"] for item in instruments if item["venue"] == "DEMO_US")
    indian_id = next(item["id"] for item in instruments if item["venue"] == "DEMO_IN")

    class YahooProvider:
        name = "yfinance"
        is_mock = False

    with Session(test_engine) as session:
        us_instrument = session.scalar(select(Instrument).where(Instrument.venue == "DEMO_US"))
        indian_instrument = session.scalar(
            select(Instrument).where(Instrument.venue == "DEMO_IN")
        )
        assert us_instrument is not None
        assert indian_instrument is not None
        assert str(us_instrument.id) == us_id
        assert str(indian_instrument.id) == indian_id
        session.add(
            InstrumentProviderIdentifier(
                instrument_id=us_instrument.id,
                provider="yfinance",
                provider_instrument_id="ALPHA|DEMO_IN",
                provider_symbol="ALPHA",
                is_verified=False,
                last_seen_at=datetime.now(timezone.utc),
            )
        )
        session.commit()

        with pytest.raises(MarketDataProviderError, match="provider_mapping_conflict"):
            _resolve_provider_candidate(session, indian_instrument, YahooProvider())

        assert session.scalar(
            select(func.count(InstrumentProviderIdentifier.id)).where(
                InstrumentProviderIdentifier.provider == "yfinance"
            )
        ) == 1
        session.commit()


def test_dhan_snapshot_quote_is_verified_persisted_and_attributed(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-snapshot@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    instrument = next(
        item
        for item in client.get("/api/v1/market-data/instruments?query=ALPHA").json()
        if item["venue"] == "DEMO_IN"
    )
    use_dhan_market_data_provider()
    now = datetime.now(timezone.utc)
    quote_requests = 0
    monkeypatch.setattr(
        DhanAdapter,
        "find_verified_equity_mapping",
        lambda _self, _symbol, _venue: ("11536", "NSE_EQ"),
    )

    def get_market_quote(_self, _token, _tokens, _segment, _security_id):
        nonlocal quote_requests
        quote_requests += 1
        return HistoricalBar(
            timestamp=now,
            open=Decimal("3890"),
            high=Decimal("3910"),
            low=Decimal("3880"),
            close=Decimal("3900.25"),
            volume=Decimal("1200"),
        )

    monkeypatch.setattr(DhanAdapter, "get_market_quote", get_market_quote)
    url = f"/api/v1/market-data/instruments/{instrument['id']}/quote"

    first = client.get(url)
    cached = client.get(url)

    assert first.status_code == 200, first.text
    assert first.json()["source"] == "dhan"
    assert first.json()["data_type"] == "provider_snapshot"
    assert first.json()["delivery_mode"] == "rest_snapshot"
    assert first.json()["stream_status"] == "not_configured"
    assert first.json()["is_verified"] is True
    assert first.json()["bar"]["close"] == "3900.25000000"
    assert cached.json()["is_cached"] is True
    assert quote_requests == 1
    with Session(test_engine) as session:
        stored_quote = session.scalar(
            select(MarketQuote).where(MarketQuote.source == "dhan")
        )
        mapping = session.scalar(
            select(InstrumentProviderIdentifier).where(
                InstrumentProviderIdentifier.provider == "dhan"
            )
        )
        assert stored_quote is not None
        assert stored_quote.timestamp == now.replace(tzinfo=None)
        assert stored_quote.retrieved_at is not None
        assert mapping is not None
        assert mapping.provider_instrument_id == "11536|NSE_EQ"
        assert mapping.is_verified is True


def test_dhan_history_sync_persists_verified_bars_and_reuses_cached_range(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-history@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    with Session(test_engine) as session:
        instrument = Instrument(
            symbol="SBIN",
            display_name="State Bank of India",
            asset_class="equity",
            venue="NSE",
            currency="INR",
            country="IN",
            timezone="Asia/Kolkata",
            is_synthetic=False,
            relink_required=False,
            created_at=datetime.now(timezone.utc),
        )
        session.add(instrument)
        session.flush()
        session.add(
            InstrumentProviderIdentifier(
                instrument_id=instrument.id,
                provider="dhan",
                provider_instrument_id="3045|NSE_EQ",
                provider_symbol="SBIN",
                is_verified=True,
                last_seen_at=datetime.now(timezone.utc),
            )
        )
        session.commit()
        instrument_id = instrument.id
    use_dhan_market_data_provider()
    timestamp = datetime(2026, 1, 5, tzinfo=timezone.utc)
    requests = []
    monkeypatch.setattr("app.broker_adapters._wait_for_dhan_market_data", lambda: None)

    def get_historical_bars(
        _self, segment, security_id, interval, start, end
    ):
        requests.append((start, end))
        assert segment == "NSE_EQ"
        assert security_id == "3045"
        assert interval == "1d"
        return [HistoricalBar(
            timestamp=timestamp,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("101"),
            volume=Decimal("1200"),
        )]

    monkeypatch.setattr(
        market_data.DhanV2Adapter,
        "get_historical_bars",
        get_historical_bars,
    )
    url = f"/api/v1/market-data/instruments/{instrument_id}/history/sync"
    params = {
        "interval": "1d",
        "start": "2026-01-05T00:00:00Z",
        "end": "2026-01-06T00:00:00Z",
        "limit": 10,
    }

    first = client.post(url, params=params)
    second = client.post(url, params=params)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()["bars"][0]["source"] == "dhan"
    assert first.json()["bars"][0]["close"] == "101.00000000"
    stored_timestamp = datetime.fromisoformat(
        first.json()["bars"][0]["timestamp"].replace("Z", "+00:00")
    )
    retrieved_timestamp = datetime.fromisoformat(
        first.json()["bars"][0]["retrieved_at"].replace("Z", "+00:00")
    )
    if stored_timestamp.tzinfo is None:
        stored_timestamp = stored_timestamp.replace(tzinfo=timezone.utc)
    if retrieved_timestamp.tzinfo is None:
        retrieved_timestamp = retrieved_timestamp.replace(tzinfo=timezone.utc)
    assert stored_timestamp == timestamp
    assert retrieved_timestamp > stored_timestamp
    assert second.json()["bars"] == first.json()["bars"]
    assert len(requests) == 1


def test_dhan_v2_intraday_epoch_is_parsed_as_utc_for_option_candles(monkeypatch) -> None:
    adapter = market_data.DhanV2Adapter({"access_token": "test-token"})
    timestamp = int(datetime(2026, 10, 26, 3, 46, tzinfo=timezone.utc).timestamp())
    requests = []

    def post_payload(path, body):
        requests.append((path, body))
        return {
            "open": [100],
            "high": [102],
            "low": [99],
            "close": [101],
            "volume": [1200],
            "timestamp": [timestamp],
        }

    monkeypatch.setattr(adapter, "_post_payload", post_payload)
    bars = adapter.get_historical_bars(
        "NSE_EQ",
        "3045",
        "1m",           # Dhan is asked for 1-minute candles only; every other intraday interval is derived from them
        datetime(2026, 10, 26, 3, 45, tzinfo=timezone.utc),
        datetime(2026, 10, 26, 3, 50, tzinfo=timezone.utc),
    )

    assert requests[0][0] == "/charts/intraday"
    assert requests[0][1]["interval"] == "1"
    assert bars[0].timestamp == datetime(2026, 10, 26, 3, 46, tzinfo=timezone.utc)
    assert bars[0].timestamp.astimezone(ZoneInfo("Asia/Kolkata")) == datetime(
        2026, 10, 26, 9, 16, tzinfo=ZoneInfo("Asia/Kolkata")
    )


def test_dhan_daily_history_requests_are_chunked_to_365_days(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-history-chunks@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    with Session(test_engine) as session:
        instrument = Instrument(
            symbol="SBIN",
            display_name="State Bank of India",
            asset_class="equity",
            venue="NSE",
            currency="INR",
            country="IN",
            timezone="Asia/Kolkata",
            is_synthetic=False,
            relink_required=False,
            created_at=datetime.now(timezone.utc),
        )
        session.add(instrument)
        session.flush()
        session.add(InstrumentProviderIdentifier(
            instrument_id=instrument.id,
            provider="dhan",
            provider_instrument_id="3045|NSE_EQ",
            provider_symbol="SBIN",
            is_verified=True,
            last_seen_at=datetime.now(timezone.utc),
        ))
        session.commit()
        instrument_id = instrument.id
    use_dhan_market_data_provider()
    requests = []
    monkeypatch.setattr("app.broker_adapters._wait_for_dhan_market_data", lambda: None)

    def get_historical_bars(_self, _segment, _security_id, _interval, start, end):
        requests.append((start, end))
        return [HistoricalBar(
            timestamp=start,
            open=Decimal("100"),
            high=Decimal("102"),
            low=Decimal("99"),
            close=Decimal("101"),
            volume=Decimal("1200"),
        )]

    monkeypatch.setattr(
        market_data.DhanV2Adapter, "get_historical_bars", get_historical_bars
    )
    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": "2024-01-01T00:00:00Z",
            "end": "2025-08-01T00:00:00Z",
            "limit": 10,
        },
    )

    assert response.status_code == 200, response.text
    assert len(requests) > 1
    assert all(end - start <= timedelta(days=365) for start, end in requests)


def test_dhan_empty_history_is_a_valid_empty_result(client: TestClient, test_engine, monkeypatch) -> None:
    register(client, "dhan-empty-history@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    with Session(test_engine) as session:
        instrument = Instrument(
            symbol="SBIN",
            display_name="State Bank of India",
            asset_class="equity",
            venue="NSE",
            currency="INR",
            country="IN",
            timezone="Asia/Kolkata",
            is_synthetic=False,
            relink_required=False,
            created_at=datetime.now(timezone.utc),
        )
        session.add(instrument)
        session.flush()
        session.add(InstrumentProviderIdentifier(
            instrument_id=instrument.id,
            provider="dhan",
            provider_instrument_id="3045|NSE_EQ",
            provider_symbol="SBIN",
            is_verified=True,
            last_seen_at=datetime.now(timezone.utc),
        ))
        session.commit()
        instrument_id = instrument.id
    use_dhan_market_data_provider()
    monkeypatch.setattr("app.broker_adapters._wait_for_dhan_market_data", lambda: None)
    monkeypatch.setattr(
        market_data.DhanV2Adapter,
        "get_historical_bars",
        lambda *_args, **_kwargs: [],
    )

    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": "2026-01-05T00:00:00Z",
            "end": "2026-01-06T00:00:00Z",
            "limit": 10,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["bars"] == []
    assert response.json()["freshness"]["status"] == "unavailable"
    assert response.json()["freshness"]["source"] == "dhan"
    with Session(test_engine) as session:
        attempt = session.scalar(
            select(MarketDataSyncAttempt).where(
                MarketDataSyncAttempt.instrument_id == instrument_id
            )
        )
        assert attempt is not None
        assert attempt.outcome == "unchanged"
        assert attempt.reason_category == "closed_session_no_new_bars"


def test_dhan_expired_market_data_auth_preserves_broker_credential(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-expired-history@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    with Session(test_engine) as session:
        instrument = Instrument(
            symbol="SBIN",
            display_name="State Bank of India",
            asset_class="equity",
            venue="NSE",
            currency="INR",
            country="IN",
            timezone="Asia/Kolkata",
            is_synthetic=False,
            relink_required=False,
            created_at=datetime.now(timezone.utc),
        )
        session.add(instrument)
        session.flush()
        session.add(InstrumentProviderIdentifier(
            instrument_id=instrument.id,
            provider="dhan",
            provider_instrument_id="3045|NSE_EQ",
            provider_symbol="SBIN",
            is_verified=True,
            last_seen_at=datetime.now(timezone.utc),
        ))
        session.commit()
        instrument_id = instrument.id
    use_dhan_market_data_provider()
    monkeypatch.setattr("app.broker_adapters._wait_for_dhan_market_data", lambda: None)

    def expired_history(*_args, **_kwargs):
        raise BrokerReconnectRequired("private token-related detail")

    monkeypatch.setattr(
        market_data.DhanV2Adapter,
        "get_historical_bars",
        expired_history,
    )

    response = client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": "2026-01-05T00:00:00Z",
            "end": "2026-01-06T00:00:00Z",
            "limit": 10,
        },
    )

    assert response.status_code == 503
    assert response.json()["detail"]["providers"] == [
        {"provider": "dhan", "reason": "authentication_expired"}
    ]
    assert "private token-related detail" not in response.text
    with Session(test_engine) as session:
        credential = session.scalar(
            select(BrokerCredential).where(BrokerCredential.broker == "dhan")
        )
        assert credential is not None
        assert credential.connected_at is not None
        assert credential.expires_at is not None
        credential_expiry = (
            credential.expires_at.replace(tzinfo=timezone.utc)
            if credential.expires_at.tzinfo is None
            else credential.expires_at
        )
        assert credential_expiry > datetime.now(timezone.utc)


def test_dhan_websocket_route_authenticates_persists_and_reports_live_ticks(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "dhan-stream@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    instrument = next(
        item
        for item in client.get("/api/v1/market-data/instruments?query=ALPHA").json()
        if item["venue"] == "DEMO_IN"
    )
    use_dhan_market_data_provider()
    session_token = client.cookies.get("session_token")
    with Session(test_engine) as session:
        user_session = session.scalar(
            select(UserSession).where(
                UserSession.token_hash == hash_token(session_token)
            )
        )
        assert user_session is not None
        user_session.user.two_factor_enabled = True
        user_session.two_factor_verified = True
        session.commit()
    monkeypatch.setattr(
        DhanAdapter,
        "find_verified_equity_mapping",
        lambda _self, _symbol, _venue: ("11536", "NSE_EQ"),
    )
    monkeypatch.setattr(
        market_data,
        "_market_session_state",
        lambda *_args, **_kwargs: "open",
    )

    async def join_feed(_channel, _group_id, _subscriptions, _token, _tokens):
        events: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        events.put_nowait({"type": "status", "status": "active"})
        events.put_nowait({
            "type": "tick",
            "bar": HistoricalBar(
                timestamp=datetime.now(timezone.utc),
                open=Decimal("3890"),
                high=Decimal("3910"),
                low=Decimal("3880"),
                close=Decimal("3900.25"),
                volume=Decimal("1200"),
            ),
        })
        return events

    async def leave_feed(_channel, _group_id):
        return None

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join_feed)
    monkeypatch.setattr(market_data.dhan_live_feed_hub, "leave", leave_feed)
    with client.websocket_connect(
        f"/api/v1/market-data/instruments/{instrument['id']}/stream",
        headers={"Origin": settings.frontend_origin},
    ) as stream:
        messages = [stream.receive_json()]
        while not any(message.get("status") == "active" for message in messages):
            messages.append(stream.receive_json())
        tick = stream.receive_json()
        assert tick["type"] == "tick"
        assert tick["quote"]["source"] == "dhan_ws"
        assert tick["quote"]["data_type"] == "live_tick"
        assert tick["quote"]["delivery_mode"] == "websocket_tick"
        assert tick["quote"]["provider_connection_status"] == "connected"
        assert tick["quote"]["feed_active"] is True

    with Session(test_engine) as session:
        quote = session.scalar(
            select(MarketQuote).where(MarketQuote.source == "dhan_ws")
        )
        assert quote is not None
        assert quote.close == Decimal("3900.25000000")


def test_angel_one_stream_persists_verified_ticks_and_quote_api_reuses_them(
    client: TestClient, test_engine, monkeypatch
) -> None:
    register(client, "angel-stream@example.com")
    monkeypatch.setattr(settings, "angel_one_api_key", SecretStr("server-api-key"))
    monkeypatch.setattr(settings, "angel_one_client_public_ip", "203.0.113.10")
    monkeypatch.setattr(
        settings, "broker_encryption_key", SecretStr(Fernet.generate_key().decode())
    )
    instrument = next(
        item
        for item in client.get("/api/v1/market-data/instruments?query=ALPHA").json()
        if item["venue"] == "DEMO_IN"
    )
    with Session(test_engine) as session:
        fixture_instrument = session.scalar(
            select(Instrument).where(
                Instrument.id == UUID(instrument["id"]),
                Instrument.venue == "DEMO_IN",
            )
        )
        assert fixture_instrument is not None
        fixture_instrument.venue = "NSE"
        fixture_instrument.timezone = "Asia/Kolkata"
        session.commit()
    timestamp = datetime.now(timezone.utc)
    monkeypatch.setattr(
        market_data,
        "_market_session_state",
        lambda *_args, **_kwargs: "open",
    )
    with Session(test_engine) as session:
        session.add(InstrumentProviderIdentifier(
            instrument_id=UUID(instrument["id"]),
            provider="angel_one",
            provider_instrument_id="3045|NSE",
            provider_symbol="ALPHA-EQ",
            is_verified=True,
            last_seen_at=timestamp,
        ))
        session.commit()
    session_token = client.cookies.get("session_token")
    with Session(test_engine) as session:
        user_session = session.scalar(
            select(UserSession).where(
                UserSession.token_hash == hash_token(session_token)
            )
        )
        assert user_session is not None
        user_session.user.two_factor_enabled = True
        user_session.two_factor_verified = True
        session.add(UserMarketDataSettings(
            user_id=user_session.user_id,
            selected_provider="angel_one",
            encrypted_angel_tokens=brokers.encrypt_tokens({
                "client_code": "client-1",
                "access_token": "jwt",
                "refresh_token": "refresh",
                "feed_token": "feed",
            }),
            angel_expires_at=timestamp + timedelta(hours=1),
            angel_connected_at=timestamp,
            updated_at=timestamp,
        ))
        session.commit()

    stream_attempts = 0

    async def stream_quote(_self, _instrument):
        nonlocal stream_attempts
        stream_attempts += 1
        if stream_attempts == 1:
            raise OSError("mock stream interruption")
        yield HistoricalBar(
            timestamp=timestamp,
            open=Decimal("100"),
            high=Decimal("105"),
            low=Decimal("99"),
            close=Decimal("103"),
            volume=Decimal("1000"),
        )
        await asyncio.Event().wait()

    monkeypatch.setattr(AngelOneProvider, "stream_quote", stream_quote)
    monkeypatch.setattr(
        "app.services.price_freshness.venue_session",
        lambda *_args, **_kwargs: VenueSession("open", "test_open_session"),
    )
    with client.websocket_connect(
        f"/api/v1/market-data/instruments/{instrument['id']}/stream",
        headers={"Origin": settings.frontend_origin},
    ) as stream:
        messages = [stream.receive_json()]
        while not any(message["type"] == "tick" for message in messages):
            messages.append(stream.receive_json())
        assert messages[0]["type"] == "status"
        assert messages[0]["status"] == "connecting"
        assert any(
            message.get("status") == "reconnecting" for message in messages
        )
        tick = next(message for message in messages if message["type"] == "tick")
        assert tick["quote"]["source"] == "angel_one_ws"
        assert tick["quote"]["data_type"] == "live_tick"
        assert tick["quote"]["delivery_mode"] == "websocket_tick"
        assert tick["quote"]["feed_active"] is True
        assert stream_attempts >= 2

    app.dependency_overrides[get_market_data_provider] = lambda: MarketDataProviderChain(
        [AngelOneProvider("server-api-key", {
            "client_code": "client-1",
            "access_token": "jwt",
            "refresh_token": "refresh",
            "feed_token": "feed",
        })]
    )
    cached = client.get(f"/api/v1/market-data/instruments/{instrument['id']}/quote")
    assert cached.status_code == 200, cached.text
    assert cached.json()["source"] == "angel_one_ws"
    assert cached.json()["delivery_mode"] == "websocket_tick"
    assert cached.json()["freshness_status"] == "live"
    with Session(test_engine) as session:
        quote = session.scalar(
            select(MarketQuote).where(MarketQuote.source == "angel_one_ws")
        )
        mapping = session.scalar(
            select(InstrumentProviderIdentifier).where(
                InstrumentProviderIdentifier.provider == "angel_one"
            )
        )
        assert quote is not None and quote.close == Decimal("103.00000000")
        assert mapping is not None and mapping.is_verified is True


def test_quote_endpoint_uses_fresh_cache_without_requerying_provider(
    client: TestClient, test_engine
) -> None:
    register(client, "cached-quote@example.com")

    class CountingProvider(RecordedMarketDataProvider):
        quote_requests = 0

        def get_latest_quote(self, instrument):
            self.quote_requests += 1
            return super().get_latest_quote(instrument)

    provider = CountingProvider()
    app.dependency_overrides[get_market_data_provider] = lambda: provider
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    url = f"/api/v1/market-data/instruments/{instrument_id}/quote"

    first = client.get(url)
    second = client.get(url)

    assert first.status_code == second.status_code == 200
    assert first.json()["is_cached"] is False
    assert second.json()["is_cached"] is True
    assert second.json()["freshness"] == "stale"
    assert second.json()["freshness_status"] == "unverified"
    assert second.json()["provider_request_status"] == "not_attempted"
    assert first.json()["bar"] == second.json()["bar"]
    assert provider.quote_requests == 1
    with Session(test_engine) as session:
        assert session.scalar(select(func.count()).select_from(MarketQuote)) == 1


def test_quote_cache_uses_market_timestamp_not_only_recent_retrieval(
    client: TestClient, test_engine
) -> None:
    register(client, "market-timestamp-age@example.com")
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    url = f"/api/v1/market-data/instruments/{instrument_id}/quote"
    assert client.get(url).status_code == 200

    with Session(test_engine) as session:
        quote = session.scalar(select(MarketQuote))
        assert quote is not None
        quote.timestamp = datetime.now(timezone.utc) - timedelta(minutes=2)
        quote.retrieved_at = datetime.now(timezone.utc)
        session.commit()

    class UnavailableProvider(RecordedMarketDataProvider):
        def get_latest_quote(self, instrument):
            raise MarketDataProviderError("provider_network_error")

    app.dependency_overrides[get_market_data_provider] = UnavailableProvider
    response = client.get(url)

    assert response.status_code == 200, response.text
    assert response.json()["is_cached"] is True
    assert response.json()["freshness"] == "stale"
    assert response.json()["freshness_status"] == "stale"
    assert response.json()["market_age_seconds"] >= 120


def test_quote_refresh_failure_returns_cached_quote_as_stale(
    client: TestClient, test_engine
) -> None:
    register(client, "stale-quote@example.com")
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    url = f"/api/v1/market-data/instruments/{instrument_id}/quote"
    initial = client.get(url)
    assert initial.status_code == 200

    with Session(test_engine) as session:
        quote = session.scalar(select(MarketQuote))
        assert quote is not None
        quote.retrieved_at = datetime.now(timezone.utc) - timedelta(minutes=5)
        session.commit()

    class FailingProvider(RecordedMarketDataProvider):
        def get_latest_quote(self, instrument):
            raise MarketDataProviderError("upstream failure with private details")

    app.dependency_overrides[get_market_data_provider] = FailingProvider
    response = client.get(url)

    assert response.status_code == 200
    assert response.json()["freshness"] == "stale"
    assert response.json()["is_cached"] is True
    assert response.json()["provider_request_status"] == "failed"
    assert "last cached quote" in response.json()["freshness_message"]
    assert "private details" not in response.text
    assert response.json()["bar"] == initial.json()["bar"]


def test_instrument_and_bar_models_reject_invalid_contracts_and_ohlc() -> None:
    option = InstrumentCandidate(
        provider="mock",
        provider_instrument_id="OPTION-TEST",
        provider_symbol="DEMO:OPT1-2027-100-C",
        symbol="OPT1",
        display_name="Demo Equity Call Option",
        asset_class="option",
        venue="DEMO",
        currency="USD",
        country="US",
        timezone="America/New_York",
        multiplier=Decimal("100"),
        expiry=date(2027, 3, 19),
        strike=Decimal("100"),
        option_type="call",
        is_synthetic=True,
    )
    assert option.asset_class == "option"
    assert option.strike == Decimal("100")

    with pytest.raises(ValidationError):
        InstrumentCandidate(
            provider="mock",
            provider_instrument_id="invalid",
            provider_symbol="BAD",
            symbol="BAD",
            display_name="Bad Option",
            asset_class="option",
            venue="DEMO",
            currency="USD",
            country="US",
            timezone="UTC",
            is_synthetic=True,
        )
    with pytest.raises(ValidationError):
        HistoricalBar(
            timestamp=datetime.now(timezone.utc),
            open=Decimal("10"),
            high=Decimal("9"),
            low=Decimal("8"),
            close=Decimal("9"),
            volume=Decimal("1"),
        )
    with pytest.raises(ValidationError):
        HistoricalBar(
            timestamp=datetime.now(),
            open=Decimal("10"),
            high=Decimal("12"),
            low=Decimal("8"),
            close=Decimal("11"),
            volume=Decimal("1"),
        )


def test_freshness_calculation_transitions_to_stale(client: TestClient, test_engine) -> None:
    register(client)
    instrument_id = client.get("/api/v1/market-data/instruments?query=ALPHA").json()[0]["id"]
    client.post(
        f"/api/v1/market-data/instruments/{instrument_id}/history/sync",
        params={
            "interval": "1d",
            "start": "2026-04-01T00:00:00Z",
            "end": "2026-04-03T00:00:00Z",
        },
    )
    with Session(test_engine) as session:
        sync = session.scalar(select(MarketDataSync))
        assert sync is not None
        sync.succeeded_at = datetime.now(timezone.utc) - timedelta(days=3)
        session.commit()

    response = client.get(
        f"/api/v1/market-data/instruments/{instrument_id}/history",
        params={"interval": "1d"},
    )
    assert response.json()["freshness"]["status"] == "stale"


def test_eod_close_requires_a_verified_provider_mapping(monkeypatch) -> None:
    now = datetime.now(timezone.utc)
    instrument = SimpleNamespace(
        id=uuid4(),
        symbol="SBIN",
        currency="INR",
        country="IN",
        timezone="Asia/Kolkata",
        venue="NSE",
        asset_class="equity",
        provider_identifiers=[
            SimpleNamespace(provider="yfinance", is_verified=False)
        ],
    )
    quote = MarketQuote(
        instrument_id=instrument.id,
        source="yfinance",
        timestamp=now - timedelta(days=1),
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal("100"),
        volume=Decimal("1000"),
        retrieved_at=now,
        is_synthetic=False,
    )
    monkeypatch.setattr(market_data, "_market_session_state", lambda *_args: "closed")
    monkeypatch.setattr(market_data, "_is_current_market_session", lambda *_args: True)

    unverified = market_data._quote_response(
        instrument,
        quote,
        freshness="stale",
        freshness_message="Historical daily close.",
        is_cached=True,
        is_verified=False,
        provider_request_status="succeeded",
        last_completed_session=None,
    )
    assert unverified.freshness_status == "historical"

    instrument.provider_identifiers[0].is_verified = True
    verified = market_data._quote_response(
        instrument,
        quote,
        freshness="stale",
        freshness_message="Historical daily close.",
        is_cached=True,
        is_verified=True,
        provider_request_status="succeeded",
        last_completed_session=None,
    )
    assert verified.freshness_status == "session_close"


def test_rest_providers_reject_quotes_without_market_timestamps() -> None:
    candidate = InstrumentCandidate(
        provider="test",
        provider_instrument_id="TEST",
        provider_symbol="TEST",
        symbol="TEST",
        display_name="Timestamp Test",
        asset_class="equity",
        venue="TEST",
        currency="USD",
        country="US",
        timezone="UTC",
        is_synthetic=False,
    )

    class TimestamplessDelta(DeltaExchangeProvider):
        def _get_json(self, url, params):
            return {"result": {"close": "10"}}

    class TimestamplessBinance(BinanceProvider):
        def _get_json(self, url, params):
            return {"lastPrice": "10"}

    class TimestamplessUpstox(UpstoxProvider):
        def _authorized_json(self, url, params=None):
            return {
                "data": {
                    "TEST": {
                        "last_price": "10",
                        "ohlc": {},
                    }
                }
            }

    providers = [
        (TimestamplessDelta(), candidate),
        (TimestamplessBinance(), candidate),
        (TimestamplessUpstox("test-token"), candidate),
    ]
    for provider, instrument in providers:
        with pytest.raises(MarketDataProviderError) as error:
            provider.get_latest_quote(instrument)
        assert error.value.code == "provider_quote_timestamp_unavailable"


def _p0h_dhan_candidate(provider_instrument_id: str, venue: str = "NSE"):
    from app.market_data import InstrumentCandidate

    return InstrumentCandidate(
        provider="dhan",
        provider_instrument_id=provider_instrument_id,
        provider_symbol="SBIN",
        symbol="SBIN",
        display_name="State Bank of India",
        asset_class="equity",
        venue=venue,
        currency="INR",
        country="IN",
        timezone="Asia/Kolkata",
        is_synthetic=False,
        is_verified=True,
    )


def test_p0h_canonical_and_bare_dhan_ids_resolve_to_one_instrument_row(test_engine):
    observed_at = datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        first = market_data._upsert_provider_instrument(
            db, _p0h_dhan_candidate("3045|NSE_EQ"), observed_at
        )
        db.flush()
        second = market_data._upsert_provider_instrument(
            db, _p0h_dhan_candidate("3045"), observed_at
        )
        db.commit()
        assert second.id == first.id
        assert db.scalar(select(func.count()).select_from(Instrument)) == 1
        assert db.scalar(select(func.count()).select_from(InstrumentProviderIdentifier)) == 1


def test_p0h_bare_dhan_id_fails_closed_when_segments_are_ambiguous(test_engine):
    from app.market_data import MarketDataProviderError

    observed_at = datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        market_data._upsert_provider_instrument(
            db, _p0h_dhan_candidate("3045|NSE_EQ"), observed_at
        )
        market_data._upsert_provider_instrument(
            db, _p0h_dhan_candidate("3045|BSE_EQ", venue="BSE"), observed_at
        )
        db.flush()
        with pytest.raises(MarketDataProviderError) as error:
            market_data._upsert_provider_instrument(db, _p0h_dhan_candidate("3045"), observed_at)
        assert error.value.code == "instrument_identity_ambiguous"


def test_p0h_live_change_is_never_computed_against_another_source_bar(test_engine):
    from app.market_data import InstrumentCandidate

    observed_at = datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)
    ist = ZoneInfo("Asia/Kolkata")
    prior_session = datetime(2026, 10, 30, 0, 0, tzinfo=ist).astimezone(timezone.utc)
    quote_at = datetime(2026, 11, 2, 10, 30, tzinfo=ist).astimezone(timezone.utc)
    with Session(test_engine) as db:
        instrument = market_data._upsert_provider_instrument(
            db, _p0h_dhan_candidate("3045|NSE_EQ"), observed_at
        )
        db.flush()

        def bar(close: str, source: str) -> MarketBar:
            value = Decimal(close)
            return MarketBar(
                instrument_id=instrument.id,
                interval="1d",
                timestamp=prior_session,
                open=value,
                high=value,
                low=value,
                close=value,
                volume=Decimal("1"),
                source=source,
                retrieved_at=observed_at,
                is_synthetic=False,
            )

        db.add(bar("1431.30", "yfinance"))
        db.commit()
        change, percent, _basis = market_data._live_quote_change(
            db,
            uuid4(),
            instrument,
            quote_at,
            Decimal("1500.00"),
            quote_bar_source="dhan",
        )
        assert change is None and percent is None

        db.add(bar("1400.00", "dhan"))
        db.commit()
        change, percent, _basis = market_data._live_quote_change(
            db,
            uuid4(),
            instrument,
            quote_at,
            Decimal("1500.00"),
            quote_bar_source="dhan",
        )
        assert change == Decimal("100.00")
        assert percent == Decimal("7.1429")


def test_p0h_market_bar_ohlc_round_trip_has_no_float_artefacts(test_engine):
    observed_at = datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        instrument = market_data._upsert_provider_instrument(
            db, _p0h_dhan_candidate("3045|NSE_EQ"), observed_at
        )
        db.flush()
        instrument_id = instrument.id
        value = Decimal("1431.3")
        db.add(
            MarketBar(
                instrument_id=instrument_id,
                interval="1d",
                timestamp=observed_at,
                open=value,
                high=value,
                low=value,
                close=value,
                volume=Decimal("1"),
                source="dhan",
                retrieved_at=observed_at,
                is_synthetic=False,
            )
        )
        db.commit()
    with Session(test_engine) as db:
        stored = db.scalar(select(MarketBar).where(MarketBar.instrument_id == instrument_id))
        assert isinstance(stored.close, Decimal)
        assert stored.close == Decimal("1431.3")
        assert str(stored.close) == "1431.30000000"


def test_p0h2_yahoo_float32_prices_parse_without_float_artefacts():
    import numpy as np
    import pandas as pd

    from app.provider_adapters import YahooFinanceProvider, _provider_text_frame

    index = pd.DatetimeIndex([datetime(2026, 11, 2, tzinfo=timezone.utc)])
    frame = pd.DataFrame(
        {
            "Open": pd.Series([1431.3], index=index, dtype="float32"),
            "High": pd.Series([1431.3], index=index, dtype="float32"),
            "Low": pd.Series([1400.1], index=index, dtype="float32"),
            "Close": pd.Series([np.float32(1431.3)], index=index, dtype="float32"),
            "Volume": pd.Series([5], index=index),
        },
        index=index,
    )
    text_frame = _provider_text_frame(frame)
    assert text_frame.iat[0, 3] == "1431.3"

    provider = object.__new__(YahooFinanceProvider)
    provider._lookback = {}
    instrument = SimpleNamespace(provider_symbol="RELIANCE.NS")
    with patch.object(provider, "_history_frame", return_value=frame):
        bars = provider.get_historical_bars(
            instrument,
            "1d",
            datetime(2026, 11, 1, tzinfo=timezone.utc),
            datetime(2026, 11, 3, tzinfo=timezone.utc),
            10,
        )
    assert len(bars) == 1
    assert bars[0].close == Decimal("1431.30000000")
    assert str(bars[0].close) == "1431.30000000"
    assert isinstance(bars[0].close, Decimal)


def test_p0h2_identity_index_blocks_duplicate_equity_but_allows_segment_split():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex

    index = next(
        item for item in Instrument.__table__.indexes if item.name == "uq_instruments_identity"
    )
    assert index.unique
    assert [column.name for column in index.columns] == [
        "venue",
        "symbol",
        "asset_class",
        "expiry",
        "option_type",
        "strike",
    ]
    ddl = str(CreateIndex(index).compile(dialect=postgresql.dialect()))
    assert "NULLS NOT DISTINCT" in ddl


# ───────────── Dhan 20-level depth: route, mapping and forwarding ─────────────
def _prepare_depth(client, test_engine, monkeypatch, *, provider_id="1333|NSE_EQ", verified=True,
                   venue="NSE", segment_mapping=True):
    register(client, f"depth-{uuid4().hex[:6]}@example.com")
    prepare_dhan_quote(client, test_engine, monkeypatch)
    with Session(test_engine) as session:
        user_session = session.scalar(select(UserSession).where(
            UserSession.token_hash == hash_token(client.cookies.get("session_token"))))
        user_session.user.two_factor_enabled = True
        user_session.two_factor_verified = True
        instrument = Instrument(
            symbol="HDFCBANK", display_name="HDFC Bank", asset_class="equity", venue=venue,
            currency="INR", country="IN", timezone="Asia/Kolkata", created_at=datetime.now(timezone.utc),
        )
        session.add(instrument)
        session.flush()
        if segment_mapping:
            session.add(InstrumentProviderIdentifier(
                instrument_id=instrument.id, provider="dhan", provider_instrument_id=provider_id,
                provider_symbol="HDFCBANK", is_verified=verified, last_seen_at=datetime.now(timezone.utc)))
        session.commit()
        instrument_id = str(instrument.id)
    monkeypatch.setattr(market_data, "_market_session_state", lambda *_a, **_k: "open")
    monkeypatch.setattr(market_data, "_default_market_data_source", lambda *_a, **_k: "dhan")
    monkeypatch.setattr(market_data, "_fresh_dhan_tokens_worker",
                        lambda *_a, **_k: {"access_token": "token-value", "client_id": "client-value"})
    return instrument_id


def _depth_ws(client, instrument_id):
    return client.websocket_connect(
        f"/api/v1/market-data/instruments/{instrument_id}/depth",
        headers={"Origin": settings.frontend_origin},
    )


def _levels(start_price, filled=5):
    return [
        {"price": Decimal(start_price) + index if index < filled else Decimal("0"),
         "quantity": 100 * (index + 1) if index < filled else 0, "orders": index + 1 if index < filled else 0}
        for index in range(20)
    ]


def test_depth_route_accepts_canonical_mapping_and_forwards_only_real_levels(client, test_engine, monkeypatch):
    instrument_id = _prepare_depth(client, test_engine, monkeypatch)
    joined: dict = {}
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait({"type": "status", "status": "subscribed"})
    queue.put_nowait({"type": "depth", "instrument_id": instrument_id, "depth": {
        "timestamp": datetime(2026, 11, 5, 5, 0, tzinfo=timezone.utc),
        "bids": _levels("1500"), "asks": _levels("1501")}})

    async def join(feed, _group, subscriptions, _token, _tokens):
        joined.update(feed=feed, subscriptions=subscriptions)
        return queue

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join)
    with _depth_ws(client, instrument_id) as stream:
        assert stream.receive_json()["status"] == "connecting"
        assert stream.receive_json()["status"] == "subscribed"
        depth = stream.receive_json()
    # the bare numeric security id and NSE_EQ segment (from the canonical SECURITY_ID|SEGMENT) are subscribed
    assert joined["feed"] == "depth"
    assert joined["subscriptions"] == {instrument_id: ("NSE_EQ", "1333")}
    assert depth["type"] == "depth" and depth["instrument_id"] == instrument_id
    assert len(depth["bids"]) == 5 and len(depth["asks"]) == 5  # empty zero slots are not levels
    assert depth["bids"][0] == {"price": "1500", "quantity": 100, "orders": 1}
    assert depth["timestamp"].startswith("2026-11-05T05:00:00") and depth["timestamp_basis"] == "server_received_at"
    assert all(Decimal(level["price"]) > 0 and level["quantity"] > 0 for level in depth["bids"] + depth["asks"])


def test_depth_route_still_accepts_legacy_bare_security_id(client, test_engine, monkeypatch):
    instrument_id = _prepare_depth(client, test_engine, monkeypatch, provider_id="1333")
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait({"type": "status", "status": "subscribed"})

    async def join(_feed, _group, subscriptions, *_a):
        assert subscriptions == {instrument_id: ("NSE_EQ", "1333")}
        return queue

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join)
    with _depth_ws(client, instrument_id) as stream:
        assert stream.receive_json()["status"] == "connecting"
        assert stream.receive_json()["status"] == "subscribed"


@pytest.mark.parametrize("kwargs,reason", [
    ({"verified": False}, "mapping_unverified"),
    ({"segment_mapping": False}, "mapping_missing"),
    ({"provider_id": "1333|BSE_EQ"}, "mapping_segment_mismatch"),
    ({"provider_id": "ABC|NSE_EQ"}, "mapping_malformed"),
    ({"venue": "BSE"}, "unsupported_venue"),
])
def test_depth_route_reports_the_specific_reason_instead_of_a_generic_mapping_error(
    client, test_engine, monkeypatch, kwargs, reason
):
    instrument_id = _prepare_depth(client, test_engine, monkeypatch, **kwargs)

    async def must_not_join(*_a):
        raise AssertionError("an unverified or unsupported instrument must never reach the upstream feed")

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", must_not_join)
    with _depth_ws(client, instrument_id) as stream:
        message = stream.receive_json()
    assert message["status"] == "unsupported" and message["reason"] == reason and message["message"]


def test_depth_route_reports_no_data_instead_of_loading_forever(client, test_engine, monkeypatch):
    instrument_id = _prepare_depth(client, test_engine, monkeypatch)
    monkeypatch.setattr(market_data, "DEPTH_POLL_SECONDS", 0.05)
    monkeypatch.setattr(market_data, "DEPTH_NO_DATA_AFTER_SECONDS", 0.0)
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait({"type": "status", "status": "subscribed"})

    async def join(*_a):
        return queue

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join)
    with _depth_ws(client, instrument_id) as stream:
        assert stream.receive_json()["status"] == "connecting"
        assert stream.receive_json()["status"] == "subscribed"
        no_data = stream.receive_json()
    assert no_data["status"] == "no_data" and "entitlement" in no_data["message"]


def test_depth_route_marks_levels_stale_when_updates_stop(client, test_engine, monkeypatch):
    instrument_id = _prepare_depth(client, test_engine, monkeypatch)
    monkeypatch.setattr(market_data, "DEPTH_POLL_SECONDS", 0.05)
    monkeypatch.setattr(settings, "watchlist_feed_stale_after_seconds", 0)
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait({"type": "depth", "instrument_id": instrument_id, "depth": {
        "timestamp": datetime.now(timezone.utc), "bids": _levels("10"), "asks": _levels("11")}})

    async def join(*_a):
        return queue

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join)
    with _depth_ws(client, instrument_id) as stream:
        assert stream.receive_json()["status"] == "connecting"
        assert stream.receive_json()["type"] == "depth"
        stale = stream.receive_json()
    assert stale["status"] == "stale"


def test_depth_route_surfaces_the_actual_upstream_failure_reason(client, test_engine, monkeypatch):
    instrument_id = _prepare_depth(client, test_engine, monkeypatch)
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait({"type": "error", "status_code": 4403,
                      "message": "Dhan depth feed closed code=4403 reason=depth entitlement missing"})

    async def join(*_a):
        return queue

    monkeypatch.setattr(market_data.dhan_live_feed_hub, "join", join)
    with _depth_ws(client, instrument_id) as stream:
        assert stream.receive_json()["status"] == "connecting"
        failed = stream.receive_json()
    assert failed["status"] == "failed" and "entitlement missing" in failed["message"]


def test_repeated_instrument_search_is_idempotent_and_returns_200(client: TestClient, test_engine) -> None:
    register(client, "repeat-search@example.com")
    first = client.get("/api/v1/market-data/instruments?query=ALPHA&limit=30")
    assert first.status_code == 200, first.text
    with Session(test_engine) as db:
        rows_after_first = db.scalar(select(func.count()).select_from(Instrument))
    for _ in range(3):
        again = client.get("/api/v1/market-data/instruments?query=ALPHA&limit=30")
        assert again.status_code == 200, again.text
        assert sorted(item["id"] for item in again.json()) == sorted(item["id"] for item in first.json())
    with Session(test_engine) as db:
        assert db.scalar(select(func.count()).select_from(Instrument)) == rows_after_first


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [(15, 14, "open"), (15, 20, "open"), (15, 29, "open"), (15, 31, "closed")],
)
def test_nse_session_has_no_pre_close_gap_in_either_classifier(hour, minute, expected) -> None:
    from app.services.price_freshness import resolve_market_price

    instrument = SimpleNamespace(country="IN", timezone="Asia/Kolkata")
    now = datetime(2026, 10, 26, hour, minute, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc)

    assert market_data._market_session_state(instrument, now) == expected
    resolved = resolve_market_price(
        instrument,
        price=Decimal("100"),
        provider="dhan",
        observed_at=now,
        now=now,
        is_official_close=False,
    )
    assert resolved["session_state"] == expected


def test_rail_summary_groups_sectors_and_counts_breadth_from_stored_closes_only(
    client: TestClient, test_engine
) -> None:
    register(client, "rail@example.com")
    today, yesterday = date(2026, 10, 27), date(2026, 10, 26)  # Tue / Mon
    stamp = lambda d: datetime(d.year, d.month, d.day, tzinfo=timezone.utc)  # noqa: E731
    now = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        user_id = db.scalar(select(UserSession.user_id))
        made = {}
        for symbol in ("UPCO", "DOWNCO", "DIVCO", "GAPCO", "NOBARS"):
            made[symbol] = Instrument(
                symbol=symbol, display_name=symbol, asset_class="equity", venue="NSE", currency="INR",
                country="IN", timezone="Asia/Kolkata", is_synthetic=False, relink_required=False,
                created_at=now,
            )
            db.add(made[symbol])
        db.flush()

        def bars(symbol, closes: dict[date, str], source="dhan"):
            for session, close in closes.items():
                db.add(MarketBar(
                    instrument_id=made[symbol].id, interval="1d", timestamp=stamp(session), open=Decimal(close),
                    high=Decimal(close), low=Decimal(close), close=Decimal(close), volume=Decimal("1"),
                    source=source, retrieved_at=now, is_synthetic=False,
                ))

        bars("UPCO", {today: "110", yesterday: "100"})
        bars("DOWNCO", {today: "90", yesterday: "100"})
        bars("DIVCO", {today: "99", yesterday: "100"})            # -1% unadjusted, flat once the 1.00 dividend is applied
        bars("GAPCO", {today: "50", date(2026, 10, 22): "48"})     # previous session not stored
        db.add(CorporateAction(
            user_id=user_id, instrument_id=made["DIVCO"].id, action_type="dividend",
            ex_date=today, amount=Decimal("1"), source="manual", created_at=now,
        ))
        db.add(ValuationProviderInput(
            instrument_id=made["UPCO"].id, provider="dhan", metric="sector", text_value="Energy", fetched_at=now,
        ))
        db.add(ValuationProviderInput(
            instrument_id=made["DOWNCO"].id, provider="yfinance", metric="sector", text_value="Utilities", fetched_at=now,
        ))
        db.commit()
        ids = ",".join(str(item.id) for item in made.values())

    response = client.get("/api/v1/market-data/rail-summary", params={"instrument_ids": ids})
    assert response.status_code == 200, response.text
    body = response.json()
    by_symbol = {row["symbol"]: row for row in body["instruments"]}
    assert body["as_of_session"] == "2026-10-27"
    assert (by_symbol["UPCO"]["status"], by_symbol["UPCO"]["change_percent"]) == ("advancing", "10.00")
    assert (by_symbol["DOWNCO"]["status"], by_symbol["DOWNCO"]["change_percent"]) == ("declining", "-10.00")
    assert (by_symbol["DIVCO"]["status"], by_symbol["DIVCO"]["change_percent"]) == ("unchanged", "0.00")
    assert by_symbol["GAPCO"]["status"] == "unknown" and "2026-10-26" in by_symbol["GAPCO"]["reason"]
    assert by_symbol["GAPCO"]["missing_previous_date"] == "2026-10-26"  # the client may request this real bar
    assert by_symbol["UPCO"]["missing_previous_date"] is None
    assert by_symbol["NOBARS"]["status"] == "unknown" and by_symbol["NOBARS"]["reason"] == "no stored daily close"
    assert body["breadth"] == {"advancing": 1, "declining": 1, "unchanged": 1, "unknown": 2, "total": 5}
    assert (by_symbol["UPCO"]["sector"], by_symbol["UPCO"]["sector_source"]) == ("Energy", "dhan")
    assert (by_symbol["DOWNCO"]["sector"], by_symbol["DOWNCO"]["sector_source"]) == ("Utilities", "yfinance")
    assert by_symbol["GAPCO"]["sector"] is None  # unclassified stays unknown, never guessed
    assert "not the whole market" in body["scope"]
    assert client.get("/api/v1/market-data/rail-summary", params={"instrument_ids": "nope"}).status_code == 422

