"""The history panel the scanner learns from, independent of where it came from.

Two loaders build the same ``History``:

* ``load_csv(folder)``: files exported from any long-history source (CMIE Prowess, EODHD, ACE Equity, NSE/BSE filings parsed offline, ...). Files, all with a header row:
    fundamentals.csv  symbol, period_end (YYYY-MM-DD), filed_on (YYYY-MM-DD or empty), revenue, pat, ebit, cfo, fcf, capex, total_assets, equity, debt, cash, shares
                      (annual statements; amounts in rupees; empty = unknown, never zero; ``shares`` on the share basis of the period itself)
    prices.csv        symbol, date, close, traded_value   (close adjusted for splits and bonuses to today's basis; traded_value in rupees, optional)
    splits.csv        symbol, ex_date, ratio              (optional; ratio = new shares per old share, e.g. 5 for a 1:5 split, 2 for a 1:1 bonus)
    delistings.csv    symbol, date, outcome, exit_price   (optional; outcome = acquired | failed | unknown; exit_price adjusted like close, optional)
    benchmark.csv     date, close                         (optional; e.g. NIFTY 500)
  Delisted companies MUST be included in fundamentals.csv and prices.csv for the test to be free of survivorship bias.

* ``load_db(db)``: the app's own stored data (annual ``instrument_fundamentals`` with filing dates, real daily bars, split/bonus corporate actions, the NIFTY 500 index bars). Today
  this holds 3 to 4 years of statements for listed stocks only, which is too shallow to label multi-year outcomes; it is what live scoring uses.
"""
from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

FUND_FIELDS = ("revenue", "pat", "ebit", "cfo", "fcf", "capex", "total_assets", "equity", "debt", "cash", "shares")
OUTCOMES = ("acquired", "failed", "unknown")


@dataclass
class History:
    fundamentals: pd.DataFrame                                   # one row per symbol and annual period; columns: symbol, period_end, filed_on + FUND_FIELDS
    prices: dict[str, pd.DataFrame]                              # symbol -> frame indexed by date (sorted) with close and traded_value (NaN when unknown)
    splits: dict[str, list[tuple[date, float]]] = field(default_factory=dict)
    delistings: dict[str, tuple[date, str, float | None]] = field(default_factory=dict)
    benchmark: pd.Series | None = None                           # index level by date
    source: str = "unknown"

    @property
    def data_end(self) -> date | None:
        ends = [df.index[-1] for df in self.prices.values() if len(df)]
        return max(ends) if ends else None

    def symbols(self) -> list[str]:
        return sorted(self.prices)


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else x


def _day(v: Any) -> date | None:
    if v is None or v == "" or (isinstance(v, float) and math.isnan(v)):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v).strip()[:10])


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(fh)]


def fundamentals_frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    out = []
    for r in rows:
        sym, pe = (r.get("symbol") or "").strip().upper(), _day(r.get("period_end"))
        if not sym or pe is None:
            continue
        out.append({"symbol": sym, "period_end": pe, "filed_on": _day(r.get("filed_on")), **{k: _num(r.get(k)) for k in FUND_FIELDS}})
    df = pd.DataFrame(out, columns=["symbol", "period_end", "filed_on", *FUND_FIELDS])
    return df.sort_values(["symbol", "period_end"]).drop_duplicates(["symbol", "period_end"], keep="last").reset_index(drop=True)


def price_frames(rows: list[tuple[str, date | None, float | None, float | None]]) -> dict[str, pd.DataFrame]:
    by: dict[str, list[tuple[date, float, float | None]]] = {}
    for sym, d, close, tv in rows:
        if d is not None and close is not None and close > 0:
            by.setdefault(sym, []).append((d, close, tv))
    out = {}
    for sym, items in by.items():
        df = pd.DataFrame(items, columns=["date", "close", "traded_value"]).drop_duplicates("date", keep="last").set_index("date").sort_index()
        df["traded_value"] = df["traded_value"].astype(float)
        out[sym] = df
    return out


