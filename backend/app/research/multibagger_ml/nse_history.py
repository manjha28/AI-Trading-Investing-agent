"""Turns NSE's own public files into the multibagger history folder that ``history.load_csv`` reads (pure functions; the network side is ``scripts/build_multibagger_history_nse.py``).

Sources and how each gap is closed:

* Prices: the daily equity bhavcopy, one file per trading day. Every company that traded that day is in it, so companies that later left the exchange are in the history too (no
  survivorship bias from the price side). Only company shares are kept: series EQ, BE and BZ with an ``INE`` ISIN (ETFs and fund units have ``INF`` ISINs).
* Splits and bonuses: NSE restates the previous close on an ex-date (``PREVCLOSE``). The day's factor is yesterday's close divided by that restated previous close; a factor more than 2%
  away from 1 is a split, bonus, rights issue or consolidation. Prices are divided by every later factor (adjusted to today's basis) and each factor is listed in splits.csv.
* Renamed companies: a symbol that stops trading and a new symbol that starts within 15 days carrying the same ISIN are the same company; the history is joined under the newest symbol.
* Delisted companies: a symbol whose last trading day is more than 30 days before the data ends. NSE's files do not say why it left, so the outcome is 'unknown'.
* Statements: the year-end results filings (XBRL) on NSE, dated by their broadcast date, parsed with the app's own parsers (``app.services.nse_data``). Share count is paid-up equity
  capital divided by face value; when a filing lacks those it is profit divided by basic EPS. Capital expenditure is read where the cash flow carries it; otherwise capex and free cash
  flow stay empty (unknown).
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable

import pandas as pd

KEEP_SERIES = {"EQ", "BE", "BZ"}
ADJUST_TOLERANCE = 0.02            # a previous-close restatement smaller than this is noise, not a corporate action
MAX_FACTOR = 50.0                  # a factor beyond this (either way) is a data error and is ignored
RENAME_GAP_DAYS = 15
DELISTED_AFTER_DAYS = 30
BHAV_COLUMNS = ("symbol", "series", "isin", "close", "prevclose", "traded_value")


def _f(v: Any) -> float | None:
    try:
        x = float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def parse_bhavcopy(text: str) -> list[tuple[str, str, str, float, float | None, float | None]]:
    """Rows (symbol, series, isin, close, prevclose, traded value in rupees) of company shares from one day's bhavcopy, legacy (before July 2024) or UDIFF format."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    out = []
    for raw in reader:
        r = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
        if "TCKRSYMB" in r:                                                       # UDIFF
            if r.get("FININSTRMTP", "STK") != "STK":
                continue
            sym, series, isin, close, prev, tv = r.get("TCKRSYMB"), r.get("SCTYSRS"), r.get("ISIN"), r.get("CLSPRIC"), r.get("PRVSCLSGPRIC"), r.get("TTLTRFVAL")
        else:                                                                     # legacy
            sym, series, isin, close, prev, tv = r.get("SYMBOL"), r.get("SERIES"), r.get("ISIN"), r.get("CLOSE"), r.get("PREVCLOSE"), r.get("TOTTRDVAL")
        c = _f(close)
        if not sym or (series or "").upper() not in KEEP_SERIES or not (isin or "").upper().startswith("INE") or c is None or c <= 0:
            continue
        p = _f(prev)
        out.append((sym.upper(), series.upper(), isin.upper(), c, p if p and p > 0 else None, _f(tv)))
    return out


def day_frame(day: date, rows: Iterable[tuple[str, str, str, float, float | None, float | None]]) -> pd.DataFrame:
    """One day's rows, one per symbol (EQ preferred over BE / BZ when a symbol trades in both)."""
    df = pd.DataFrame(list(rows), columns=list(BHAV_COLUMNS))
    if df.empty:
        return df.assign(date=pd.Series(dtype="object"))
    df["rank"] = df["series"].map({"EQ": 0, "BE": 1, "BZ": 2})
    df = df.sort_values(["symbol", "rank"]).drop_duplicates("symbol", keep="first").drop(columns="rank")
    df.insert(0, "date", day)
    return df.reset_index(drop=True)


