"""GET /market-data/universe/stats: 52-week range, relative volume and delivery %. Rows below are TEST DATA only."""
from collections.abc import Iterator
from datetime import date, datetime, time, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import market_data, market_watch_stats
from app.db import Base, get_db
from app.main import app
from app.models import CorporateAction, Instrument, InstrumentProviderIdentifier, MarketBar, User
from app.models.delivery import DeliveryPercentage


@pytest.fixture
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    market_watch_stats._cache.clear()
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture
def client(engine) -> Iterator[TestClient]:
    def override_get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def login(client: TestClient, engine, email: str = "stats@example.com") -> None:
    creds = {"email": email, "password": "correct-horse-battery"}
    assert client.post("/api/v1/auth/register", json=creds).status_code == 202
    assert client.post("/api/v1/auth/login", json=creds).status_code == 200
    with Session(engine) as db:
        db.scalar(select(User).where(User.email == email)).email_verified = True
        db.commit()


def stock(db: Session, symbol: str) -> Instrument:
    now = datetime.now(timezone.utc)
    inst = Instrument(symbol=symbol, display_name=f"{symbol} Ltd", asset_class="equity", venue="NSE", currency="INR", country="IN",
                      timezone="Asia/Kolkata", is_synthetic=False, relink_required=False, created_at=now)
    db.add(inst)
    db.flush()
    db.add(InstrumentProviderIdentifier(instrument_id=inst.id, provider="dhan", provider_instrument_id=f"{abs(hash(symbol)) % 90000}|NSE_EQ",
                                        provider_symbol=symbol, is_verified=True, last_seen_at=now))
    return inst


def sessions(n: int) -> list[date]:
    """The last n completed NSE sessions, newest first, from the app's own calendar."""
    probe = Instrument(symbol="P", timezone="Asia/Kolkata", country="IN", venue="NSE")
    out = [market_data._last_completed_session(probe, datetime.now(timezone.utc))]
    while len(out) < n:
        ref = datetime.combine(out[-1], time.min, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc)
        out.append(market_data._expected_market_session_date(probe, ref))
    return out


def bars(db: Session, inst: Instrument, days: list[date], closes: list[str], volumes: list[str] | None = None) -> None:
    now = datetime.now(timezone.utc)
    for i, (d, c) in enumerate(zip(days, closes)):
        price = Decimal(c)
        db.add(MarketBar(instrument_id=inst.id, interval="1d", timestamp=datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
                         open=price, high=price + 1, low=price - 1, close=price, volume=Decimal(volumes[i] if volumes else "1000"),
                         source="dhan", retrieved_at=now, is_synthetic=False))


def test_range_relative_volume_and_delivery_come_from_stored_data(client, engine):
    login(client, engine)
    days = sessions(240)
    with Session(engine) as db:
        full = stock(db, "FULLCO")
        closes = [str(100 + abs(i % 40 - 20)) for i in range(240)]   # a smooth wave between 100 and 120, no split-like jump
        volumes = ["3000"] + ["1000"] * 239                          # last session three times the usual volume
        bars(db, full, days, closes, volumes)
        short = stock(db, "NEWCO")
        bars(db, short, days[:30], ["50"] * 30)
        split = stock(db, "SPLITCO")
        bars(db, split, days, ["100"] * 100 + ["200"] * 140)         # close halves overnight: an unadjusted 1:2 split
        for i, d in enumerate(days[:4]):
            db.add(DeliveryPercentage(symbol="FULLCO", session_date=d, series="EQ", deliv_per=Decimal(["60", "40", "40", "40"][i])))
        db.commit()
        ids = {i.symbol: str(i.id) for i in (full, short, split)}

    body = client.get("/api/v1/market-data/universe/stats").json()
    assert body["disclaimer"] == "Decision support, not investment advice."
    full = body["stats"][ids["FULLCO"]]
    assert Decimal(full["week52_high"]) == Decimal("121") and Decimal(full["week52_low"]) == Decimal("99")
    assert full["rel_volume"] == "3.00" and full["rel_volume_day"] == days[0].isoformat()
    assert full["delivery_pct"] == "60.0" and full["delivery_avg"] == "40.0"
    short = body["stats"][ids["NEWCO"]]
    assert short["week52_high"] is None and "30 stored sessions" in short["week52_reason"]
    assert short["delivery_pct"] is None and short["delivery_reason"]
    split = body["stats"][ids["SPLITCO"]]
    assert split["week52_high"] is None and "split or bonus" in split["week52_reason"]


def test_stale_bars_are_never_shown_as_current_and_a_recorded_split_hides_the_range(client, engine):
    login(client, engine)
    days = sessions(260)
    with Session(engine) as db:
        old = stock(db, "OLDCO")
        bars(db, old, days[10:], [str(100 + (i % 20)) for i in range(250)])   # newest stored bar is ten sessions behind
        rec = stock(db, "RECCO")
        bars(db, rec, days[:220], [str(100 + (i % 20)) for i in range(220)])
        user_id = db.scalar(select(User.id))
        db.add(CorporateAction(user_id=user_id, instrument_id=rec.id, action_type="split", ex_date=days[50], ratio=Decimal("2"),
                               source="manual", created_at=datetime.now(timezone.utc)))
        db.commit()
        ids = {"OLDCO": str(old.id), "RECCO": str(rec.id)}

    stats = client.get("/api/v1/market-data/universe/stats").json()["stats"]
    assert stats[ids["OLDCO"]]["stale"] is True and stats[ids["OLDCO"]]["week52_high"] is None and stats[ids["OLDCO"]]["rel_volume"] is None
    assert stats[ids["RECCO"]]["week52_high"] is None and "split or bonus" in stats[ids["RECCO"]]["week52_reason"]


def test_stats_need_a_verified_session(client):
    assert client.get("/api/v1/market-data/universe/stats").status_code in (401, 403)
