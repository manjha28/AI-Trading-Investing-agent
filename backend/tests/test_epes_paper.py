"""EPES version A paper test. SYNTHETIC TEST DATA only."""
import ast
import inspect

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crypto_delta import epes_paper as paper
from app.delta_lab import epes
from app.models import User
from app.models.crypto_paper import CryptoPaperSignal
from tests.test_crypto_delta import client, engine, login  # noqa: F401

T0 = pd.Timestamp("2026-06-01", tz="UTC")
PRODUCT = {"cv": 1.0, "interval_h": 8, "expired": False, "settlement": None}


def _frames(days=45, seed=2):
    rng = np.random.default_rng(seed)
    n = days * 96
    drift = np.zeros(n)
    drift[-600:-560] = 0.015                                             # a test pump near the end
    drift[-560:-300] = -0.0015
    close = 10 * np.exp(np.cumsum(rng.normal(0, 0.004, n) + drift))
    open_ = np.r_[close[0], close[:-1]]
    volume = np.full(n, 600_000.0) * np.where(drift > 0, 20, 1)
    m = pd.DataFrame({"o": open_, "h": np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.002, n))), "l": np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.002, n))),
                      "c": close, "v": volume}, index=pd.date_range(T0, periods=n, freq="15min").as_unit("us"))
    hours = pd.date_range(T0, periods=days * 24, freq="1h").as_unit("us")
    return m, pd.DataFrame({"c": 0.08}, index=hours), pd.DataFrame({"c": 1000.0 + np.arange(len(hours))}, index=hours)


def test_assembled_data_equals_what_the_research_loader_builds(tmp_path, monkeypatch):
    m, fund, oi = _frames()
    folder = tmp_path / "TESTUSD"
    folder.mkdir()
    for name, d in (("15m", m), ("funding_1h", fund), ("oi_1h", oi)):
        d.rename_axis("t").reset_index().assign(t=lambda x: x.t.dt.strftime("%Y-%m-%dT%H:%M:%SZ")).to_csv(folder / f"{name}.csv.gz", index=False)
    monkeypatch.setattr(epes, "STORE", tmp_path)
    research = epes.load("TESTUSD", PRODUCT)
    mine = paper.assemble("TESTUSD", PRODUCT, epes.read("TESTUSD", "15m"), epes.read("TESTUSD", "funding_1h"), epes.read("TESTUSD", "oi_1h"))
    assert set(mine) == set(research)
    for key in ("m15", "h1"):
        pd.testing.assert_frame_equal(mine[key], research[key])
    for key in ("f8", "f90", "q", "usd1h", "usd15"):
        pd.testing.assert_series_equal(mine[key], research[key])
    for tf, values in research["tf"].items():
        for name, array in values.items():
            assert np.array_equal(np.asarray(mine["tf"][tf][name]), np.asarray(array), equal_nan=name != "t"), (tf, name)
    assert epes.detect(mine) == epes.detect(research)


def test_events_and_trades_are_stored_once_and_nothing_can_send(client, engine, monkeypatch):
    names = {n.module for n in ast.walk(ast.parse(inspect.getsource(paper))) if isinstance(n, ast.ImportFrom)}
    assert not any("execution" in (n or "") for n in names)
    monkeypatch.setattr(paper, "START", T0.to_pydatetime())
    m, fund, oi = _frames()
    x = paper.assemble("TESTUSD", PRODUCT, m, fund, oi)
    btc = pd.Series(-0.01, index=x["h1"].index + epes.H)
    rows = paper.rows_for(x, btc, m.index[-1] + pd.Timedelta("1h"))
    assert any(r["strategy"].endswith(":event") for r in rows), "the test pump must be detected"
    login(client, engine, "epes@example.com")
    with Session(engine) as db:
        owner = db.scalar(select(User.id))
        first = paper.store(db, owner, "TESTUSD", rows)
        assert first == len({(r["strategy"], r["signal_time"]) for r in rows}) and paper.store(db, owner, "TESTUSD", rows) == 0
        got = paper.summarise(list(db.scalars(select(CryptoPaperSignal))))
        assert got["events"] >= 1 and [e["exit"] for e in got["by_exit"]] == list(epes.EXITS) and all("net_bps" not in e for e in got["by_exit"] if e["closed"] < 30)
    view = client.get("/api/v1/crypto-delta/epes-paper")
    assert view.status_code == 200 and view.json()["paper_only"] is True and "no verdict" in view.json()["label"]
