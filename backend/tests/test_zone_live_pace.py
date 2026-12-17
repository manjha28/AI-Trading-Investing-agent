"""The zone board's live loop keeps its live-zone stocks current: a pass stops at its time budget (the rest wait for the next pass), and the 1-minute
rotation leaves those stocks to it while its passes are recent (test data: stubs and fixed instants, no market data, no provider call)."""
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from app import master_bar_refresh as mbr
from app import zone_live_refresh as zl

DURING = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)     # 11:30 IST, a Thursday


def test_covered_stocks_only_while_the_last_pass_is_recent(monkeypatch):
    a = uuid4()
    monkeypatch.setattr(zl, "_covered", {"ids": frozenset(), "at": None})
    assert zl.covered_ids(DURING) == frozenset()
    zl._covered.update(ids=frozenset({a}), at=DURING)
    assert zl.covered_ids(DURING + timedelta(minutes=2)) == {a}
    assert zl.covered_ids(DURING + timedelta(minutes=7)) == frozenset()        # the loop stopped: the rotation takes these stocks back


def test_rotation_skips_the_stocks_the_zone_loop_refreshes_every_pass(monkeypatch):
    a, b = SimpleNamespace(id=uuid4(), symbol="A"), SimpleNamespace(id=uuid4(), symbol="B")
    asked: list = []
    monkeypatch.setattr(mbr, "dhan_users", lambda db: [SimpleNamespace(id=uuid4())])
    monkeypatch.setattr(mbr.lab, "master_instruments", lambda db, uid, limit=None: [a, b])
    monkeypatch.setattr(mbr.fts, "session_open", lambda now: True)
    monkeypatch.setattr(mbr.fts, "refresh_bars", lambda db, user, inst, now, max_seconds=None: asked.extend(i.symbol for i in inst) or {})
    monkeypatch.setattr(zl, "covered_ids", lambda now: frozenset({a.id}))
    mbr.run_pass(DURING)
    assert asked == ["B"]


class _DB:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, model, key):
        return SimpleNamespace(id=key, symbol=str(key)[:4])


def _chunk_setup(monkeypatch):
    from app.api import market_data as md
    from app.services import history_backfill
    synced: list = []
    monkeypatch.setattr(zl, "Session", lambda engine: _DB())
    monkeypatch.setattr(zl, "_pace", lambda: None)
    monkeypatch.setattr(md, "market_data_provider_for_user", lambda db, uid: object())
    monkeypatch.setattr(history_backfill, "_sync", lambda md_, db, user, provider, inst, since, until, interval, limit: synced.append(inst.id))
    return synced


def test_a_pass_stops_at_its_budget_and_returns_what_it_did_not_reach(monkeypatch):
    synced = _chunk_setup(monkeypatch)
    ids = [uuid4() for _ in range(3)]
    out = zl.refresh_chunk(uuid4(), ids, DURING, DURING, None, time.monotonic() - 1)
    assert synced == [] and out["skipped"] == ids and out["done"] == 0
    out = zl.refresh_chunk(uuid4(), ids, DURING, DURING, None, None)
    assert synced == ids and out["skipped"] == [] and out["done"] == 3
