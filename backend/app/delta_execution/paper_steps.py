"""The live entry sequence replayed for a PAPER trade against a mock adapter. Nothing here imports the order client or can reach Delta.

Every step is marked simulated: a simulated "read back" says what the mock holds, never what Delta holds. Real confirmation is only ever recorded by
delta_execution.service on a live order."""
from __future__ import annotations

from decimal import Decimal
from typing import Any


class MockDeltaAdapter:
    """In-memory stand-in for the two Delta calls the live path makes after a fill. `refuse` and `drop` let tests force the two failures."""

    def __init__(self, *, refuse: bool = False, drop: bool = False) -> None:
        self.refuse, self.drop, self.legs = refuse, drop, set()

    def add_position_bracket(self, side: str, fill: Decimal, stop: Decimal, target: Decimal) -> bool:
        passed = not (min(stop, target) < fill < max(stop, target)) or (stop > target if side == "buy" else stop < target)
        if self.refuse or passed:                    # Delta refuses a stop or target the price has already passed
            return False
        if not self.drop:
            self.legs = {"stop_loss_order", "take_profit_order"}
        return True

    def read_back(self) -> bool:
        return {"stop_loss_order", "take_profit_order"} <= self.legs


def paper_steps(side: str, level: Decimal, fill: Decimal, stop: Decimal, target: Decimal, adapter: MockDeltaAdapter | None = None) -> list[dict[str, Any]]:
    adapter = adapter or MockDeltaAdapter()
    out: list[dict[str, Any]] = []

    def step(name: str, ok: bool, detail: str) -> None:
        out.append({"step": name, "ok": ok, "simulated": True, "detail": detail})

    step("entry", True, f"{side} entry for the {level} signal with stop and target attached")
    step("fill", True, f"filled at {fill}")
    added = adapter.add_position_bracket(side, fill, stop, target)
    step("bracket", added, f"stop {stop} and target {target} {'added to the position' if added else 'refused'}")
    seen = adapter.read_back()
    step("read_back", seen, "stop and target present in the mock" if seen else "stop and target missing in the mock")
    if not seen:
        step("protection_failure", False, "the position would be closed at market (reduce-only)")
    return out
