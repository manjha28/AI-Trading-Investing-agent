"""Recent listings from NSE's past-issues list, our verdict record (kept before listing, scored after), the gain to the last close, and the verdict's points as a
model input. TEST FIXTURES only: made-up companies, bids and prices."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from app.models.ipo import IpoIssue, IpoOutcome, IpoSubscriptionSnapshot, IpoVerdictRecord
from app.research.ipo import history, listing_prices as LP, model as M, service as SV, sources as S, store, track as TRK, verdict as V
from test_research_pipeline import test_engine  # noqa: F401

STRONG = {"qib": {"times": 120.0}, "nii": {"times": 60.0}, "retail": {"times": 15.0}, "total": {"times": 70.0}}
WEAK = {"qib": {"times": 0.6}, "nii": {"times": 0.4}, "retail": {"times": 0.9}, "total": {"times": 0.7}}


def _issue(db: Session, symbol: str, *, status: str, close: date, listing: date | None, cats: dict, now: datetime) -> IpoIssue:
    i = store.upsert_issue(db, {"symbol": symbol, "company_name": f"{symbol.title()} Fixture Ltd", "status": status, "open_date": date(close.year, close.month, close.day - 2),
                                "close_date": close, "price_high": Decimal("100"), "issue_price": Decimal("100"), "listing_date": listing}, source="t", now=now)
    db.add(IpoSubscriptionSnapshot(issue_id=i.id, taken_at=now, fetched_at=now, is_final=True, source="t", categories=cats))
    db.commit()
    return i


def test_an_issue_that_listed_after_the_history_build_is_picked_up_from_nse_past_list(test_engine, monkeypatch):  # noqa: F811
    now = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        i = store.upsert_issue(db, {"symbol": "LATECO", "company_name": "Lateco Fixture Limited", "status": "closed", "open_date": date(2026, 12, 3),
                                    "close_date": date(2026, 12, 5), "price_high": Decimal("210")}, source="nse_current", now=now)
        db.add(IpoSubscriptionSnapshot(issue_id=i.id, taken_at=now, fetched_at=now, is_final=True, source="t", categories=STRONG))
        db.commit()
        rows = [{"symbol": "LATECO", "companyName": "Lateco Fixture Limited", "ipoStartDate": "03-DEC-2026", "ipoEndDate": "05-DEC-2026",
                 "priceRange": "Rs.200 to Rs.210", "issuePrice": "Rs.210", "listingDate": "10-DEC-2026", "securityType": "Equity"},
                {"symbol": "NCDCO", "companyName": "Ncd Fixture Ltd", "securityType": "Debt", "listingDate": "10-DEC-2026"}]
        monkeypatch.setattr(S, "past", lambda c, a, b: rows)
        out = history.refresh_recent_listings(db, object(), now=now)  # type: ignore[arg-type]
        assert out == {"rows": 1, "listed": 1, "bids_added": 0}
        db.refresh(i)
        assert i.status == "listed" and i.listing_date == date(2026, 12, 10) and i.issue_price == Decimal("210")


def test_verdict_is_kept_before_listing_once_and_scored_after(test_engine):  # noqa: F811
    now = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        good = _issue(db, "KEEPGOOD", status="closed", close=date(2026, 12, 11), listing=date(2026, 12, 16), cats=STRONG, now=now)
        bad = _issue(db, "KEEPBAD", status="closed", close=date(2026, 12, 11), listing=None, cats=WEAK, now=now)
        assert TRK.record(db, now=now, doc=None) == 2
        assert TRK.record(db, now=now, doc=None) == 0                   # kept once
        g, b = db.get(IpoVerdictRecord, good.id), db.get(IpoVerdictRecord, bad.id)
        assert g.source == "live" and g.verdict in TRK.SAYS_APPLY and g.layer_points is not None and g.layer_points > 0
        assert b.verdict == "skip"
        assert TRK.score(db, now=now) == 0                             # not listed yet
        for issue, gain in ((good, -4.0), (bad, -10.0)):
            issue.status = "listed"
            db.add(IpoOutcome(issue_id=issue.id, listing_date=date(2026, 12, 16), gain_open_pct=gain, gain_close_pct=gain, withdrawn=False,
                              source="dhan_nse", recorded_at=now))
        db.commit()
        assert TRK.score(db, now=now) == 2
        assert db.get(IpoVerdictRecord, good.id).right is False        # said apply, closed below the issue price
        assert db.get(IpoVerdictRecord, bad.id).right is True          # said skip, closed below
        s = TRK.summary(db)
        assert s["live"]["scored"] == 2 and s["live"]["right_pct"] == 50.0 and s["live"]["by_verdict"]["skip"] == {"n": 1, "right": 1, "avg_gain_pct": -10.0}


def test_past_listings_get_a_rebuilt_record_without_the_model_and_feed_the_training_rows(test_engine):  # noqa: F811
    now = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        old = _issue(db, "OLDLIST", status="listed", close=date(2025, 6, 10), listing=date(2025, 6, 13), cats=STRONG, now=now)
        db.add(IpoOutcome(issue_id=old.id, listing_date=date(2025, 6, 13), issue_price=Decimal("100"), gain_open_pct=30.0, gain_close_pct=35.0,
                          withdrawn=False, source="dhan_nse", recorded_at=now))
        db.commit()
        assert TRK.rebuild(db, now=now) == 1
        r = db.get(IpoVerdictRecord, old.id)
        assert r.source == "rebuilt" and r.p_higher is None and all(x["key"] != "model" or not x["counted"] for x in r.layers)
        assert TRK.score(db, now=now) == 1 and db.get(IpoVerdictRecord, old.id).right is (r.verdict in TRK.SAYS_APPLY)
        df = SV.dataset(db)
        row = df[df["symbol"] == "OLDLIST"].iloc[0]
        assert row["layer_points"] == r.layer_points


def test_gain_to_the_last_close_comes_from_the_newest_trading_day_file(test_engine, monkeypatch):  # noqa: F811
    now = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)                 # a Monday evening in India
    with Session(test_engine) as db:
        i = _issue(db, "LASTCO", status="listed", close=date(2026, 12, 3), listing=date(2026, 12, 8), cats=STRONG, now=now)
        db.add(IpoOutcome(issue_id=i.id, listing_date=date(2026, 12, 8), issue_price=Decimal("100"), gain_open_pct=10.0, gain_close_pct=12.0,
                          withdrawn=False, source="dhan_nse", recorded_at=now))
        db.commit()
        asked = []

        def prices(c, day):
            asked.append(day)
            return {"LASTCO": (Decimal("120"), Decimal("131.50"))} if day == date(2026, 12, 11) else None
        monkeypatch.setattr(LP, "day_prices", prices)
        monkeypatch.setattr(TRK, "_forget_missing", lambda c, d: None)
        assert TRK.refresh_last_close(db, object(), now=now) == 1  # type: ignore[arg-type]
        assert asked == [date(2026, 12, 14), date(2026, 12, 11)]                 # Monday's file missing, weekend skipped, Friday's used
        o = db.get(IpoOutcome, i.id)
        assert o.last_close == Decimal("131.50") and o.last_close_date == date(2026, 12, 11) and o.gain_last_pct == 31.5
        view = SV._outcome_view(o, i)
        assert view["gain_last_pct"] == 31.5 and view["last_close_date"] == "2026-12-11"


def test_other_points_leave_out_the_model_and_wait_for_demand():
    dem = V._layer("demand", 2, "x")
    doc = V._layer("document", -1, "x")
    mod = V._layer("model", 1, "x")
    assert V.other_points([dem, doc, mod]) == 1.0
    assert V.other_points([V._layer("demand", None, "x"), doc]) is None


def test_the_verdict_points_input_is_learned_only_once_known_for_enough_issues_and_old_model_files_still_read():
    rng = np.random.default_rng(3)
    n = 120
    df = pd.DataFrame({c: rng.normal(size=n) for c in ("log_qib", "log_nii", "log_retail", "log_total", "log_size_cr", "nifty_30d_pct")})
    for c in ("nii_split", "t3_listing", "anchor_40", "doc_red", "doc_amber", "doc_good", "rev_cagr_pct", "loss_latest", "issue_pe"):
        df[c] = float("nan")
    df["layer_points"] = float("nan")
    df.loc[:9, "layer_points"] = 2.0                                       # known for only 10 issues
    assert "layer_points" not in M.active_features(df)
    df["layer_points"] = rng.integers(-3, 5, size=n).astype(float)
    assert "layer_points" in M.active_features(df) and "verdict_missing" in M.active_features(df)
    df["y"] = (df["log_total"] > 0).astype(int)
    df["gain_pct"] = df["log_total"] * 10
    params = M.fit(df)
    row = {c: 0.0 for c in M.BASE_FEATURES}
    p, _ = M.predict(params, pd.DataFrame([row]))
    assert 0.0 < float(p[0]) < 1.0
    assert len(M.LEGACY_FEATURES) == 19 and "layer_points" not in M.LEGACY_FEATURES


def test_a_listing_without_dhan_candles_gets_its_listing_day_from_nse_file(test_engine, monkeypatch):  # noqa: F811
    from app.research.ipo import outcomes as O
    now = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)                 # the evening of the listing day: Dhan has no daily candle for it yet
    with Session(test_engine) as db:
        i = _issue(db, "TODAYCO", status="listed", close=date(2026, 12, 10), listing=date(2026, 12, 15), cats=STRONG, now=now)
        monkeypatch.setattr(O, "instrument_for", lambda *a, **k: None)
        monkeypatch.setattr(LP, "day_prices", lambda c, day: {"TODAYCO": (Decimal("112"), Decimal("118.50"))} if day == date(2026, 12, 15) else None)
        assert SV.record_outcomes(db, i.id, now=now, nse=object()) == 1  # type: ignore[arg-type]
        o = db.get(IpoOutcome, i.id)
        assert o.source == "nse" and o.listing_open == Decimal("112") and o.listing_close == Decimal("118.50")
        assert o.gain_open_pct == 12.0 and o.gain_close_pct == 18.5 and o.day30_close is None
        assert SV.outcome_ok(o, i) and SV._outcome_view(o, i)["gain_close_pct"] == 18.5


def test_no_nse_price_yet_leaves_the_listing_unrecorded(test_engine, monkeypatch):  # noqa: F811
    from app.research.ipo import outcomes as O
    now = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
    with Session(test_engine) as db:
        i = _issue(db, "LATERCO", status="listed", close=date(2026, 12, 10), listing=date(2026, 12, 15), cats=STRONG, now=now)
        monkeypatch.setattr(O, "instrument_for", lambda *a, **k: None)
        monkeypatch.setattr(LP, "day_prices", lambda c, day: None)
        monkeypatch.setattr(LP, "_cache", lambda c: __import__("pathlib").Path("/nonexistent-ipo-cache"))
        assert SV.record_outcomes(db, i.id, now=now, nse=object()) == 0  # type: ignore[arg-type]
        assert db.get(IpoOutcome, i.id) is None
