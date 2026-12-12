"""Outcome of holding a stock from a formation date for the label horizon. Price-only (dividends left out: small next to a multi-x move, and it keeps every source comparable).

A stock that stops trading inside the window is NOT dropped (dropping it is survivorship bias): an 'acquired' exit is valued at its exit price (or last close), a 'failed' or unknown exit
counts as a total loss when ``unknown_exit_is_loss`` is set. A window that runs past the end of the data is unlabelled."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from app.research.multibagger_ml.config import LabelConfig


@dataclass(frozen=True)
class Outcome:
    multiple: float                # end value / start price
    exit: str                      # 'held' | 'acquired' | 'failed' | 'unknown'
    bench_multiple: float | None


def add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:             # 29 February
        return d.replace(year=d.year + years, day=28)


def price_on(df: pd.DataFrame | pd.Series, d: date, *, max_gap_days: int = 10) -> float | None:
    """Last close on or before ``d`` within ``max_gap_days``; None otherwise."""
    s = df["close"] if isinstance(df, pd.DataFrame) else df
    if s is None or len(s) == 0:
        return None
    pos = s.index.searchsorted(d, side="right") - 1
    if pos < 0:
        return None
    if (d - s.index[pos]).days > max_gap_days:
        return None
    return float(s.iloc[pos])


def outcome(prices: pd.DataFrame, t0: date, cfg: LabelConfig, *, data_end: date, delisting: tuple[date, str, float | None] | None = None,
            benchmark: pd.Series | None = None) -> Outcome | None:
    """None when the start price is missing or the window is not over within the data."""
    end = add_years(t0, cfg.horizon_years)
    if end > data_end:
        return None
    p0 = price_on(prices, t0)
    if p0 is None or p0 <= 0:
        return None
    bench = None
    if benchmark is not None and len(benchmark):
        b0, b1 = price_on(benchmark, t0), price_on(benchmark, end)
        bench = b1 / b0 if b0 and b1 else None
    last_day = prices.index[-1]
    if last_day >= end - timedelta(days=cfg.stop_gap_days):
        p1 = price_on(prices, end, max_gap_days=cfg.stop_gap_days)
        if p1 is not None:
            return Outcome(p1 / p0, "held", bench)
    # stopped trading inside the window
    kind, exit_price = ("unknown", None) if delisting is None else (delisting[1], delisting[2])
    if kind == "acquired":
        px = exit_price if exit_price else float(prices["close"].iloc[-1])
        return Outcome(px / p0, "acquired", bench)
    if kind == "failed" or cfg.unknown_exit_is_loss:
        return Outcome(0.0, kind, bench)
    return None


def is_multibagger(o: Outcome, cfg: LabelConfig) -> bool:
    return o.multiple >= cfg.multiple


def is_wipeout(o: Outcome, cfg: LabelConfig) -> bool:
    return o.multiple <= cfg.wipeout_multiple
