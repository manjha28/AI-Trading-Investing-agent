"""ML multibagger scanner. Test data: synthetic statement rows and price paths built by explicit helpers below (not market data); nothing here flows into runtime paths."""
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from app.research.multibagger_ml import dataset, features as F, scanner, validate
from app.research.multibagger_ml.config import DEFAULT, LabelConfig, MLConfig, TimingConfig
from app.research.multibagger_ml.history import History, fundamentals_frame, load_csv, price_frames
from app.research.multibagger_ml.labels import add_years, outcome


def bdays(start: date, end: date) -> list[date]:
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def path(start: date, end: date, p0: float, yearly: float, tv: float = 5e7) -> list[tuple[date, float, float]]:
    days = bdays(start, end)
    g = (1 + yearly) ** (1 / 252)
    return [(d, p0 * g ** i, tv) for i, d in enumerate(days)]


def annuals(sym: str, years: range, *, rev0: float, pat_margin: float, shares: float = 1e7, equity_mult: float = 1.0, fcf_margin: float | None = None, filed_lag: int | None = 60):
    rows, rev = [], rev0
    for y in years:
        pe = date(y, 3, 31)
        rows.append({"symbol": sym, "period_end": pe, "filed_on": None if filed_lag is None else pe + timedelta(days=filed_lag), "revenue": rev, "pat": rev * pat_margin,
                     "ebit": rev * pat_margin * 1.4, "cfo": rev * pat_margin * 1.1, "fcf": None if fcf_margin is None else rev * fcf_margin, "capex": None,
                     "total_assets": rev * 1.2, "equity": rev * 0.6 * equity_mult, "debt": rev * 0.1, "cash": rev * 0.05, "shares": shares})
        rev *= 1.1
    return rows


def synthetic_history(n: int = 120, seed: int = 7, start_year: int = 2008, end_year: int = 2024) -> History:
    """Stocks with a planted rule: each year's free-cash-flow margin sets the price drift of the NEXT twelve months (July to June), so being cheap on
    cash flow precedes big gains."""
    rng = np.random.default_rng(seed)
    fund_rows, price_rows = [], []
    for i in range(n):
        sym = f"S{i:03d}"
        rows = annuals(sym, range(start_year - 4, end_year + 1), rev0=float(rng.uniform(2e9, 2e10)), pat_margin=0.08)
        m = float(rng.uniform(-0.05, 0.25))
        for r in rows:                                    # a persistent but drifting margin
            m = 0.8 * m + 0.2 * float(rng.uniform(-0.05, 0.25))
            r["fcf"] = r["revenue"] * m
        fund_rows += rows
        fcf_by_year = {r["period_end"].year: r["fcf"] / r["revenue"] for r in rows}
        d, px = date(start_year - 2, 7, 1), float(rng.uniform(20, 200))
        for y in range(start_year - 2, end_year + 1):
            drift = -0.2 + 4.0 * max(fcf_by_year.get(y, 0.0), 0.0) + float(rng.normal(0, 0.15))
            seg = path(d, date(y + 1, 6, 30), px, drift)
            price_rows += [(sym, dd, c, tv) for dd, c, tv in seg]
            px, d = seg[-1][1], date(y + 1, 7, 1)
    return History(fundamentals_frame(fund_rows), price_frames(price_rows), {}, {}, None, "synthetic")


