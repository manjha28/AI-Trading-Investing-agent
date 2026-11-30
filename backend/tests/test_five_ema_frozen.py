"""Frozen 5 EMA short paper test. All candles here are SYNTHETIC TEST DATA on a mocked transport; they never reach a runtime path."""
import ast
import inspect
from datetime import timedelta
from decimal import Decimal as D

import httpx
import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crypto_delta import five_ema_frozen as frozen
from app.delta_execution import client as order_client
from app.delta_lab import five_ema_close, five_ema_final
from app.models.five_ema_paper import FiveEmaFrozenSignal
from tests.test_crypto_delta import _live_fixture, client, engine, login  # noqa: F401

T0 = int(frozen.START.timestamp())


def _frame(minutes=4000, seed=3, start=T0 - 86400):
    rng = np.random.default_rng(seed)
    close = 60000 * np.exp(np.cumsum(rng.normal(0, 0.0006, minutes)))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.0003, minutes)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.0003, minutes)))
    return pd.DataFrame({"t": start + 60 * np.arange(minutes), "o": open_.round(1), "h": high.round(1), "l": low.round(1), "c": close.round(1)})


def test_the_paper_path_cannot_reach_the_order_client(client, engine, monkeypatch):
    tree = ast.parse(inspect.getsource(frozen))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any("execution" in (name or "") for name in imported)

    def boom(*_a, **_k):
        raise AssertionError("the order client must never be built")

    monkeypatch.setattr(order_client.DeltaOrderClient, "__init__", boom)
    login(client, engine, "frozen@example.com")
    _live_fixture(engine, monkeypatch, armed=True)                       # even with live armed and a live-flagged test
    frame = _frame()

    def handler(request):
        start, end = int(request.url.params["start"]), int(request.url.params["end"])
        rows = frame[(frame.t >= start) & (frame.t < end)]
        return httpx.Response(200, json={"success": True, "result": [{"time": int(r.t), "open": str(r.o), "high": str(r.h), "low": str(r.l), "close": str(r.c), "volume": "1"} for r in rows.itertuples()]})

    now = frozen.START + timedelta(days=1)
    with Session(engine) as db:
        added = frozen.run_pass(db, now, transport=httpx.MockTransport(handler), force=True)
        rows = list(db.scalars(select(FiveEmaFrozenSignal)))
        assert added == len(rows) > 0 and {r.variant for r in rows} == {"5R", "6R"}
        assert all(int(r.signal_time.replace(tzinfo=frozen.timezone.utc).timestamp()) >= T0 for r in rows)    # nothing before 30 Nov counts
        assert {r.status for r in rows} >= {"closed", "not_triggered"}
        assert frozen.run_pass(db, now, transport=httpx.MockTransport(handler), force=True) == 0              # replaying adds nothing twice
    got = client.get("/api/v1/crypto-delta/five-ema-frozen")
    assert got.status_code == 200 and got.json()["paper_only"] is True and got.json()["code_hash"] == frozen.code_hash()


def test_replay_gives_the_same_trades_as_the_study():
    frame = _frame(minutes=9000, seed=11, start=T0)
    data = frozen.build(frame)
    since = int(data[3][0])
    for rr in (5, 6):
        study = five_ema_final.actual(data, rr)
        engine_trades = five_ema_close.simulate(data, [o for o in five_ema_close.orders(data[2], "whole candle", "ema") if o[2] < 0], f"{rr}R", 0.0005)
        got = [r for r in frozen.replay(frame, rr, since) if r["status"] == "closed"]
        assert len(study) == len(engine_trades) and len(got) in (len(study), len(study) - 1) and len(got) > 20
        for mine, theirs in zip(got, study.itertuples()):
            assert mine["entry_time"] == theirs.t and abs(mine["fill"] - theirs.entry) < 1e-9 and abs(mine["gross_bps"] - theirs.gross * 1e4) < 1e-9
            assert mine["fill"] <= mine["entry_level"] and abs(mine["target"] - (mine["fill"] - rr * (mine["stop"] - mine["fill"]))) < 1e-6


def test_summary_maths_and_the_hundred_trade_floor():
    row = lambda g: FiveEmaFrozenSignal(status="closed", gross_bps=D(g), net_bps_1=D(g) - 13, net_bps_2=D(g) - 14)
    few = frozen.summarise([row("10")] * 99 + [FiveEmaFrozenSignal(status="not_triggered"), FiveEmaFrozenSignal(status="open")])
    assert few["enough"] is False and "gross" not in few and (few["closed_trades"], few["unfilled"], few["open"]) == (99, 1, 1)
    got = frozen.summarise([row("20")] * 40 + [row("-10")] * 55 + [row("500")] * 5)
    assert got["gross"] == {"bps": 27.5, "profit_factor": 6.0, "win_pct": 45.0, "without_best_5": 2.632}
    assert got["net_1bp"]["bps"] == 14.5 and got["net_1bp_without_best_10"] == round((35 * 7 + 55 * -23) / 90, 3)


def test_the_costs_are_taker_fees_both_ways_plus_the_stated_slippage():
    got = [r for r in frozen.replay(_frame(minutes=6000, seed=5, start=T0), 5, T0) if r["status"] == "closed"][0]
    fees = 0.0005 * 1.18 * (1 + got["exit_price"] / got["fill"]) * 1e4
    assert abs(got["gross_bps"] - got["net_bps_1"] - fees - 1) < 1e-9 and abs(got["net_bps_1"] - got["net_bps_2"] - 1) < 1e-9
