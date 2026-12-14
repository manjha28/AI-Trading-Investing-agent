"""Buy band Telegram alerts: one alert per stock per session, nothing more until the 3:15 PM table. All rows and prices here are TEST DATA."""
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.buy_band_alerts import band_hit, check, slot_for, summary_lines, watch_list
from app.db import Base
from app.models import BuyBandAlert, Instrument, InstrumentProviderIdentifier, User

T1030 = datetime(2026, 12, 15, 5, 0, 20, tzinfo=timezone.utc)        # Tuesday 10:30 IST
T1045 = T1030 + timedelta(minutes=15)
T1515 = datetime(2026, 12, 15, 9, 45, 20, tzinfo=timezone.utc)      # 15:15 IST


def card(iid, symbol, bucket_decision, low, high, horizon="swing", stale=False):
    eng = {h: {"decision": "watch"} for h in ("swing", "positional", "long_term")}
    eng[horizon] = {"decision": bucket_decision}
    return {"instrument_id": str(iid), "symbol": symbol, "stale": stale, "engine": {"horizons": eng},
            "levels": {horizon: {"status": "available", "entry_zone": {"low": low, "high": high}}}}


def bar(at, close):
    return SimpleNamespace(timestamp=at, close=Decimal(close))


def setup():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = Session(engine)
    user = User(id=uuid4(), email=f"{uuid4()}@example.invalid", password_hash="x", email_verified=True, created_at=T1030)
    db.add(user)
    items = []
    for n, symbol in enumerate(("AAA", "BBB", "CCC"), start=1):
        i = Instrument(id=uuid4(), symbol=symbol, display_name=symbol, asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                       is_synthetic=False, relink_required=False, created_at=T1030)
        db.add(i)
        db.flush()
        db.add(InstrumentProviderIdentifier(instrument_id=i.id, provider="dhan", provider_instrument_id=f"{n}|NSE_EQ", provider_symbol=symbol, is_verified=True, last_seen_at=T1030))
        items.append(i)
    db.commit()
    a, b, c = items
    payload = {"buckets": {"buy": [card(a.id, "AAA", "buy_now", "100", "105")],
                           "setup_waiting": [card(b.id, "BBB", "buy_on_trigger", "50.5", "52", horizon="positional"), card(c.id, "CCC", "buy_on_trigger", "10", "11")],
                           "radar": [card(uuid4(), "RRR", "watch", "1", "2")]}}
    return db, user, payload


class Outbox:
    def __init__(self):
        self.calls = []

    def __call__(self, lines, header="", monospace=False, also_group=False):
        assert also_group
        self.calls.append({"lines": lines, "header": header, "monospace": monospace})
        return True


def test_slots_follow_quarter_hours_in_nse_hours_only():
    assert slot_for(T1030) == time(10, 30)
    assert slot_for(T1030 + timedelta(minutes=14)) == time(10, 30)
    assert slot_for(T1515 + timedelta(minutes=10)) == time(15, 15)
    assert slot_for(datetime(2026, 12, 15, 3, 50, tzinfo=timezone.utc)) is None          # 09:20 IST, before the first check
    assert slot_for(datetime(2026, 12, 15, 10, 0, 30, tzinfo=timezone.utc)) is None      # 15:30 IST, closed
    assert slot_for(datetime(2026, 12, 19, 5, 0, tzinfo=timezone.utc)) is None           # Saturday


def test_watch_list_takes_current_buy_cards_with_a_band():
    payload = {"buckets": {"buy": [card(uuid4(), "OK", "buy_now", "10", "11"), card(uuid4(), "OLD", "buy_now", "10", "11", stale=True)],
                           "setup_waiting": [card(uuid4(), "NOBAND", "buy_on_trigger", None, "11")], "hold": [card(uuid4(), "HELD", "buy_now", "10", "11")]}}
    assert [i["symbol"] for i in watch_list(payload)] == ["OK"]
    bands = watch_list(payload)[0]["bands"]
    assert bands[0]["low"] == Decimal("10") and band_hit(Decimal("10.5"), bands) and band_hit(Decimal("11.01"), bands) is None and band_hit(None, bands) is None


def test_one_alert_per_stock_then_only_the_315_table():
    db, user, payload = setup()
    out = Outbox()
    prices = {"NSE_EQ": {"1": bar(T1030, "103"), "2": bar(T1030, "53"), "3": bar(T1030 - timedelta(days=1), "10.5")}}   # CCC has not traded today
    r = check(db, user.id, payload, lambda req: prices, T1030, send_lines=out)
    assert r["new_hits"] == 1 and len(out.calls) == 1 and "AAA" in out.calls[0]["lines"][0] and "Buy now" in out.calls[0]["lines"][0]

    prices = {"NSE_EQ": {"1": bar(T1045, "104"), "2": bar(T1045, "51"), "3": bar(T1045, "12")}}
    r = check(db, user.id, payload, lambda req: prices, T1045, send_lines=out)
    assert r["new_hits"] == 1 and len(out.calls) == 2                       # BBB is new; AAA, still in its band, is not alerted again
    assert out.calls[1]["lines"][0].startswith("BBB") and "Buy on trigger" in out.calls[1]["lines"][0] and len(out.calls[1]["lines"]) == 2

    r = check(db, user.id, payload, lambda req: prices, T1045 + timedelta(minutes=15), send_lines=out)
    assert r["new_hits"] == 0 and len(out.calls) == 2                       # nothing new, nothing sent

    prices = {"NSE_EQ": {"1": bar(T1515, "106"), "2": bar(T1515, "51.5"), "3": bar(T1515, "10.2")}}
    r = check(db, user.id, payload, lambda req: prices, T1515, send_lines=out)
    assert r["summary"] and r["new_hits"] == 1                               # CCC reached its band at 15:15: reported in the table, no separate alert
    table = out.calls[2]
    assert table["monospace"] and "3 of 3" in table["header"]
    body = "\n".join(table["lines"])
    assert "10:30" in body and "10:45" in body and "15:15" in body and "50.50-52.00" in body and "106.00" in body
    check(db, user.id, payload, lambda req: prices, T1515 + timedelta(minutes=5), send_lines=out)
    assert len(out.calls) == 4                                               # table + legend, sent once
    assert db.scalar(select(BuyBandAlert).where(BuyBandAlert.kind == "summary")).telegram_sent


def test_summary_marks_stocks_that_did_not_reach_the_band():
    db, user, payload = setup()
    lines = summary_lines(watch_list(payload), {}, {})
    assert lines[0].split()[:2] == ["Stock", "Type"] and all(line.rstrip().endswith("No") for line in lines[2:]) and len(lines) == 5
