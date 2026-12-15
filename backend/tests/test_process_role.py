"""PROCESS_ROLE: which process runs which background job, so the heavy passes leave the web process."""
import asyncio

from app import process_role
from app.config import settings


def test_all_runs_everything(monkeypatch):
    monkeypatch.setattr(settings, "process_role", "all")
    assert process_role.runs_here("research_daily") and process_role.runs_here("zone_feed") and process_role.serves_web()
    assert process_role.lock_key() == process_role.WEB_LOCK_KEY


def test_web_and_worker_split_the_jobs(monkeypatch):
    monkeypatch.setattr(settings, "process_role", "web")
    assert not process_role.runs_here("research_daily") and not process_role.runs_here("ipo_watch") and not process_role.runs_here("jobs")
    assert process_role.runs_here("zone_feed") and process_role.runs_here("delta_live") and process_role.runs_here("buy_band_alerts")
    assert process_role.serves_web() and process_role.lock_key() == process_role.WEB_LOCK_KEY
    monkeypatch.setattr(settings, "process_role", "worker")
    assert process_role.runs_here("research_daily") and process_role.runs_here("ipo_watch") and process_role.runs_here("jobs")
    assert not process_role.runs_here("zone_feed") and not process_role.runs_here("delta_live") and not process_role.runs_here("universe_quotes")
    assert not process_role.serves_web() and process_role.lock_key() == process_role.WORKER_LOCK_KEY


def test_unknown_role_falls_back_to_all(monkeypatch):
    monkeypatch.setattr(settings, "process_role", "nonsense")
    assert process_role.role() == "all"


def test_leader_skips_a_loop_of_the_other_role(monkeypatch):
    from app import main
    monkeypatch.setattr(settings, "process_role", "web")
    ran: list[str] = []

    async def loop() -> None:
        ran.append("ran")

    async def go() -> None:
        task = main._leader(loop, "research_daily")
        await task
        assert task.done() and task.result() is None
    asyncio.run(go())
    assert ran == []


def test_ipo_page_built_once_per_minute():
    from app.api import ipo
    calls: list[int] = []
    build = lambda: calls.append(1) or {"n": len(calls)}  # noqa: E731
    assert ipo._cached("k", build) == {"n": 1}
    assert ipo._cached("k", build) == {"n": 1} and calls == [1]
    ipo.clear_cache()
    assert ipo._cached("k", build) == {"n": 2}