def renames(px: pd.DataFrame) -> dict[str, str]:
    """old symbol -> newest symbol, from ISIN continuity (a symbol ends and another starts within RENAME_GAP_DAYS with the same ISIN)."""
    g = px.sort_values("date").groupby("symbol")
    spans = pd.DataFrame({"first": g["date"].first(), "last": g["date"].last(), "first_isin": g["isin"].first(), "last_isin": g["isin"].last()})
    end = px["date"].max()
    starts: dict[str, list[tuple[date, str]]] = {}
    for sym, s in spans.iterrows():
        starts.setdefault(s["first_isin"], []).append((s["first"], sym))
    step: dict[str, str] = {}
    for sym, s in spans.iterrows():
        if s["last"] >= end:
            continue
        for first, other in sorted(starts.get(s["last_isin"], [])):
            if other != sym and s["last"] < first <= s["last"] + timedelta(days=RENAME_GAP_DAYS):
                step[sym] = other
                break
    out = {}
    for sym in step:
        seen, cur = {sym}, step[sym]
        while cur in step and step[cur] not in seen:
            seen.add(cur)
            cur = step[cur]
        out[sym] = cur
    return out


def adjust(px: pd.DataFrame) -> tuple[pd.DataFrame, list[tuple[str, date, float]]]:
    """Adds ``adj_close`` (split / bonus adjusted to today's basis) per symbol and returns the corporate-action factors found (symbol, ex-date, new shares per old share)."""
    px = px.sort_values(["symbol", "date"]).reset_index(drop=True)
    prev_close = px.groupby("symbol")["close"].shift(1)
    factor = (prev_close / px["prevclose"]).where(px["prevclose"].notna() & prev_close.notna(), 1.0)
    bad = (factor > MAX_FACTOR) | (factor < 1 / MAX_FACTOR)
    factor = factor.where(~bad & ((factor - 1).abs() > ADJUST_TOLERANCE), 1.0)
    px["factor"] = factor
    # the divisor for day j is the product of every factor strictly after j: reverse cumulative product within the symbol, shifted by one
    later = px.iloc[::-1].groupby("symbol")["factor"].cumprod().iloc[::-1]
    px["adj_close"] = px["close"] / (later / px["factor"])
    actions = [(r.symbol, r.date, round(float(r.factor), 4)) for r in px[px["factor"] != 1.0].itertuples()]
    return px.drop(columns="factor"), actions


def build_prices(days: Iterable[pd.DataFrame]) -> dict[str, Any]:
    """Prices, splits and delistings from the per-day frames. Returns {prices, splits, delistings, renames, data_end}."""
    frames = [d for d in days if d is not None and not d.empty]
    if not frames:
        return {"prices": pd.DataFrame(columns=["symbol", "date", "close", "traded_value"]), "splits": [], "delistings": [], "renames": {}, "data_end": None}
    px = pd.concat(frames, ignore_index=True)
    for col in ("close", "prevclose", "traded_value"):
        px[col] = pd.to_numeric(px[col], errors="coerce").astype(float)
    ren = renames(px)
    if ren:
        px["symbol"] = px["symbol"].map(lambda s: ren.get(s, s))
        px = px.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "date"], keep="last")
    px, actions = adjust(px)
    end = px["date"].max()
    last = px.groupby("symbol").tail(1)
    delist = [(r.symbol, r.date, "unknown", round(float(r.adj_close), 4)) for r in last.itertuples() if r.date < end - timedelta(days=DELISTED_AFTER_DAYS)]
    prices = px[["symbol", "date", "adj_close", "traded_value"]].rename(columns={"adj_close": "close"})
    return {"prices": prices, "splits": actions, "delistings": delist, "renames": ren, "data_end": end}


# ───────────── statements ─────────────
SHARE_TAGS = {"paid_up": ("PaidUpValueOfEquityShareCapital",), "face_value": ("FaceValueOfEquityShareCapital",)}
CAPEX_TAGS = ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities", "PurchaseOfPropertyPlantAndEquipment", "PaymentsForPropertyPlantAndEquipment")


def _dec(text: str | None) -> Decimal | None:
    try:
        return None if text is None or not text.strip() else Decimal(text.strip())
    except InvalidOperation:
        return None


