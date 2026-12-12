"""Point-in-time features of one stock at one formation date. Only statements KNOWN by that date are used: filed on or before it, or (with no filing date) at least
``annual_known_lag_days`` after the period end. Prices up to and including that date. Unknown stays None (never zero).

Feature choice follows what long-horizon studies of big winners found mattered (small size, cheapness on cash flow and book, profitability, reinvestment that earns its keep, no heavy
dilution, buying after a fall rather than at a high) plus the growth facts practitioners screen on, which the model may well find useless: that is for the test to say."""
from __future__ import annotations

import math
from datetime import date, timedelta

import pandas as pd

from app.research.multibagger_ml.config import TimingConfig, UniverseConfig
from app.research.multibagger_ml.labels import price_on

CRORE = 1e7
FEATURES = (
    "log_mcap", "earnings_yield", "fcf_yield", "book_to_market", "sales_to_price", "roce", "roe", "op_margin", "cash_conversion",
    "rev_cagr_3y", "pat_cagr_3y", "growth_consistency", "reinvest_gap", "debt_to_equity", "dilution_3y", "mom_12m", "off_52w_high", "off_52w_low",
    "log_traded_value", "history_years",
)
LABELS = {
    "log_mcap": "Size (market cap)", "earnings_yield": "Earnings yield", "fcf_yield": "Free cash flow yield", "book_to_market": "Book to market", "sales_to_price": "Sales to price",
    "roce": "Return on capital employed", "roe": "Return on equity", "op_margin": "Operating margin", "cash_conversion": "Cash from operations / profit (3y)",
    "rev_cagr_3y": "Revenue growth (3y)", "pat_cagr_3y": "Profit growth (3y)", "growth_consistency": "Years of revenue growth", "reinvest_gap": "Assets growing faster than operating profit",
    "debt_to_equity": "Debt to equity", "dilution_3y": "Share count growth (3y)", "mom_12m": "Price change (12 months)", "off_52w_high": "Below 52-week high",
    "off_52w_low": "Above 52-week low", "log_traded_value": "Daily traded value", "history_years": "Years of statements",
}


