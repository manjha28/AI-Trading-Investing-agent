"""Failed-breakout paper test. SYNTHETIC TEST DATA only, on a mocked transport."""
import ast
import inspect
from datetime import timedelta

import httpx
import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crypto_delta import failed_breakout_paper as paper
from app.delta_execution import client as order_client
from app.delta_lab import failed_breakout as study
from app.models.crypto_paper import CryptoPaperSignal
from tests.test_crypto_delta import _live_fixture, client, engine, login  # noqa: F401

T0 = int(paper.START.timestamp())


def _frames(bars=900, seed=4, start=T0 - 3 * 86400):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, bars)))
    open_ = np.r_[close[0], close[:-1]]
    m = pd.DataFrame({"o": open_, "h": np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.002, bars))), "l": np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.002, bars))),
                      "c": close, "v": np.full(bars, 100000.0)}, index=pd.to_datetime(start + 900 * np.arange(bars), unit="s", utc=True))
    hours = pd.to_datetime(np.arange((start - 40 * 86400) // 3600 * 3600, start + 900 * bars + 3600, 3600), unit="s", utc=True)      # on the hour, as Delta stamps them
    return m, pd.DataFrame({"c": 1000.0}, index=hours), pd.DataFrame({"c": 0.01}, index=hours)


def test_processing_candle_by_candle_gives_the_study_trades():
    m, oi, fund = _frames()
    product = {"cv": 1.0, "interval_h": 8}
    full = study.prepare(m, oi, fund, product)
    idx = study.signals(full, -1)["P"]
    idx = idx[full["t"][idx] >= T0]
    want = study.trades_for(full, idx, -1, 3, np.random.default_rng(1))
    open_trade, last_exit, mark, done = None, 0, 0, {}
    for end in range(300, len(m) + 1, 7):                               # arriving seven candles at a time, then the rest
        x = study.prepare(m.iloc[:end], oi, fund, product)
        update, rows = paper.advance(x, open_trade, last_exit, mark, T0)
        if open_trade and update and update["status"] == "closed":
            done[open_trade["signal_time"]] = open_trade | update
            open_trade, last_exit = None, update["exit_time"]
        for row in rows:
            mark = max(mark, row["signal_time"])
            if row["status"] == "closed":
                done[row["signal_time"]] = row
                last_exit = row["exit_time"]
            elif row["status"] == "open":
                open_trade = row
    got = [done[k] for k in sorted(done)]
    assert len(got) >= 5 and len(want) - len(got) in (0, 1, 2)           # the study force-closes what is still open at the end
    for mine, theirs in zip(got, want):
        assert mine["entry_time"] == theirs[0] and abs(mine["gross_bps"] - theirs[1] * 1e4) < 1e-6


def test_it_records_signals_and_never_builds_the_order_client(client, engine, monkeypatch):
    names = {n.module for n in ast.walk(ast.parse(inspect.getsource(paper))) if isinstance(n, ast.ImportFrom)}
    assert not any("execution" in (n or "") for n in names)
    monkeypatch.setattr(order_client.DeltaOrderClient, "__init__", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no order client")))
    monkeypatch.setattr(paper, "_products", None)
    login(client, engine, "fb@example.com")
    _live_fixture(engine, monkeypatch, armed=True)
    m, oi, fund = _frames()

    def handler(request):
        if request.url.path == "/v2/products":
            return httpx.Response(200, json={"success": True, "result": [{"symbol": "TESTUSD", "contract_value": "1", "quoting_asset": {"symbol": "USD"}, "product_specs": {}}]})
        symbol, start, end = request.url.params["symbol"], int(request.url.params["start"]), int(request.url.params["end"])
        table = oi if symbol.startswith("OI:") else fund if symbol.startswith("FUNDING:") else m
        t = table.index.as_unit("s").asi8
        part = table[(t >= start) & (t < end)]
        return httpx.Response(200, json={"success": True, "result": [{"time": int(i.timestamp()), "open": r.get("o", r["c"]), "high": r.get("h", r["c"]), "low": r.get("l", r["c"]),
                                                                      "close": r["c"], "volume": r.get("v", 0)} for i, r in part.iterrows()]})

    now = paper.START + timedelta(days=3)
    with Session(engine) as db:
        added = paper.run_pass(db, now, transport=httpx.MockTransport(handler), force=True)
        rows = list(db.scalars(select(CryptoPaperSignal)))
        assert added == len(rows) > 0 and all(r.symbol == "TESTUSD" for r in rows)
        assert paper.run_pass(db, now, transport=httpx.MockTransport(handler), force=True) == 0
    got = client.get("/api/v1/crypto-delta/failed-breakout-paper")
    assert got.status_code == 200 and got.json()["paper_only"] is True and got.json()["summary"]["enough"] is False
