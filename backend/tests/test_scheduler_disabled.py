"""SCHEDULER_DISABLED must stop every background loop from starting."""
import inspect

from app import main


def test_scheduler_disabled_stops_every_loop(monkeypatch):
    monkeypatch.setattr(main.sys, "modules", {})          # as outside pytest
    monkeypatch.setattr(main.settings, "scheduler_disabled", False)
    assert main.background_loops_enabled()
    monkeypatch.setattr(main.settings, "scheduler_disabled", True)
    assert not main.background_loops_enabled()
    # every start in the lifespan is gated by that one answer: each one sits under an "if ... run_background" block
    lines = inspect.getsource(main.lifespan).split("    try:\n        yield")[0].splitlines()
    gated = False
    for line in lines:
        if line.startswith("    if "):
            gated = "run_background" in line
        elif line.startswith("    ") and not line.startswith("     "):
            gated = False
        if any(call in line for call in ("create_task(", "_leader(")):
            assert gated, f"not gated: {line.strip()}"
