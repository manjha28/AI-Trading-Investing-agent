"""The engine replay (0.3 wider model): NSE file parsing, split adjustment of the OHLCV panel, the replay's outcomes (no look-ahead), and the trainer and scorer."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from app.research.engine_replay import model as M
from app.research.engine_replay import ohlcv as O
from app.research.engine_replay import replay as R

LEGACY = """SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN
ABC,EQ,100,110,95,105,105,99,1000,105000,03-JAN-2012,10,INE000A01011
ABC,N1,100,110,95,105,105,99,1000,105000,03-JAN-2012,10,INE000A01011
FUND,EQ,10,11,9,10,10,10,5,50,03-JAN-2012,1,INF000A01011
"""
UDIFF = """TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4
2024-07-08,2024-07-08,CM,NSE,STK,1,INE000A01011,ABC,EQ,,,,,ABC LTD,200,210,190,205,205,199,,205,,,2000,410000,5,F1,1,,,,,
"""
DELIV = """SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER
ABC, EQ, 03-Jan-2012, 99, 100, 110, 95, 105, 105, 102, 1000, 1.05, 10, 400, 40.00
XYZ, EQ, 03-Jan-2012, 99, 100, 110, 95, 105, 105, 102, 1000, 1.05, 10, -, -
"""


def test_parses_both_bhavcopy_formats_and_the_delivery_file():
    old = O.parse_bhav_ohlcv(LEGACY)
    assert [(r[0], r[1]) for r in old] == [("ABC", "EQ")]                        # other series and funds are left out
    new = dict(zip(O.COLUMNS, O.parse_bhav_ohlcv(UDIFF)[0]))
    assert (new["open"], new["high"], new["low"], new["close"], new["volume"]) == (200, 210, 190, 205, 2000)
    dv = {r[0]: r for r in O.parse_delivery(DELIV)}
    assert dv["ABC"][3] == 40.0 and dv["XYZ"][3] is None                         # a missing delivery share stays unknown
    day = O.day_frame(date(2012, 1, 3), old, list(dv.values()))
    assert float(day.loc[0, "deliv_per"]) == 40.0


def _day(d, close, prev, vol=1000.0):
    return pd.DataFrame([{"date": d, "symbol": "ABC", "series": "EQ", "isin": "INE000A01011", "open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                          "prevclose": prev, "volume": vol, "traded_value": close * vol, "deliv_per": 50.0}])


def test_panel_adjusts_prices_and_volume_for_a_split():
    days = [_day(date(2012, 1, 2), 100, 100), _day(date(2012, 1, 3), 102, 100), _day(date(2012, 1, 4), 51.5, 51.0, vol=2000)]   # 1:2 split on the 4th
    px = O.build_panel(days)["prices"].set_index("date")
    assert px.loc[date(2012, 1, 3), "close"] == pytest.approx(51.0)
    assert px.loc[date(2012, 1, 3), "high"] == pytest.approx(51.0 * 1.01)
    assert px.loc[date(2012, 1, 3), "volume"] == pytest.approx(2000.0)
    assert px.loc[date(2012, 1, 4), "close"] == pytest.approx(51.5)


def _frame(closes):
    idx = pd.bdate_range("2015-01-01", periods=len(closes))
    c = np.asarray(closes, float)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1e5, "traded_value": c * 1e5, "deliv_per": 50.0}, index=idx)


def test_outcomes_follow_the_card_plan_and_leave_unknown_what_has_not_happened():
    closes = [100.0] * 300 + [101, 103, 106, 110, 112] + [112] * 70
    df = _frame(closes)
    plans = {"swing": {"status": "ENTER_NOW", "planned": 100.0, "stop": 95.0, "t1": 108.0}}
    out = R.outcomes(df, 299, plans)
    assert out["card_win_s"] == 1.0 and out["card_r_s"] > 1.0                     # T1 hit before the stop
    assert out["fwd_ret_s"] == pytest.approx(112 / 100 - 1)
    assert np.isnan(out["fwd_ret_l"])                                            # 250 sessions have not passed
    assert np.isnan(out["card_win_p"])                                           # no plan, no trade


def test_replay_features_use_no_bar_after_the_date():
    rng = np.random.default_rng(4)
    fr = {f"S{i}": _frame(100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, 700)))) for i in range(45)}
    for f in fr.values():
        f["volume"] = rng.integers(1e5, 1e6, len(f)).astype(float)
        f["traded_value"] = f["close"] * f["volume"]
    day = list(fr.values())[0].index[400]
    cfg = R.ReplayConfig(universe=45, first=date(2015, 1, 1))
    a = pd.DataFrame(R.replay_day(day, fr, None, None, None, cfg, with_outcomes=False)).set_index("symbol")
    cut = {s: f.loc[:day] for s, f in fr.items()}
    b = pd.DataFrame(R.replay_day(day, cut, None, None, None, cfg, with_outcomes=False)).set_index("symbol")
    assert len(a) == 45
    pd.testing.assert_frame_equal(a.sort_index(), b.sort_index())
    assert any(c.startswith("s_det_") for c in a.columns) and "f_rank_s" in a.columns and "s_stop_pct" in a.columns


def _planted(seed=0, years=7, n=120):
    rng = np.random.default_rng(seed)
    cols = ["s_tech_score", "s_t1_rr", "p_tech_score", "l_tech_score", "f_mom_12_1", "f_rank_s", "d_deliv_20", "q_roce", "m_regime", "m_breadth_50", "m_nifty_ret_63d"]
    recs = []
    for d in pd.bdate_range("2012-01-02", f"{2011 + years}-12-31")[::10]:
        df = pd.DataFrame(rng.normal(size=(n, len(cols))), columns=cols)
        df[["m_regime", "m_breadth_50", "m_nifty_ret_63d"]] = rng.normal()
        df.loc[rng.random(n) < 0.3, "q_roce"] = np.nan
        df["symbol"], df["d"] = [f"S{i}" for i in range(n)], d
        sig = df["s_tech_score"] + 0.6 * df["s_t1_rr"]
        for p in ("s", "p", "l"):
            df[f"fwd_ret_{p}"] = 0.02 * sig + rng.normal(0, 0.05, n)
            has = rng.random(n) < 0.5
            df[f"card_win_{p}"] = np.where(has, (sig + rng.normal(0, 1.5, n) > 0).astype(float), np.nan)
            df[f"card_r_{p}"] = np.where(df[f"card_win_{p}"] == 1, 1.5, np.where(has, -1.0, np.nan))
        recs.append(df)
    return R.label(pd.concat(recs, ignore_index=True))


def test_trainer_finds_a_planted_signal_and_the_plan_adds_to_the_chart_read():
    df = _planted()
    res = M.experiments(df)["swing/beat"]
    auc = {r["step"]: r["auc"] for r in res}
    assert auc["+ the engine's chart read"] > auc["price basics and factor rank"] + 0.05
    assert auc["+ its trade plan (entry, stop, targets, grade)"] > auc["+ the engine's chart read"] + 0.01
    model = M.train(df, "2026-12-13T00:00:00+00:00")
    hz = model["horizons"]["swing"]
    assert model["kind"] == "engine-replay" and hz["validation"]["auc"] > 0.6 and hz["card"]["validation"]["auc"] > 0.6
    first_test = hz["validation"]["per_period"][0]["from"]
    assert first_test >= "2015-01-01"                                            # tested only on years after the training years


def test_scorer_ranks_one_day_and_reads_unknown_as_the_middle():
    df = _planted(years=5)
    model = M.train(df, "now")
    today = df[df["d"] == df["d"].max()].drop(columns=[c for c in df.columns if c.startswith(("fwd_", "beat_", "card_"))]).copy()
    today["q_roce"] = np.nan
    sc = M.score_rows(today, model)
    assert len(sc) == len(today)
    one = next(iter(sc.values()))["swing"]
    assert 0 < one["p"] < 1 and 0 < one["p_card"] < 1 and one["source"] == M.VERSION
    top = max(sc, key=lambda s: sc[s]["swing"]["p"])
    assert today.set_index("symbol").loc[top, "s_tech_score"] > today["s_tech_score"].median()


def test_wide_model_runtime_routes_a_replay_model_to_the_replay_scorer(monkeypatch):
    from app.research.engine_replay import runtime
    from app.services import engine_v4_wide as w
    monkeypatch.setattr(w, "load_model", lambda path=None: {"kind": "engine-replay", "horizons": {"swing": {"coef": [0.1]}}})
    monkeypatch.setattr(runtime, "score_universe", lambda db, ids, model: {"x": {"swing": {"p": 0.6}}})
    assert w.score_universe(None, ["x"]) == {"x": {"swing": {"p": 0.6}}}


def test_runtime_reads_todays_stocks_from_stored_bars_with_the_replay_feature_code():
    """Hand-made bars in an in-memory database: today's rows carry the replay's columns, and the scorer returns a reading per stock."""
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal
    from uuid import uuid4

    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from app.db import Base
    from app.models import Instrument, MarketBar
    from app.research.engine_replay import runtime

    e = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(e)
    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    rng = np.random.default_rng(7)
    days = [d for d in pd.bdate_range(end="2026-11-20", periods=320)]
    with Session(e) as db:
        ids = []
        for k in range(35):
            inst = Instrument(id=uuid4(), symbol=f"S{k}", display_name=f"S{k}", asset_class="equity", venue="NSE", currency="INR", country="IN", timezone="Asia/Kolkata",
                              is_synthetic=False, relink_required=False, created_at=now)
            db.add(inst)
            ids.append(inst.id)
            c = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, len(days))))
            for d, ci in zip(days, c):
                p = Decimal(str(round(float(ci), 2)))
                db.add(MarketBar(id=uuid4(), instrument_id=inst.id, interval="1d", timestamp=datetime(d.year, d.month, d.day, 12, tzinfo=timezone.utc), open=p,
                                 high=p * Decimal("1.01"), low=p * Decimal("0.99"), close=p, volume=Decimal(str(int(rng.integers(1e5, 1e6)))), source="dhan",
                                 retrieved_at=now, is_synthetic=False))
        db.commit()
        rows, by_sym = runtime.rows_for(db, ids)
        assert len(rows) == 35 and set(by_sym) == {f"S{k}" for k in range(35)}
        assert {"s_tech_score", "s_stop_pct", "p_det_breakout", "x_log_traded_value", "d_deliv_20", "m_breadth_50"} <= set(rows.columns)
        cols = R.feature_columns(rows)
        train = pd.concat([rows.assign(d=pd.Timestamp("2014-01-01") + pd.Timedelta(days=7 * i)) for i in range(300)], ignore_index=True)
        train[cols] = train[cols].astype(float) + rng.normal(0, 1, (len(train), len(cols)))
        train = train.copy()
        for p in ("s", "p", "l"):
            train[f"fwd_ret_{p}"] = rng.normal(size=len(train)) + 0.01 * train["s_tech_score"].fillna(0)
            train[f"card_win_{p}"] = (rng.random(len(train)) < 0.4).astype(float)
            train[f"card_r_{p}"] = np.where(train[f"card_win_{p}"] == 1, 1.5, -1.0)
        model = M.train(R.label(train.copy()), "now")
        runtime._CACHE.clear()
        out = runtime.score_universe(db, ids, model)
    assert set(out) == set(ids)
    assert {"swing", "positional", "long_term"} <= set(next(iter(out.values())))