def _f(x: object) -> float | None:
    try:
        v = float(x)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def _div(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None or b == 0 else a / b


def cagr(first: float | None, last: float | None, years: float) -> float | None:
    if first is None or last is None or first <= 0 or last <= 0 or years <= 0:
        return None
    return (last / first) ** (1 / years) - 1


def known_annuals(fund: pd.DataFrame, t0: date, timing: TimingConfig) -> pd.DataFrame:
    """Annual rows of ONE stock that were public on ``t0``."""
    if fund.empty:
        return fund
    lag = timedelta(days=timing.annual_known_lag_days)
    known = [(fo if isinstance(fo, date) and not pd.isna(fo) else None) or (pe + lag) for pe, fo in zip(fund["period_end"], fund["filed_on"])]
    mask = [k <= t0 for k in known]
    return fund[mask].sort_values("period_end")


def shares_today_basis(shares: float | None, period_end: date, splits: list[tuple[date, float]]) -> float | None:
    """A period's share count restated to the share basis of the adjusted prices (every later split / bonus multiplies it)."""
    if shares is None:
        return None
    for ex, ratio in splits:
        if ex > period_end and ratio > 0:
            shares *= ratio
    return shares


def market_cap(close: float | None, last_row: pd.Series, splits: list[tuple[date, float]]) -> float | None:
    sh = shares_today_basis(_f(last_row.get("shares")), last_row["period_end"], splits)
    return None if close is None or sh is None or sh <= 0 else close * sh


def compute(fund: pd.DataFrame, prices: pd.DataFrame, splits: list[tuple[date, float]], t0: date, timing: TimingConfig) -> tuple[dict[str, float | None], dict[str, float | None]]:
    """(features, facts) for one stock at ``t0``. ``facts`` carries what the universe floors need: mcap_cr, price, median traded value, annual rows, statement age."""
    ann = known_annuals(fund, t0, timing)
    hist = prices[prices.index <= t0]
    close = price_on(prices, t0)
    facts: dict[str, float | None] = {"price": close, "annual_rows": float(len(ann)), "statement_age_days": None, "mcap_cr": None, "median_traded_value_cr": None}
    feats: dict[str, float | None] = {k: None for k in FEATURES}
    if len(hist):
        last60 = hist["traded_value"].tail(60).dropna()
        if len(last60) >= 20:
            med_cr = float(last60.median()) / CRORE
            facts["median_traded_value_cr"] = med_cr
            feats["log_traded_value"] = math.log(max(med_cr, 1e-6))
        year = hist[hist.index > t0 - timedelta(days=366)]["close"]
        if len(year) >= 200 and close:
            feats["off_52w_high"] = close / float(year.max()) - 1
            feats["off_52w_low"] = close / float(year.min()) - 1
            p_year_ago = price_on(prices, t0 - timedelta(days=365))
            feats["mom_12m"] = None if not p_year_ago else close / p_year_ago - 1
    if ann.empty:
        return feats, facts
    last = ann.iloc[-1]
    facts["statement_age_days"] = float((t0 - last["period_end"]).days)
    feats["history_years"] = float(min(len(ann), 10))
    mcap = market_cap(close, last, splits)
    if mcap:
        facts["mcap_cr"] = mcap / CRORE
        feats["log_mcap"] = math.log(mcap / CRORE)
    rev, pat, ebit, cfo, eq, debt, cash = (_f(last.get(k)) for k in ("revenue", "pat", "ebit", "cfo", "equity", "debt", "cash"))
    fcf = _f(last.get("fcf"))
    if fcf is None and cfo is not None and _f(last.get("capex")) is not None:
        fcf = cfo - abs(_f(last.get("capex")) or 0.0)
    feats["earnings_yield"] = _div(pat, mcap)
    feats["fcf_yield"] = _div(fcf, mcap)
    feats["book_to_market"] = _div(eq, mcap)
    feats["sales_to_price"] = _div(rev, mcap)
    cap = None if eq is None or debt is None else eq + debt - (cash or 0.0)
    feats["roce"] = _div(ebit, cap) if cap and cap > 0 else None
    feats["roe"] = _div(pat, eq) if eq and eq > 0 else None
    feats["op_margin"] = _div(ebit, rev) if rev and rev > 0 else None
    feats["debt_to_equity"] = _div(debt, eq) if eq and eq > 0 else None
    last3 = ann.tail(3)
    pats, cfos = [_f(v) for v in last3["pat"]], [_f(v) for v in last3["cfo"]]
    if len(last3) == 3 and all(v is not None for v in pats + cfos) and sum(pats) > 0:   # type: ignore[arg-type]
        feats["cash_conversion"] = sum(cfos) / sum(pats)   # type: ignore[arg-type]
    if len(ann) >= 4:
        a4 = ann.tail(4)
        feats["rev_cagr_3y"] = cagr(_f(a4["revenue"].iloc[0]), rev, 3)
        feats["pat_cagr_3y"] = cagr(_f(a4["pat"].iloc[0]), pat, 3)
        sh0 = shares_today_basis(_f(a4["shares"].iloc[0]), a4["period_end"].iloc[0], splits)
        sh1 = shares_today_basis(_f(last.get("shares")), last["period_end"], splits)
        feats["dilution_3y"] = None if not sh0 or not sh1 else sh1 / sh0 - 1
    revs = [_f(v) for v in ann.tail(6)["revenue"]]
    steps = [(a, b) for a, b in zip(revs, revs[1:]) if a is not None and b is not None and a > 0]
    if len(steps) >= 2:
        feats["growth_consistency"] = sum(1 for a, b in steps if b > a) / len(steps)
    if len(ann) >= 2:
        prev = ann.iloc[-2]
        a0, a1, e0 = _f(prev.get("total_assets")), _f(last.get("total_assets")), _f(prev.get("ebit"))
        if a0 and a1 and a0 > 0 and e0 and e0 > 0 and ebit is not None:
            feats["reinvest_gap"] = 1.0 if (a1 / a0) > (ebit / e0) else 0.0
    return feats, facts


def passes_floors(facts: dict[str, float | None], cfg: UniverseConfig) -> bool:
    price, mcap, rows, age, tv = facts.get("price"), facts.get("mcap_cr"), facts.get("annual_rows") or 0, facts.get("statement_age_days"), facts.get("median_traded_value_cr")
    if price is None or price < cfg.min_price or mcap is None or mcap < cfg.min_mcap_cr or rows < cfg.min_annual_rows:
        return False
    if age is None or age > cfg.max_statement_age_days:
        return False
    return tv is None or tv >= cfg.min_median_traded_value_cr          # a source with no volume cannot apply the liquidity floor; the report says so


def rank_matrix(df: pd.DataFrame, features: tuple[str, ...] = FEATURES) -> pd.DataFrame:
    """Cross-sectional percentile ranks (0..1) per formation date; unknown -> 0.5 (the middle, so missing data neither helps nor hurts) and a ``missing_share`` column."""
    out = pd.DataFrame(index=df.index)
    for f in features:
        col = pd.to_numeric(df[f], errors="coerce")
        out[f] = col.groupby(df["t0"]).rank(pct=True).fillna(0.5) if "t0" in df else col.rank(pct=True).fillna(0.5)
    out["missing_share"] = df[list(features)].isna().mean(axis=1)
    return out
