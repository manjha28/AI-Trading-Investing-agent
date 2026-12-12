"""One row per stock per formation date: features known at that date, the universe facts, and (when the window is over) the outcome.

The universe at each date is every stock that had a price that day and passed the floors, INCLUDING stocks that later failed or were delisted (when the source carries them). The coverage
report counts how many priced stocks had no statements: if many did, the learned picture leans toward survivors and the report says so."""
from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from app.research.multibagger_ml import features as F
from app.research.multibagger_ml.config import MLConfig
from app.research.multibagger_ml.history import History
from app.research.multibagger_ml.labels import is_multibagger, is_wipeout, outcome, price_on


def formation_dates(hist: History, cfg: MLConfig, *, until: date | None = None) -> list[date]:
    end = until or hist.data_end
    if end is None:
        return []
    starts = [df.index[0] for df in hist.prices.values() if len(df)]
    first = max(cfg.timing.first_year, min(starts).year) if starts else cfg.timing.first_year
    return [date(y, m, 1) for y in range(first, end.year + 1) for m in cfg.timing.formation_months if date(y, m, 1) <= end]


def build(hist: History, cfg: MLConfig, dates: list[date] | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    dates = dates if dates is not None else formation_dates(hist, cfg)
    data_end = hist.data_end
    by_symbol = {s: g.reset_index(drop=True) for s, g in hist.fundamentals.groupby("symbol")} if not hist.fundamentals.empty else {}
    empty = pd.DataFrame(columns=list(hist.fundamentals.columns))
    rows: list[dict[str, Any]] = []
    coverage: dict[str, dict[str, int]] = {}
    for t0 in dates:
        cov = {"priced": 0, "with_statements": 0, "in_universe": 0, "labelled": 0, "multibaggers": 0}
        for sym, px in hist.prices.items():
            if price_on(px, t0) is None:
                continue
            cov["priced"] += 1
            fund = by_symbol.get(sym, empty)
            feats, facts = F.compute(fund, px, hist.splits.get(sym, []), t0, cfg.timing)
            if (facts.get("annual_rows") or 0) > 0:
                cov["with_statements"] += 1
            if not F.passes_floors(facts, cfg.universe):
                continue
            cov["in_universe"] += 1
            row: dict[str, Any] = {"symbol": sym, "t0": t0, **feats, "mcap_cr": facts["mcap_cr"], "y": None, "multiple": None, "excess": None, "wipeout": None, "exit": None}
            o = outcome(px, t0, cfg.label, data_end=data_end, delisting=hist.delistings.get(sym), benchmark=hist.benchmark) if data_end else None
            if o is not None:
                row.update(y=int(is_multibagger(o, cfg.label)), multiple=o.multiple, excess=None if not o.bench_multiple else o.multiple / o.bench_multiple,
                           wipeout=int(is_wipeout(o, cfg.label)), exit=o.exit)
                cov["labelled"] += 1
                cov["multibaggers"] += row["y"]
            rows.append(row)
        coverage[t0.isoformat()] = cov
    df = pd.DataFrame(rows, columns=["symbol", "t0", *F.FEATURES, "mcap_cr", "y", "multiple", "excess", "wipeout", "exit"])
    priced = sum(c["priced"] for c in coverage.values())
    stmt = sum(c["with_statements"] for c in coverage.values())
    report = {"source": hist.source, "data_end": None if data_end is None else data_end.isoformat(), "formation_dates": len(dates), "by_date": coverage,
              "statement_coverage": None if not priced else round(stmt / priced, 3), "has_delisting_records": bool(hist.delistings),
              "has_volume": any(df_["traded_value"].notna().any() for df_ in hist.prices.values())}
    return df, report