def parse_shares_capex(content: bytes, period_end: date) -> dict[str, Decimal]:
    """Share count (paid-up capital / face value) at the year end and the year's capital expenditure (as a positive amount), where the filing carries them."""
    from lxml import etree

    from app.services.nse_data import _contexts
    root = etree.fromstring(content)
    ctx = _contexts(root)
    found: dict[str, Decimal] = {}
    for e in root.iter():
        ln = etree.QName(e).localname
        c = ctx.get(e.get("contextRef") or "")
        if c is None or c["dim"] or c["end"] != period_end:
            continue
        v = _dec(e.text)
        if v is None:
            continue
        for key, tags in SHARE_TAGS.items():
            if ln in tags and key not in found:
                found[key] = v
        if ln in CAPEX_TAGS and "capex" not in found and c["start"] is not None and 350 <= (c["end"] - c["start"]).days <= 380:
            found["capex"] = abs(v)
    out: dict[str, Decimal] = {}
    if found.get("paid_up") and found.get("face_value") and found["face_value"] > 0:
        out["shares"] = (found["paid_up"] / found["face_value"]).quantize(Decimal(1))
    if "capex" in found:
        out["capex"] = found["capex"]
    return out


def annual_row(symbol: str, period_end: date, filed_on: date | None, results: dict[str, Any] | None, balance: dict[str, Decimal] | None, extra: dict[str, Decimal] | None) -> dict[str, Any] | None:
    """One fundamentals.csv row from the parsed year-end filing. Anything the filing lacks stays empty (unknown), never zero."""
    a = (results or {}).get("annual") or {}
    b, x = balance or {}, extra or {}
    if not a and not b:
        return None
    pbt, interest, pat = a.get("pbt"), a.get("interest"), a.get("net_income")
    shares = x.get("shares")
    eps = a.get("eps")
    if shares is None and pat is not None and eps:
        shares = (pat / eps).quantize(Decimal(1))
        if shares <= 0:
            shares = None
    cfo, capex = b.get("cfo"), x.get("capex")
    row = {"symbol": symbol, "period_end": period_end.isoformat(), "filed_on": filed_on.isoformat() if filed_on else "", "revenue": a.get("revenue"), "pat": pat,
           "ebit": pbt + interest if pbt is not None and interest is not None else None, "cfo": cfo, "fcf": cfo - capex if cfo is not None and capex is not None else None, "capex": capex,
           "total_assets": b.get("assets"), "equity": b.get("equity"), "debt": b.get("debt"), "cash": b.get("cash"), "shares": shares}
    return {k: ("" if v is None else str(v)) for k, v in row.items()}


def year_end_filings(filings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """From ``nse_data.pick_filings`` output: one filing per financial year end, the annual filing first, else the year-end (March) quarterly filing, which carries the year's figures."""
    best: dict[date, dict[str, Any]] = {}
    for f in filings:
        if f["kind"] != "annual" and f["period_end"].month != 3:
            continue
        cur = best.get(f["period_end"])
        if cur is None or (f["kind"] == "annual", f["consolidated"]) > (cur["kind"] == "annual", cur["consolidated"]):
            best[f["period_end"]] = f
    return [best[k] for k in sorted(best)]


# ───────────── benchmark ─────────────
def parse_index_history(rows: list[dict[str, Any]]) -> list[tuple[date, float]]:
    """(date, close) from NSE's historical index data, whatever its key spelling (a key with CLOSE and a key with TIMESTAMP or DATE)."""
    out = []
    for r in rows or []:
        keys = {k.upper(): k for k in r}
        ck = next((keys[k] for k in keys if "CLOSE" in k and "PREV" not in k), None)
        dk = next((keys[k] for k in keys if "TIMESTAMP" in k or k.endswith("DATE") or k == "DATE"), None)
        if ck is None or dk is None:
            continue
        c, d = _f(r[ck]), _parse_day(str(r[dk]))
        if c and d:
            out.append((d, c))
    return sorted(set(out))


def _parse_day(s: str) -> date | None:
    s = s.strip()[:11]
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