def test_outcome_held_acquired_failed_and_open_window():
    cfg = LabelConfig(horizon_years=3, multiple=3.0)
    px = pd.DataFrame(path(date(2010, 1, 1), date(2014, 12, 31), 10.0, 0.5), columns=["date", "close", "traded_value"]).set_index("date")
    o = outcome(px, date(2011, 7, 1), cfg, data_end=date(2014, 12, 31))
    assert o is not None and o.exit == "held" and o.multiple == pytest.approx(1.5 ** 3, rel=0.05)
    assert outcome(px, date(2013, 7, 1), cfg, data_end=date(2014, 12, 31)) is None                    # window not over: unlabelled, never guessed
    short = px[px.index <= date(2012, 6, 30)]
    failed = outcome(short, date(2011, 7, 1), cfg, data_end=date(2014, 12, 31), delisting=(date(2012, 6, 30), "failed", None))
    assert failed is not None and failed.multiple == 0.0                                               # survivorship: a failure stays in the sample as a loss
    acq = outcome(short, date(2011, 7, 1), cfg, data_end=date(2014, 12, 31), delisting=(date(2012, 6, 30), "acquired", 40.0))
    assert acq is not None and acq.exit == "acquired" and acq.multiple == pytest.approx(40.0 / float(short.loc[:date(2011, 7, 1)]["close"].iloc[-1]))
    unknown = outcome(short, date(2011, 7, 1), cfg, data_end=date(2014, 12, 31))
    assert unknown is not None and unknown.multiple == 0.0 and unknown.exit == "unknown"


def test_statements_are_used_only_once_public():
    t = TimingConfig(annual_known_lag_days=75)
    fund = fundamentals_frame(annuals("A", range(2015, 2019), rev0=1e9, pat_margin=0.1, filed_lag=None)
                              + [{**annuals("A", range(2019, 2020), rev0=5e9, pat_margin=0.1)[0], "filed_on": date(2019, 8, 20)}])
    known = F.known_annuals(fund, date(2019, 7, 1), t)
    assert known["period_end"].max() == date(2018, 3, 31)                                              # FY2019 was filed on 20 Aug 2019, after 1 July
    assert F.known_annuals(fund, date(2019, 9, 1), t)["period_end"].max() == date(2019, 3, 31)
    assert F.known_annuals(fund, date(2018, 6, 10), t)["period_end"].max() == date(2017, 3, 31)       # no filing date: known 75 days after the period end (14 Jun), not before
    assert F.known_annuals(fund, date(2018, 6, 14), t)["period_end"].max() == date(2018, 3, 31)


def test_features_do_not_change_when_the_future_changes():
    hist = synthetic_history(n=3)
    sym = hist.symbols()[0]
    fund = hist.fundamentals[hist.fundamentals["symbol"] == sym].reset_index(drop=True)
    px = hist.prices[sym]
    t0 = date(2015, 7, 1)
    a, _ = F.compute(fund, px, [], t0, DEFAULT.timing)
    px2 = px.copy()
    px2.loc[px2.index > t0, "close"] *= 10
    fund2 = fund.copy()
    fund2.loc[fund2["period_end"] > date(2015, 3, 31), "revenue"] *= 10
    b, _ = F.compute(fund2, px2, [], t0, DEFAULT.timing)
    assert a == b


def test_market_cap_restates_share_count_for_later_splits():
    last = pd.Series({"period_end": date(2015, 3, 31), "shares": 1e6})
    assert F.market_cap(100.0, last, [(date(2016, 1, 1), 5.0)]) == pytest.approx(100.0 * 5e6)        # adjusted price on today's basis x shares on today's basis
    assert F.market_cap(100.0, last, [(date(2014, 1, 1), 5.0)]) == pytest.approx(100.0 * 1e6)        # a split before the period is already in the count


def test_universe_floors():
    ok = {"price": 50.0, "mcap_cr": 500.0, "annual_rows": 4.0, "statement_age_days": 100.0, "median_traded_value_cr": 1.0}
    assert F.passes_floors(ok, DEFAULT.universe)
    for k, v in (("price", 5.0), ("mcap_cr", 50.0), ("annual_rows", 2.0), ("statement_age_days", 900.0), ("median_traded_value_cr", 0.01)):
        assert not F.passes_floors({**ok, k: v}, DEFAULT.universe), k
    assert F.passes_floors({**ok, "median_traded_value_cr": None}, DEFAULT.universe)                   # no volume in the source: floor not applicable


def test_walk_forward_trains_only_on_finished_windows(monkeypatch):
    hist = synthetic_history(n=60)
    cfg = MLConfig()
    df, _ = dataset.build(hist, cfg)
    seen: list[tuple[date, date]] = []
    real_fit = validate.fit

    def spy(train, c):
        seen.append((max(train["t0"]), None))
        return real_fit(train, c)

    monkeypatch.setattr(validate, "fit", spy)
    wf = validate.walk_forward(df, cfg)
    assert wf["cohorts"]
    for (latest_train, _), c in zip(seen, wf["cohorts"]):
        assert add_years(latest_train, cfg.label.horizon_years) <= date.fromisoformat(c["t0"])


