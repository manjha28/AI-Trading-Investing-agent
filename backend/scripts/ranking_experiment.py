"""Ranking experiment on the server's own stored data: does a tree model that ranks stocks against each other beat a straight-line baseline, and do quarterly
results and NSE announcements add to it? Prints a scorecard per horizon and per test year. Read-only: it reads market_bars, instrument_fundamentals and
news_items and writes nothing, trains nothing that the app uses, restarts nothing, places no orders and calls no broker.
Run on the server (deploy/vm/ranking-experiment.sh), from backend/:  python scripts/ranking_experiment.py [--horizons swing,positional]
Needs scikit-learn, installed only inside the throwaway container that runs it. Decision support, not investment advice."""
import argparse
import sys
import time

sys.path.insert(0, ".")
import pandas as pd  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.models import InstrumentFundamental, NewsItem  # noqa: E402
from app.services import engine_v4_wide as w  # noqa: E402
from app.services import ranking_experiment as rx  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--horizons", default=",".join(rx.HORIZONS))
a = ap.parse_args()
t0 = time.time()


def say(msg: str) -> None:
    print(f"[{time.time() - t0:5.0f}s] {msg}", flush=True)


with Session(engine) as db:
    bars = w.load_bars(db)
    ids = list(bars["instrument_id"].unique())
    fund = pd.DataFrame(db.execute(select(InstrumentFundamental.instrument_id, InstrumentFundamental.period_end, InstrumentFundamental.filed_on,
                                          InstrumentFundamental.statement_basis, InstrumentFundamental.revenue, InstrumentFundamental.net_income,
                                          InstrumentFundamental.eps).where(InstrumentFundamental.period_type == "quarterly",
                                                                            InstrumentFundamental.filed_on.is_not(None))).all(),
                        columns=["instrument_id", "period_end", "filed_on", "basis", "revenue", "net_income", "eps"])
    ev = pd.DataFrame(db.execute(select(NewsItem.instrument_id, NewsItem.published_at, NewsItem.category).where(
        NewsItem.source == "nse", NewsItem.instrument_id.is_not(None))).all(), columns=["instrument_id", "published", "category"])
say(f"{len(bars):,} daily bars, {bars['symbol'].nunique()} stocks, {bars['d'].min().date()} .. {bars['d'].max().date()}")
sv = rx.survivorship(bars)
say(f"stocks whose bars stop more than 30 days before the latest day (delisted or dropped): {sv['stopped_early']} of {sv['stocks']}; stocks that left "
    "before the bars were stored are missing, so results lean optimistic")
say(f"{len(fund):,} filed quarterly results for {fund['instrument_id'].nunique()} stocks; {len(ev):,} NSE announcements for {ev['instrument_id'].nunique()} stocks")
if len(ev):
    ev["published"] = pd.to_datetime(ev["published"], utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None).dt.normalize()
    ev["category"] = ev["category"].fillna("other").str.strip().str.lower()
    say(f"announcements from {ev['published'].min().date()} .. {ev['published'].max().date()}")

feat = w.ranked_features(bars)
results = rx.result_rows(fund)
reactions = rx.event_reactions(ev, bars[["instrument_id", "d", "close"]]) if len(ev) else rx.event_reactions(ev, bars)
scored = rx.category_scores(reactions)
say(f"features ready; {len(results):,} results with a known date, {len(reactions):,} announcements with a measured move")

for h in [x.strip() for x in a.horizons.split(",") if x.strip()]:
    rows = rx.labelled_next(feat, h)
    rows = rx.attach_results(rows, results)
    rows = rx.attach_events(rows, scored, bars[["instrument_id", "d", "close"]], rx.EVENT_LOOKBACK[h])
    rows = rx.cross_rank(rows, ["sue", "rev_yoy", "ep", "event_score"])
    cover = {c: round(float(rows[c].notna().mean()) * 100, 1) for c in ("sue", "rev_yoy", "ep", "event_score")}
    say(f"\n{h}: {len(rows):,} rows with a known outcome, {rows['d'].min().date()} .. {rows['d'].max().date()}; share of rows with each input (%): {cover}")
    base = None
    for name, cols, kind, seeds, neutral in rx.steps(rows):
        s = rx.walk_forward(rows, h, cols, kind, seeds, neutral)
        if base is None:
            base = s
            verdict = "baseline"
        else:
            verdict = "PASSES" if rx.passes(s, base) else "below the bar"
        pct = lambda v: None if v is None else round(v * 100, 2)  # noqa: E731
        years = "  ".join(f"{y}: IC {v['ic']:+.3f} top vs median {v['top_excess'] * 100:+.2f}%/trade, top fifth {pct(v['top_return'])}% in the year, "
                          f"vs median {pct(v['excess_total'])}%" for y, v in s["years"].items())
        say(f"  {name:40s} IC {s['ic']}  t {s['t']}  top fifth vs median after costs {pct(s['top_excess'])}%/trade  "
            f"top minus bottom {pct(s['spread'])}%  turnover {None if s['turnover'] is None else round(s['turnover'] * 100)}%  "
            f"worst fall {pct(s['drawdown'])}% (vs median {pct(s['excess_drawdown'])}%)  [{verdict}]")
        say(f"      {years}")
say(f"\ndone. Trades enter at the next session's close; costs {rx.COST * 100:.2f}% round trip incl. slippage. The bar: rank correlation >= "
    f"{rx.PASS['min_ic']}, t >= {rx.PASS['min_t']}, positive and top fifth ahead of the median after costs in every test year, and better than the "
    "straight-line baseline on rank correlation, top-fifth excess and top-minus-bottom spread. Nothing in the app changes either way.")
