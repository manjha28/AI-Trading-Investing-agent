"""After the close the evening top-up rebuilds the stored zone board, so the board covers the whole session before the next open (test data: fixed instants, no market data)."""
from datetime import datetime, timezone

from app import master_bar_refresh as mbr

DURING = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)     # 11:30 IST, a Thursday
AFTER = datetime(2026, 12, 17, 20, 30, tzinfo=timezone.utc)    # 02:00 IST the next day


def _setup(monkeypatch):
    built: list = []
    monkeypatch.setattr(mbr, "dhan_users", lambda db: [])
    monkeypatch.setattr(mbr, "_rebuild_zone_board", lambda now: built.append(now))
    monkeypatch.setattr(mbr, "_after_close", {"last": None, "tries": {}})
    return built


def test_first_after_close_pass_rebuilds_the_board_once(monkeypatch):
    built = _setup(monkeypatch)
    mbr.run_pass(AFTER)
    assert built == [AFTER]
    mbr._after_close["last"] = None                              # let the next pass run; nothing was topped up, so no second build
    mbr.run_pass(AFTER)
    assert built == [AFTER]


def test_no_rebuild_from_this_loop_during_the_session(monkeypatch):
    built = _setup(monkeypatch)
    mbr.run_pass(DURING)
    assert built == []
