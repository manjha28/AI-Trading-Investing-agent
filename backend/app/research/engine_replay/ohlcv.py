"""NSE daily open, high, low, close, volume and delivery, from the public bhavcopy files, split and bonus adjusted to today's share basis.

Two files a day: the equity bhavcopy (legacy before 8 July 2024, UDIFF after; it carries the ISIN, which joins renamed symbols) and the full bhavcopy with delivery
(``sec_bhavdata_full_DDMMYYYY.csv``; delivery is unknown on a day NSE has no such file, never zero). Splits and bonuses are found the same way as the multibagger history
(the restated previous close), and the same factor adjusts open, high, low and close (volume is multiplied by it). Pure functions; nothing here fetches."""
from __future__ import annotations

import csv
import io
from datetime import date
from typing import Any, Iterable

import pandas as pd

from app.research.multibagger_ml import nse_history as H

COLUMNS = ("symbol", "series", "isin", "open", "high", "low", "close", "prevclose", "volume", "traded_value")
SERIES_RANK = {"EQ": 0, "BE": 1, "BZ": 2}


def _f(v: Any) -> float | None:
    return H._f(v)


def parse_bhav_ohlcv(text: str) -> list[tuple[Any, ...]]:
    """Rows (symbol, series, isin, open, high, low, close, prevclose, volume, traded value) of company shares, legacy or UDIFF format."""
    out = []
    for raw in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        r = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
        if "TCKRSYMB" in r:
            if r.get("FININSTRMTP", "STK") != "STK":
                continue
            vals = [r.get(k) for k in ("TCKRSYMB", "SCTYSRS", "ISIN", "OPNPRIC", "HGHPRIC", "LWPRIC", "CLSPRIC", "PRVSCLSGPRIC", "TTLTRADGVOL", "TTLTRFVAL")]
        else:
            vals = [r.get(k) for k in ("SYMBOL", "SERIES", "ISIN", "OPEN", "HIGH", "LOW", "CLOSE", "PREVCLOSE", "TOTTRDQTY", "TOTTRDVAL")]
        sym, series, isin = vals[0], (vals[1] or "").upper(), (vals[2] or "").upper()
        o, h, lo, c, p, v, tv = (_f(x) for x in vals[3:])
        if not sym or series not in H.KEEP_SERIES or not isin.startswith("INE") or c is None or c <= 0:
            continue
        o = o if o and o > 0 else c
        h = max(x for x in (h, o, c) if x is not None and x > 0)
        lo = min(x for x in (lo, o, c) if x is not None and x > 0)
        out.append((sym.upper(), series, isin, o, h, lo, c, p if p and p > 0 else None, v, tv))
    return out


def parse_delivery(text: str) -> list[tuple[str, str, float | None, float | None]]:
    """Rows (symbol, series, delivered quantity, delivery %) from the full bhavcopy; '-' or a value outside 0-100 is unknown."""
    out = []
    for raw in csv.DictReader(io.StringIO(text.lstrip("﻿")), skipinitialspace=True):
        r = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items() if k}
        series = r.get("SERIES", "").upper()
        if series not in H.KEEP_SERIES or not r.get("SYMBOL"):
            continue
        q, p = _f(r.get("DELIV_QTY")), _f(r.get("DELIV_PER"))
        out.append((r["SYMBOL"].upper(), series, q, p if p is not None and 0 <= p <= 100 else None))
    return out


def day_frame(day: date, rows: Iterable[tuple[Any, ...]], delivery: Iterable[tuple[str, str, float | None, float | None]] | None = None) -> pd.DataFrame:
    """One day, one row per symbol (EQ preferred), with delivery % joined on symbol and series (NaN when unknown)."""
    df = pd.DataFrame(list(rows), columns=list(COLUMNS))
    if df.empty:
        return df.assign(date=pd.Series(dtype="object"), deliv_per=pd.Series(dtype=float))
    if delivery is not None:
        dv = pd.DataFrame(list(delivery), columns=["symbol", "series", "deliv_qty", "deliv_per"])
        df = df.merge(dv[["symbol", "series", "deliv_per"]].drop_duplicates(["symbol", "series"]), on=["symbol", "series"], how="left")
    else:
        df["deliv_per"] = float("nan")
    df["rank"] = df["series"].map(SERIES_RANK)
    df = df.sort_values(["symbol", "rank"]).drop_duplicates("symbol", keep="first").drop(columns="rank")
    df.insert(0, "date", day)
    return df.reset_index(drop=True)


def build_panel(days: Iterable[pd.DataFrame]) -> dict[str, Any]:
    """Adjusted daily panel [symbol, date, open, high, low, close, volume, traded_value, deliv_per] plus splits, renames and delistings (as the multibagger history)."""
    frames = [d for d in days if d is not None and not d.empty]
    cols = ["symbol", "date", "open", "high", "low", "close", "volume", "traded_value", "deliv_per"]
    if not frames:
        return {"prices": pd.DataFrame(columns=cols), "splits": [], "delistings": [], "renames": {}, "data_end": None}
    px = pd.concat(frames, ignore_index=True)
    for c in ("open", "high", "low", "close", "prevclose", "volume", "traded_value", "deliv_per"):
        px[c] = pd.to_numeric(px[c], errors="coerce").astype(float)
    ren = H.renames(px)
    if ren:
        px["symbol"] = px["symbol"].map(lambda s: ren.get(s, s))
        px = px.sort_values(["symbol", "date"]).drop_duplicates(["symbol", "date"], keep="last")
    px, actions = H.adjust(px)
    k = px["adj_close"] / px["close"]
    for c in ("open", "high", "low"):
        px[c] = px[c] * k
    px["volume"] = px["volume"] / k
    px["close"] = px["adj_close"]
    end = px["date"].max()
    last = px.groupby("symbol").tail(1)
    delist = [(r.symbol, r.date, "unknown", round(float(r.close), 4)) for r in last.itertuples() if r.date < end - pd.Timedelta(days=H.DELISTED_AFTER_DAYS).to_pytimedelta()]
    return {"prices": px[cols].reset_index(drop=True), "splits": actions, "delistings": delist, "renames": ren, "data_end": end}