def test_the_planted_signal_is_found_and_reported():
    hist = synthetic_history(n=150)
    doc = scanner.train(hist, MLConfig())
    s = doc["validation"]["summary"]
    assert doc["state"] in ("passed", "learning") and "model" in doc
    assert s["test_cohorts"] >= 3 and s["mean_auc"] > 0.65 and s["mean_lift"] > 1.5
    coef = dict(zip(doc["features"], doc["model"]["coef"][1:]))
    assert coef["fcf_yield"] == max(coef.values())                                                    # the planted driver carries the largest weight


def test_too_little_history_is_not_trained():
    hist = synthetic_history(n=30, start_year=2021, end_year=2024)
    doc = scanner.train(hist, MLConfig())
    assert doc["state"] == "not_trained" and "model" not in doc and "3-year outcome" in doc["reason"]
    assert scanner.summary(None)["state"] == "not_trained"


def test_scores_today_rank_within_the_scored_set():
    hist = synthetic_history(n=80)
    doc = scanner.train(hist, MLConfig())
    items = scanner.score_history(doc, hist, date(2024, 7, 1))
    assert items and items[0]["probability"] >= items[-1]["probability"]
    assert max(i["percentile"] for i in items) == 100.0
    assert all(set(i) >= {"symbol", "probability", "percentile", "drivers", "missing_share"} for i in items)


def test_csv_loader_reads_every_file(tmp_path):
    (tmp_path / "fundamentals.csv").write_text("symbol,period_end,filed_on,revenue,pat,ebit,cfo,fcf,capex,total_assets,equity,debt,cash,shares\n"
                                              "abc,2015-03-31,2015-05-20,100,10,14,11,,3,120,60,10,5,1000\nABC,2016-03-31,,110,,15,12,,,130,65,10,5,1000\n")
    (tmp_path / "prices.csv").write_text("symbol,date,close,traded_value\nABC,2015-07-01,10,1000000\nABC,2015-07-02,10.5,\nXYZ,2015-07-01,0,5\n")
    (tmp_path / "splits.csv").write_text("symbol,ex_date,ratio\nABC,2017-01-05,2\n")
    (tmp_path / "delistings.csv").write_text("symbol,date,outcome,exit_price\nABC,2018-01-01,Acquired,25\n")
    (tmp_path / "benchmark.csv").write_text("date,close\n2015-07-01,7000\n")
    h = load_csv(tmp_path)
    assert list(h.fundamentals["symbol"]) == ["ABC", "ABC"] and pd.isna(h.fundamentals["pat"].iloc[1]) and h.fundamentals["filed_on"].iloc[1] is None
    assert list(h.prices) == ["ABC"] and np.isnan(h.prices["ABC"]["traded_value"].iloc[1])           # a zero price is dropped; unknown volume stays unknown
    assert h.splits["ABC"] == [(date(2017, 1, 5), 2.0)] and h.delistings["ABC"] == (date(2018, 1, 1), "acquired", 25.0)
    assert h.benchmark is not None and h.data_end == date(2015, 7, 2)


def test_a_delisted_failure_stays_in_the_panel_as_a_loss():
    hist = synthetic_history(n=40)
    sym = hist.symbols()[0]
    hist.prices[sym] = hist.prices[sym][hist.prices[sym].index <= date(2016, 12, 31)]
    hist.delistings[sym] = (date(2016, 12, 31), "failed", None)
    df, rep = dataset.build(hist, MLConfig(), [date(2015, 7, 1)])
    row = df[df["symbol"] == sym]
    assert rep["has_delisting_records"]
    if len(row):                                                                                       # in the universe that day (floors passed): labelled as a total loss
        assert row["multiple"].iloc[0] == 0.0 and row["wipeout"].iloc[0] == 1 and row["exit"].iloc[0] == "failed"