def load_csv(folder: str | Path, *, source: str | None = None) -> History:
    folder = Path(folder)
    fundamentals = fundamentals_frame(_read(folder / "fundamentals.csv"))
    prices = price_frames([((r.get("symbol") or "").upper(), _day(r.get("date")), _num(r.get("close")), _num(r.get("traded_value")))
                           for r in _read(folder / "prices.csv") if r.get("symbol") and r.get("date")])
    splits: dict[str, list[tuple[date, float]]] = {}
    if (folder / "splits.csv").exists():
        for r in _read(folder / "splits.csv"):
            d, ratio = _day(r.get("ex_date")), _num(r.get("ratio"))
            if r.get("symbol") and d and ratio and ratio > 0:
                splits.setdefault(r["symbol"].upper(), []).append((d, ratio))
    delistings: dict[str, tuple[date, str, float | None]] = {}
    if (folder / "delistings.csv").exists():
        for r in _read(folder / "delistings.csv"):
            d, outcome = _day(r.get("date")), (r.get("outcome") or "unknown").lower()
            if r.get("symbol") and d:
                delistings[r["symbol"].upper()] = (d, outcome if outcome in OUTCOMES else "unknown", _num(r.get("exit_price")))
    bench = None
    if (folder / "benchmark.csv").exists():
        b = [(_day(r.get("date")), _num(r.get("close"))) for r in _read(folder / "benchmark.csv")]
        bench = pd.Series({d: c for d, c in b if d and c}).sort_index()
    return History(fundamentals, prices, {k: sorted(v) for k, v in splits.items()}, delistings, bench, source or f"csv:{folder.name}")


def load_db(db: Any, *, symbols: list[str] | None = None, since: date | None = None) -> History:
    """The app's stored data. Read-only. Stocks only (NSE equities, funds skipped)."""
    from sqlalchemy import select

    from app.models import CorporateAction, Instrument, InstrumentFundamental, MarketBar
    from app.services import instrument_kind

    q = select(Instrument).where(Instrument.asset_class == "equity", Instrument.country == "IN", Instrument.is_synthetic.is_(False))
    if symbols:
        q = q.where(Instrument.symbol.in_(symbols))
    insts = [i for i in db.scalars(q) if not instrument_kind.is_fund(i)]
    by_id = {i.id: i.symbol for i in insts}
    rows: list[dict[str, Any]] = []
    for f in db.scalars(select(InstrumentFundamental).where(InstrumentFundamental.instrument_id.in_(list(by_id)), InstrumentFundamental.period_type == "annual")):
        ex = f.extra_metrics or {}

        def x(key: str) -> float | None:
            v = ex.get(key)
            return _num(v.get("value") if isinstance(v, dict) else v)

        pbt, intr = x("profit_before_tax"), x("interest_expense")
        ebit = x("ebit") if x("ebit") is not None else (pbt + intr if pbt is not None and intr is not None else None)
        rows.append({"symbol": by_id[f.instrument_id], "period_end": f.period_end, "filed_on": getattr(f, "filed_on", None), "revenue": _num(f.revenue), "pat": _num(f.net_income),
                     "ebit": ebit, "cfo": _num(f.operating_cash_flow), "fcf": _num(f.free_cash_flow), "capex": None, "total_assets": _num(f.total_assets), "equity": _num(f.total_equity),
                     "debt": _num(f.total_debt), "cash": x("cash"), "shares": _num(f.shares_outstanding)})
    bars = select(MarketBar.instrument_id, MarketBar.timestamp, MarketBar.close, MarketBar.volume).where(
        MarketBar.instrument_id.in_(list(by_id)), MarketBar.interval == "1d", MarketBar.is_synthetic.is_(False))
    if since:
        bars = bars.where(MarketBar.timestamp >= datetime(since.year, since.month, since.day))
    price_rows = []
    for iid, ts, close, vol in db.execute(bars):
        c = _num(close)
        price_rows.append((by_id[iid], ts.date(), c, None if c is None or vol is None else c * float(vol)))
    splits: dict[str, list[tuple[date, float]]] = {}
    for a in db.scalars(select(CorporateAction).where(CorporateAction.instrument_id.in_(list(by_id)), CorporateAction.action_type.in_(("split", "bonus")))):
        if a.ratio:                                                 # shares multiply by the ratio for a split and by 1 + ratio for a bonus (corporate_action_service's rule)
            splits.setdefault(by_id[a.instrument_id], []).append((a.ex_date, float(a.ratio) if a.action_type == "split" else 1.0 + float(a.ratio)))
    splits = {k: sorted(set(v)) for k, v in splits.items()}       # the same action may be stored once per owner
    bench = None
    idx = db.scalar(select(Instrument.id).where(Instrument.symbol == "^CRSLDX"))
    if idx is not None:
        pts = db.execute(select(MarketBar.timestamp, MarketBar.close).where(MarketBar.instrument_id == idx, MarketBar.interval == "1d")).all()
        bench = pd.Series({ts.date(): float(c) for ts, c in pts}).sort_index() if pts else None
    return History(fundamentals_frame(rows), price_frames(price_rows), splits, {}, bench, "app database")
