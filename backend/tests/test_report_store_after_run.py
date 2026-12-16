"""A run by hand rebuilds the stored report; if a build is already running, one more build follows it."""
import threading
import uuid

from app.services import report_store


def test_build_queued_after_a_running_build(monkeypatch):
    user = uuid.uuid4()
    started, release, builds = threading.Event(), threading.Event(), []

    def fake_build(db, user_id, now=None):
        builds.append(user_id)
        if len(builds) == 1:
            started.set()
            release.wait(5)
        return {}

    class FakeSession:
        def __init__(self, *_a, **_k): ...
        def __enter__(self): return self
        def __exit__(self, *_a): return False

    monkeypatch.setattr(report_store, "build_and_store", fake_build)
    monkeypatch.setattr(report_store, "Session", FakeSession)
    assert report_store.refresh_in_background(user) is True
    assert started.wait(5)
    assert report_store.refresh_in_background(user, after_current=True) is False
    release.set()
    for _ in range(100):
        if user not in report_store._building:
            break
        threading.Event().wait(0.05)
    assert builds == [user, user]
    assert user not in report_store._building and user not in report_store._again
