"""Recommendation engine v5: one verdict, one confidence and one set of levels per stock and horizon, from rules written for each horizon.

V1 to V4 keep running unchanged in the background; V5 does not read their scores or verdicts. Its rules (owner, 16 Dec 2026):
  long_term   Is the business worth owning, and is the price sensible? A data gate (five years of annual results), red flags that override everything
              (negative equity, a heavy promoter pledge, interest not covered; for non-lenders only), warnings that cap the call at Watch, a business
              quality score measured against the stock's own industry (falling back to fixed anchors when there are too few peers), and a fair value
              range kept separate from quality (discounted cash flow for operating companies, justified price-to-book for lenders). Sell rules included.
  positional  A rising long-term trend, strong six-month relative strength, growing quarterly sales and profit, and a base breakout or a pullback to the
              10-week average; no entry just before results; stop no wider than the limit; exits by time, target and trailing average.
  swing       Enough trading, a rising 50-day trend, a healthy market, a pullback to the 20-day average or a breakout on volume; no entry just
              before results; stop within the ATR limit; this stock's own history must favour the levels; exits by time and target.
Missing data is never scored as neutral or favourable: it lowers the confidence, and too much of it gives Not enough data.
Thresholds and assumptions below are hypotheses to be checked against the forward record; they are internal (owner: trade secret).
Pure functions apart from ``build_section``, which reads stored data. Decision support, not investment advice.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from statistics import median
from typing import Any, Iterable, Sequence
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

VERSION = "engine-v5-0.1.0"
HORIZONS = ("swing", "positional", "long_term")
BUY = ("buy_now", "buy_on_trigger")
_ORDER = ("buy_now", "buy_on_trigger", "review_exit", "watch", "avoid", "not_assessable")
LABELS = {"buy_now": "Buy now", "buy_on_trigger": "Buy on trigger", "review_exit": "Review holding", "watch": "Watch", "avoid": "Avoid", "not_assessable": "Not enough data"}
HIGH, MEDIUM = 70, 50
WATCH_MAX_CONFIDENCE = 54


@dataclass(frozen=True)
class V5Config:
    # long-term data gate
    years: int = 5
    max_annual_age_days: int = 456                 # latest annual results no older than about 15 months
    # long-term red flags and warnings
    pledge_max_pct: float = 20.0                   # pledged share of the promoter holding
    pledge_rise_flag_pct: float = 10.0             # a pledge that rose and now stands at or above this is a red flag; a smaller rise is a warning
    pledge_max_age_days: int = 200                 # a shareholding filing older than this (two quarters and the filing lag) is too old to rely on for the pledge
    governance_years: int = 2                      # auditor resignations and regulator orders filed within this many years
    interest_cover_min: float = 2.0                # 3-year total operating profit over total interest (non-lenders)
    material_debt_to_equity: float = 0.10          # debt at or above this share of equity in any of the last three years needs interest cover checked
    cfo_pat_min: float = 0.60                      # 5-year operating cash flow over 5-year profit (non-lenders)
    # long-term quality
    min_peers: int = 6
    max_quarter_age_days: int = 165                # the latest quarter compared must have ended within this (90 days plus the 60-day March filing limit, and slack)
    min_quality_weight: float = 0.70               # share of the quality weights that must be measurable
    strong_buy_quality: float = 75.0
    buy_quality: float = 65.0
    watch_quality: float = 40.0
    sell_quality: float = 50.0
    buy_discount: float = 0.15                     # buy only at this discount to the base fair value
    # valuation assumptions (hypotheses, not market facts)
    discount_rate: float = 0.12
    terminal_growth: float = 0.05
    growth_cap: float = 0.20
    explicit_years: int = 10
    # positional
    pos_rs_pct: float = 70.0                       # relative strength in the top 30% of the universe
    pos_base_weeks: int = 10
    pos_base_max_range: float = 0.20
    pos_stop_max: float = 0.12
    pos_rr: float = 2.5
    pos_results_sessions: int = 10
    pos_time_stop_weeks: int = 26
    # swing
    swing_min_value_cr: float = 10.0
    swing_stop_atr: float = 1.5
    swing_rr: float = 2.0
    swing_volume_mult: float = 1.5
    swing_results_sessions: int = 15               # no swing entry when results fall inside the 15-session hold
    swing_time_stop: int = 15


CFG = V5Config()

QUALITY_WEIGHTS = {"returns": 0.30, "cash": 0.20, "growth": 0.20, "stability": 0.15, "balance": 0.15}
# fixed anchors (value scoring 0, value scoring 100) used when fewer than min_peers industry peers have the metric
ANCHORS = {"returns": (8.0, 25.0), "returns_lender": (8.0, 18.0), "roa": (0.5, 2.0), "cash": (0.5, 1.1), "cagr": (0.0, 20.0), "consistency": (0.25, 1.0),
           "stability": (15.0, 2.0), "stability_lender": (8.0, 1.5), "balance": (4.0, 0.0), "balance_lender": (8.0, 15.0)}


# ---------------------------------------------------------------- helpers

def _f(x: Any) -> float | None:
    if isinstance(x, dict):
        x = x.get("value")
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _lerp(v: float, at0: float, at100: float) -> float:
    if at100 == at0:
        return 50.0
    return _clamp((v - at0) / (at100 - at0) * 100.0)


def _px(v: float | None) -> str | None:
    return None if v is None else f"{v:.2f}"


def band(score: float | None) -> str | None:
    if score is None:
        return None
    return "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"


def _result(decision: str, why: list[str], confidence: float | None, *, label: str | None = None, levels: dict[str, Any] | None = None,
            exits: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    conf = None if decision == "not_assessable" or confidence is None else round(_clamp(confidence))
    if decision == "watch" and conf is not None:
        conf = min(conf, WATCH_MAX_CONFIDENCE)     # a Watch never shows a score that reads like a buy
    out = {"version": VERSION, "decision": decision, "label": label or LABELS[decision], "confidence": conf, "band": band(conf), "why": why[:4],
           "levels": levels, "exits": exits or []}
    out.update(extra)
    return out


# ---------------------------------------------------------------- statements

def annual_rows(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Stored annual statement rows (ORM rows or dicts) -> plain dicts, oldest first. EBIT and EBITDA are rebuilt from filed figures here, never read
    from a stored 'operating profit' (two sources store different things under that key)."""
    out = []
    for r in rows:
        g = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k, None))
        if g("period_type") not in (None, "annual"):
            continue
        ex = g("extra_metrics") or {}
        basis = g("statement_basis")
        sources = g("field_sources") or {}
        if basis is None and not (isinstance(r, dict) and "field_sources" not in r):
            continue  # a stored row with no statement basis can supply no figure; it must not hide the filed years behind it

        def value(field: str) -> float | None:
            raw = g(field)
            if isinstance(r, dict) and "field_sources" not in r:
                return _f(raw)  # direct pure-function input; ORM data always requires persisted field provenance
            source = sources.get(field)
            if not isinstance(source, dict) or not source.get("source") or not source.get("basis") or source.get("basis") != basis:
                return None
            return _f(raw)

        def extra(name: str) -> float | None:
            raw = ex.get(name)
            if isinstance(r, dict) and "field_sources" not in r:
                return _f(raw)
            if not isinstance(raw, dict) or not raw.get("source") or not raw.get("basis") or raw.get("basis") != basis:
                return None
            return _f(raw)

        d = {"period_end": g("period_end"), "basis": basis, "revenue": value("revenue"), "pat": value("net_income"), "cfo": value("operating_cash_flow"),
             "equity": value("total_equity"), "debt": value("total_debt"), "assets": value("total_assets"), "shares": value("shares_outstanding"),
             "fcf_col": value("free_cash_flow"), "interest": extra("interest_expense"), "pbt": extra("profit_before_tax"),
             "other_income": extra("other_income"), "depreciation": extra("depreciation"), "cash": extra("cash"), "capex": extra("capital_expenditure")}
        if d["shares"] == 0:
            d["shares"] = None
        # EBIT = PBT + interest - other income, only when all three are filed (a missing other income is unknown, not zero); else the source's own EBIT
        if d["pbt"] is not None and d["interest"] is not None and d["other_income"] is not None:
            d["ebit"] = d["pbt"] + d["interest"] - d["other_income"]
        else:
            d["ebit"] = _f(ex.get("ebit"))
        d["ebitda"] = None if d["ebit"] is None or d["depreciation"] is None else d["ebit"] + d["depreciation"]
        if d["cfo"] is not None and d["capex"] is not None:
            d["fcf"] = d["cfo"] - abs(d["capex"])
        else:
            d["fcf"] = d["fcf_col"]
        out.append(d)
    return sorted((d for d in out if d["period_end"] is not None), key=lambda d: d["period_end"])


def quarterly_rows(rows: Iterable[Any]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        g = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k, None))
        if g("period_type") != "quarterly" or g("period_end") is None:
            continue
        basis = g("statement_basis")
        fs = g("field_sources") or {}
        extras = g("extra_metrics") or {}
        marker = extras.get("_nse_filing") if isinstance(extras, dict) else None
        filed = g("filed_on")
        marker_date = marker.get("filed_on") if isinstance(marker, dict) else None
        official = bool(
            g("source") == "nse_results" and basis in ("standalone", "consolidated") and filed is not None
            and marker_date == filed.isoformat()
            and marker.get("basis") == basis
            and marker.get("xbrl")
        ) if isinstance(marker, dict) else False
        if not official and isinstance(fs, dict):
            # Older NSE rows without a processed-filing marker remain usable only when an NSE-sourced, basis-matched
            # statement field has an official NSE evidence URL and a real filing date.
            def official_evidence(field: str) -> bool:
                provenance = fs.get(field)
                url = urlparse(str(provenance.get("source_url", ""))) if isinstance(provenance, dict) else None
                host = (url.hostname or "").lower() if url else ""
                return bool(isinstance(provenance, dict) and provenance.get("source") == "nse_results" and provenance.get("basis") == basis
                            and url and url.scheme == "https" and (host == "nseindia.com" or host.endswith(".nseindia.com")))
            official = bool(filed is not None and basis in ("standalone", "consolidated") and any(official_evidence(k) for k in ("revenue", "net_income")))
        def value(field: str) -> float | None:
            raw = g(field)
            if isinstance(r, dict) and "field_sources" not in r:
                return _f(raw)
            provenance = fs.get(field) if isinstance(fs, dict) else None
            if not isinstance(provenance, dict) or not provenance.get("source") or provenance.get("basis") != basis or basis not in ("standalone", "consolidated"):
                return None
            return _f(raw)

        if isinstance(r, dict):
            official = bool(r.get("filed_on_verified"))
        out.append({"period_end": g("period_end"), "basis": basis, "revenue": value("revenue"), "pat": value("net_income"), "filed_on": filed,
                    "filed_on_verified": official})
    return sorted(out, key=lambda d: d["period_end"])


def last_years(annual: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    """The latest run of consecutive yearly rows on one known statement basis (up to n), oldest first; standalone and consolidated years never mix, and a
    year of unknown basis joins nothing."""
    if not annual:
        return []
    basis = annual[-1]["basis"]
    if basis is None:
        return []                               # an unknown basis can't be shown to match any other year
    rows = [r for r in annual if r["basis"] == basis]
    run = [rows[-1]]
    for r in reversed(rows[:-1]):
        gap = (run[0]["period_end"] - r["period_end"]).days
        if 300 <= gap <= 430:
            run.insert(0, r)
            if len(run) == n:
                break
        elif gap > 430:
            break
    return run


NOT_ASSESSED = {
    "insurer_or_holding": "Insurers and holding companies need their own measures, which are not built yet.",
    "trust": "REITs and InvITs are judged on distributions and their assets, which this engine does not measure yet.",
}


_TRUST_WORD = re.compile(r"\b(reit|invit)s?\b")


def entity_kind(sector_text: str, lender: bool, name: str = "") -> str:
    t = (sector_text or "").casefold()
    both = f"{t} {(name or '').casefold()}"
    if "investment trust" in both or _TRUST_WORD.search(both):
        return "trust"
    if any(w in t for w in ("insurance", "holding compan", "investment compan", "asset management")):
        return "insurer_or_holding"
    return "lender" if lender else "operating"


def _cagr(first: float | None, last: float | None, years: int) -> float | None:
    if first is None or last is None or first <= 0 or last <= 0 or years <= 0:
        return None
    return (last / first) ** (1.0 / years) - 1.0


def quality_metrics(years: list[dict[str, Any]], kind: str) -> dict[str, float | None]:
    """The raw quality measures over the run of years (percent where a percent is natural). None = not measurable."""
    out: dict[str, float | None] = {k: None for k in ("returns", "roa", "cash", "cagr", "consistency", "stability", "balance")}
    if len(years) < 2:
        return out
    if kind == "operating":
        roce = []
        for r in years:
            cap = None if r["equity"] is None or r["debt"] is None or r["cash"] is None else r["equity"] + r["debt"] - r["cash"]
            if r["ebit"] is not None and cap and cap > 0:
                roce.append(r["ebit"] / cap * 100.0)
        if len(roce) >= max(2, len(years) - 1):
            out["returns"] = median(roce)
            out["stability"] = _stdev(roce)
        pats, cfos = [r["pat"] for r in years], [r["cfo"] for r in years]
        if None not in pats and None not in cfos and sum(pats) > 0:
            out["cash"] = sum(cfos) / sum(pats)
        last = years[-1]
        if last["debt"] is not None and last["cash"] is not None:
            net_debt = last["debt"] - last["cash"]
            earn = last["ebitda"] if last["ebitda"] is not None else last["ebit"]
            if net_debt <= 0:
                out["balance"] = 0.0
            elif earn is not None and earn > 0:
                out["balance"] = net_debt / earn
            elif earn is not None:
                out["balance"] = 99.0
    else:
        roe = [r["pat"] / r["equity"] * 100.0 for r in years if r["pat"] is not None and r["equity"] and r["equity"] > 0]
        roa = [r["pat"] / r["assets"] * 100.0 for r in years if r["pat"] is not None and r["assets"] and r["assets"] > 0]
        if len(roe) >= max(2, len(years) - 1):
            out["returns"] = median(roe)
            out["stability"] = _stdev(roe)
        if len(roa) >= max(2, len(years) - 1):
            out["roa"] = median(roa)
        last = years[-1]
        if last["equity"] and last["assets"] and last["assets"] > 0:
            out["balance"] = last["equity"] / last["assets"] * 100.0
    rev = [r["revenue"] for r in years]
    c = _cagr(rev[0], rev[-1], len(years) - 1)
    out["cagr"] = None if c is None else c * 100.0
    ups = [b > a for a, b in zip(rev, rev[1:]) if a is not None and b is not None]
    if len(ups) >= len(years) - 2 and ups:
        out["consistency"] = sum(ups) / len(ups)
    return out


def _stdev(xs: Sequence[float]) -> float | None:
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _score_metric(value: float | None, peers: list[float], anchor: tuple[float, float]) -> tuple[float | None, str | None]:
    """0-100 for one measure: the share of industry peers it beats when enough peers have it, otherwise its place between fixed anchors.
    The anchors' order gives the direction (lower is better when the 100-anchor is the smaller number)."""
    if value is None:
        return None, None
    lower_better = anchor[1] < anchor[0]
    if len(peers) >= CFG.min_peers:
        worse = sum(1 for p in peers if (p > value if lower_better else p < value))
        ties = sum(1 for p in peers if p == value)
        return 100.0 * (worse + 0.5 * ties) / len(peers), "industry"
    return _lerp(value, *anchor), "anchors"


def quality_score(m: dict[str, float | None], kind: str, peers: list[dict[str, float | None]] | None = None) -> dict[str, Any]:
    """Weighted business quality (0-100) and its measured share of the weights. Lenders: no cash-conversion part; returns use ROE and ROA."""
    peers = peers or []
    col = lambda k: [p[k] for p in peers if p.get(k) is not None]  # noqa: E731
    lender = kind != "operating"
    parts: dict[str, float | None] = {}
    basis: set[str] = set()
    if lender:
        r1, b1 = _score_metric(m["returns"], col("returns"), ANCHORS["returns_lender"])
        r2, b2 = _score_metric(m["roa"], col("roa"), ANCHORS["roa"])
        got = [x for x in (r1, r2) if x is not None]
        parts["returns"] = sum(got) / len(got) if got else None
        basis |= {b for b in (b1, b2) if b}
    else:
        parts["returns"], b = _score_metric(m["returns"], col("returns"), ANCHORS["returns"])
        basis |= {b} if b else set()
        parts["cash"], b = _score_metric(m["cash"], col("cash"), ANCHORS["cash"])
        basis |= {b} if b else set()
    g1, b1 = _score_metric(m["cagr"], col("cagr"), ANCHORS["cagr"])
    g2, _ = _score_metric(m["consistency"], [], ANCHORS["consistency"])
    parts["growth"] = None if g1 is None else (g1 if g2 is None else 0.6 * g1 + 0.4 * g2)
    basis |= {b1} if b1 else set()
    parts["stability"], b = _score_metric(m["stability"], col("stability"), ANCHORS["stability_lender" if lender else "stability"])
    basis |= {b} if b else set()
    parts["balance"], b = _score_metric(m["balance"], col("balance"), ANCHORS["balance_lender" if lender else "balance"])
    basis |= {b} if b else set()
    weights = {k: w for k, w in QUALITY_WEIGHTS.items() if not (lender and k == "cash")}
    total = sum(weights.values())
    avail = {k: v for k, v in parts.items() if v is not None and k in weights}
    share = sum(weights[k] for k in avail) / total
    q = None if not avail else sum(weights[k] * v for k, v in avail.items()) / sum(weights[k] for k in avail)
    return {"score": q, "measured_share": share, "parts": parts, "basis": "industry" if basis == {"industry"} else "mixed" if "industry" in basis else "anchors"}


def quality_band(q: float | None) -> str | None:
    if q is None:
        return None
    return "High" if q >= CFG.strong_buy_quality else "Good" if q >= CFG.buy_quality else "Average" if q >= CFG.watch_quality else "Weak"


# ---------------------------------------------------------------- valuation

def dcf_equity(revenue: float, margin: float, g0: float, net_debt: float, cfg: V5Config = CFG) -> float:
    """Equity value: free cash flow = revenue x a normalised margin; growth fades in a straight line from g0 to the terminal rate over the explicit years."""
    r, tg, n = cfg.discount_rate, cfg.terminal_growth, cfg.explicit_years
    rev, pv, fcf = revenue, 0.0, 0.0
    for t in range(1, n + 1):
        g = g0 + (tg - g0) * (t - 1) / (n - 1)
        rev *= 1.0 + g
        fcf = rev * margin
        pv += fcf / (1.0 + r) ** t
    pv += fcf * (1.0 + tg) / (r - tg) / (1.0 + r) ** n
    return pv - net_debt


def implied_growth(price: float, shares: float, revenue: float, margin: float, net_debt: float, cfg: V5Config = CFG) -> float | None:
    """Reverse DCF: the starting growth that makes the base value equal today's price (bisection); None outside -20%..60%."""
    lo, hi = -0.20, 0.60
    f = lambda g: dcf_equity(revenue, margin, g, net_debt, cfg) / shares - price  # noqa: E731
    if f(lo) > 0 or f(hi) < 0:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def fair_value(years: list[dict[str, Any]], kind: str, price: float | None, shares: float | None, cfg: V5Config = CFG) -> dict[str, Any]:
    """Bear / base / bull value per share, or a plain reason why there is none."""
    if kind in NOT_ASSESSED:
        return {"status": "not_assessed", "reason": "Fair value is not assessed for insurers, holding companies, REITs and InvITs."}
    if not years:
        return {"status": "unavailable", "reason": "No compatible annual financial history is stored."}
    if price is None or not shares or shares <= 0:
        return {"status": "unavailable", "reason": "The share count or price is not stored."}
    last = years[-1]
    if kind == "lender":
        roes = sorted(r["pat"] / r["equity"] for r in years if r["pat"] is not None and r["equity"] and r["equity"] > 0)
        if len(roes) < 3 or not last["equity"] or last["equity"] <= 0:
            return {"status": "unavailable", "reason": "Too few years of profit and book value to value this lender."}
        eq = [r["equity"] for r in years if r["equity"]]
        g = _cagr(eq[0], eq[-1], len(years) - 1) if len(eq) == len(years) else None
        g = max(0.0, min(g if g is not None else cfg.terminal_growth, cfg.discount_rate - 0.03, 0.10))
        bvps = last["equity"] / shares
        k = cfg.discount_rate

        def pb(roe: float) -> float:
            # Growth adds value only when the return beats the cost of equity, so take the better of the
            # no-growth value and the growing value. This rises with ROE everywhere; the old split at roe == g
            # dropped the multiple to almost nothing just above the growth rate.
            return max(max(roe, 0.0) / k, (roe - g) / (k - g), 0.0)
        n = len(roes)
        vals = [pb(roes[max(0, n // 4 - (1 if n % 4 == 0 else 0))]) * bvps, pb(median(roes)) * bvps, pb(roes[min(n - 1, (3 * n) // 4)]) * bvps]
        method = "justified price to book"
        implied = None
    else:
        margins = [r["fcf"] / r["revenue"] for r in years if r["fcf"] is not None and r["revenue"] and r["revenue"] > 0]
        if len(margins) < 3:
            return {"status": "unavailable", "reason": "Fewer than three years of free cash flow are stored."}
        margin = median(margins)
        if margin <= 0:
            return {"status": "unavailable", "reason": "Free cash flow has not been positive on average, so a cash-flow value would mean nothing."}
        if last["debt"] is None or last["revenue"] is None or last["cash"] is None:
            return {"status": "unavailable", "reason": "Debt, cash or sales for the latest year is not stored; gross-debt value is not substituted for unknown cash."}
        c = _cagr(years[0]["revenue"], last["revenue"], len(years) - 1)
        g0 = max(0.0, min(c if c is not None else 0.0, cfg.growth_cap))
        net_debt = last["debt"] - last["cash"]
        vals = [dcf_equity(last["revenue"], margin, g, net_debt, cfg) / shares for g in (g0 * 0.5, g0, min(g0 * 1.5, 0.30))]
        method = "discounted cash flow"
        implied = implied_growth(price, shares, last["revenue"], margin, net_debt, cfg)
    if vals[1] <= 0:
        return {"status": "unavailable", "reason": "Debt is larger than the value of the business's cash flows."}
    if not (price / 25.0 <= vals[1] <= price * 25.0):
        return {"status": "unavailable", "reason": "The stored figures do not line up with the share price, so no fair value is shown."}
    bear, base, bull = sorted(max(v, 0.0) for v in vals)
    out = {"status": "available", "method": method, "bear": bear, "base": base, "bull": bull, "buy_below": base * (1.0 - cfg.buy_discount),
           "implied_growth_pct": None if implied is None else round(implied * 100.0, 1)}
    if kind == "operating":
        rates = sorted({max(cfg.terminal_growth + 0.01, cfg.discount_rate - 0.01), cfg.discount_rate, cfg.discount_rate + 0.01})
        terminal_rates = sorted({max(0.0, cfg.terminal_growth - 0.01), cfg.terminal_growth, min(cfg.discount_rate - 0.02, cfg.terminal_growth + 0.01)})
        sensitivity = []
        for discount_rate in rates:
            for terminal_growth in terminal_rates:
                if terminal_growth < discount_rate:
                    variant = replace(cfg, discount_rate=discount_rate, terminal_growth=terminal_growth)
                    sensitivity.append({"discount_rate_pct": round(discount_rate * 100, 1), "terminal_growth_pct": round(terminal_growth * 100, 1),
                                        "value_per_share": dcf_equity(last["revenue"], margin, g0, net_debt, variant) / shares})
        out["assumptions"] = {"revenue_growth_start_pct": round(g0 * 100, 1), "historical_fcf_margin_pct": round(margin * 100, 1),
                              "discount_rate_pct": round(cfg.discount_rate * 100, 1), "terminal_growth_pct": round(cfg.terminal_growth * 100, 1),
                              "explicit_years": cfg.explicit_years, "net_debt": _px(net_debt)}
        out["sensitivity"] = sensitivity
    return out


# ---------------------------------------------------------------- long term

LT_EXITS = ["Sell if a red flag appears: equity turns negative, the promoter pledge becomes heavy, or interest stops being covered.",
            "Sell if business quality weakens clearly, or sales fall two years in a row.",
            "Consider selling if the price runs above the top of the fair value range."]


def long_term(annual: list[dict[str, Any]], *, kind: str, price: float | None, shares: float | None, as_of: date, pledge_pct: float | None = None,
              pledge_history: Sequence[float] = (), governance_events: list[dict[str, Any]] | None = None, peers: list[dict[str, float | None]] | None = None,
              governance_since: date | None = None, pledge_note: str | None = None, governance_note: str | None = None, cfg: V5Config = CFG) -> dict[str, Any]:
    years = last_years(annual, cfg.years)
    flags: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []
    last = years[-1] if years else None
    lender = kind != "operating"
    # red flags first: a known red flag decides even when other data is missing
    if last is not None and last["equity"] is not None and last["equity"] <= 0:
        flags.append("Shareholders' equity is negative.")
    if pledge_pct is not None and pledge_pct > cfg.pledge_max_pct:
        flags.append("A large share of the promoters' holding is pledged.")
    if not lender and len(years) >= 3:
        last3 = years[-3:]
        ints, ebits = [r["interest"] for r in last3], [r["ebit"] for r in last3]
        # debt is material when unknown, when equity is not positive, or when it is a real share of equity; a debt-free company needs no cover check
        material = any(r["debt"] is None or (r["debt"] > 0 and (r["equity"] is None or r["equity"] <= 0 or r["debt"] / r["equity"] >= cfg.material_debt_to_equity))
                       for r in last3)
        if None not in ints and None not in ebits and sum(ints) > 0:
            if sum(ebits) / sum(ints) < cfg.interest_cover_min:
                flags.append("Operating profit has not covered interest comfortably over the last three years.")
        elif material and (None in ints or None in ebits):
            warnings.append("Interest cost or operating profit is missing for the last three years although the company has debt, so interest cover could not be checked.")
        elif material:
            warnings.append("No interest cost is stored for the last three years although the company has debt, so interest cover could not be checked.")
    for e in governance_events or []:
        if e.get("kind") == "auditor_resignation" and "The auditor resigned in the last two years." not in flags:
            flags.append("The auditor resigned in the last two years.")
        elif e.get("kind") == "regulatory_order" and e.get("material") and "SEBI passed an order against the company in the last two years." not in flags:
            flags.append("SEBI passed an order against the company in the last two years.")
        elif e.get("kind") == "regulatory_order" and not e.get("material") and "A regulator's order was filed in the last two years; check what it says." not in warnings:
            warnings.append("A regulator's order was filed in the last two years; check what it says.")
    rose = pledge_pct is not None and len(pledge_history) >= 2 and pledge_history[-1] > 0 and pledge_history[-1] > pledge_history[-2]
    if rose and pledge_history[-1] >= cfg.pledge_rise_flag_pct and not any("pledged" in f for f in flags):
        flags.append("The promoters' pledge has risen and is now significant.")
    # warnings
    if rose and not any("pledge" in f for f in flags):
        warnings.append("The promoters' pledge has risen.")
    if not lender and len(years) >= 3:
        pats, cfos = [r["pat"] for r in years], [r["cfo"] for r in years]
        if None not in pats and None not in cfos and sum(pats) > 0 and sum(cfos) / sum(pats) < cfg.cfo_pat_min:
            warnings.append("Profits have not been turning into cash: operating cash flow is well below reported profit.")
    # unknown governance is not a clean record: it caps the call at Watch (a known red flag above still means Avoid)
    if governance_events is None or governance_since is None:
        warnings.append(governance_note or "Auditor and regulator filings for this stock are not stored, so its governance could not be checked.")
    elif (as_of - governance_since).days < 365 * cfg.governance_years:
        warnings.append(f"Auditor and regulator filings for this stock are stored only from {governance_since.strftime('%d %b %Y')}, not the full two years.")
    if kind == "lender":
        warnings.append("Bad-loan and capital adequacy figures are not stored for lenders, so asset quality could not be checked.")
    if pledge_pct is None:
        warnings.append(pledge_note or "Promoter pledge data is not stored for this stock, so the pledge could not be checked.")
    sell_triggers: list[str] = list(flags)
    revs = [r["revenue"] for r in years]
    if len(revs) >= 3 and None not in revs[-3:] and revs[-1] < revs[-2] < revs[-3]:
        sell_triggers.append("Sales have fallen two years in a row.")
    exits = list(LT_EXITS)
    if flags:
        return _result("avoid", flags + warnings, 85.0, exits=exits, flags=flags, warnings=warnings, notes=notes, sell_triggers=sell_triggers, quality=None, fair_value=None,
                       _internal={"quality": None})
    if kind in NOT_ASSESSED:
        return _result("not_assessable", [NOT_ASSESSED[kind]], None, exits=exits, flags=[], warnings=warnings,
                       notes=notes, sell_triggers=sell_triggers, quality=None, fair_value=None, _internal={"quality": None})
    # data gate: every needed figure in every one of the five years
    need = ("revenue", "pat", "equity") + (("assets",) if lender else ("cfo", "debt", "cash"))
    missing = [] if len(years) < cfg.years else [k for k in need if any(r[k] is None for r in years)]
    stale = last is None or (as_of - last["period_end"]).days > cfg.max_annual_age_days
    if len(years) < cfg.years or missing or stale:
        why = (["The latest annual results are more than 15 months old."] if stale and last is not None else []) + \
              ([f"Needs five years of annual results; {len(years)} stored."] if len(years) < cfg.years else []) + \
              ([f"Missing in the stored years: {', '.join(sorted(set(missing)))}."] if missing else [])
        return _result("not_assessable", why or ["No annual results are stored."], None, exits=exits, flags=[], warnings=warnings, notes=notes, sell_triggers=sell_triggers,
                       quality=None, fair_value=None, _internal={"quality": None})
    m = quality_metrics(years, kind)
    qs = quality_score(m, kind, peers)
    q = qs["score"]
    if q is None or qs["measured_share"] < cfg.min_quality_weight:
        return _result("not_assessable", ["Too few of the business quality measures could be worked out from the stored results."], None, exits=exits, flags=[],
                       warnings=warnings, notes=notes, sell_triggers=sell_triggers, quality=None, fair_value=None, _internal={"quality": qs})
    if q < cfg.sell_quality:
        sell_triggers.append("Business quality is below the level worth holding.")
    fv = fair_value(years, kind, price, shares, cfg)
    if fv["status"] == "available" and price is not None and price > fv["bull"]:
        sell_triggers.append("The price is above the top of the fair value range.")
    qband = quality_band(q)
    why: list[str] = []
    levels = None
    value_score = None
    if fv["status"] == "available" and price is not None:
        value_score = _clamp(50.0 + (1.0 - price / fv["base"]) * 166.0)
    strength = 0.6 * q + 0.4 * (value_score if value_score is not None else 50.0)
    completeness = qs["measured_share"] * (1.0 if value_score is not None else 0.8) * (0.9 if notes else 1.0)
    conf = 50.0 + (strength - 50.0) * completeness
    fv_out = None if fv["status"] != "available" else {k: _px(fv[k]) for k in ("bear", "base", "bull", "buy_below")} | {
        "method": fv["method"], "implied_growth_pct": fv["implied_growth_pct"], "assumptions": fv.get("assumptions"),
        "sensitivity": [{**s, "value_per_share": _px(s["value_per_share"])} for s in fv.get("sensitivity", [])]}
    if q < cfg.watch_quality:
        return _result("avoid", [f"Business quality is {qband.lower()} for its industry." if qs["basis"] != "anchors" else f"Business quality is {qband.lower()}."] + warnings,
                       100.0 - conf, exits=exits, flags=[], warnings=warnings, notes=notes, sell_triggers=sell_triggers, quality=qband, fair_value=fv_out,
                       _internal={"quality": qs, "metrics": m})
    qline = f"Business quality is {qband.lower()}" + (" for its industry." if qs["basis"] != "anchors" else ".")
    if fv["status"] != "available":
        decision, label = "watch", None
        why = [qline, fv["reason"]]
    elif warnings:
        decision, label = "watch", None
        why = [qline] + warnings
    elif q >= cfg.strong_buy_quality and price <= fv["bear"]:
        decision, label = "buy_now", "Strong buy"
        why = [qline, "The price is below even the cautious fair value."]
    elif q >= cfg.buy_quality and price <= fv["buy_below"]:
        decision, label = "buy_now", "Buy"
        why = [qline, "The price is comfortably below the fair value."]
    elif q >= cfg.buy_quality:
        decision, label = "buy_on_trigger", "Wait for price"
        why = [qline, f"Worth buying below ₹{fv['buy_below']:,.2f}; the price is above that today."]
    else:
        decision, label = "watch", None
        why = [qline, "Not strong enough to buy at any price yet; keep it on the watchlist."]
    if decision in BUY:
        entry = min(price, fv["buy_below"])
        low = entry * 0.95 if decision == "buy_on_trigger" else min(entry, fv["buy_below"]) * 0.9
        stop = entry * 0.75
        levels = {"status": "available", "engine": VERSION, "planned_entry": _px(entry), "entry_zone": {"low": _px(low), "high": _px(entry)}, "stop": _px(stop),
                  "entry_status": "ENTER_NOW" if decision == "buy_now" else "WAIT_FOR_ENTRY",
                  "stop_note": "A fall this deep means re-check the business; it is a review point, not an automatic sell.",
                  "targets": [{"label": "Fair value", "price": _px(fv["base"])}, {"label": "Upper fair value", "price": _px(fv["bull"])}], "reference_close": _px(price)}
        if fv["base"] <= entry:
            levels = None
    return _result(decision, why, conf, label=label, levels=levels, exits=exits, flags=[], warnings=warnings, notes=notes, sell_triggers=sell_triggers, quality=qband,
                   fair_value=fv_out, _internal={"quality": qs, "metrics": m})


# ---------------------------------------------------------------- price helpers

def _sma(s: Any, n: int) -> Any:
    return s.rolling(n).mean()


def _atr(df: Any, n: int = 14) -> float | None:
    import pandas as pd
    if len(df) < n + 1:
        return None
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    v = float(tr.rolling(n).mean().iloc[-1])
    return v if math.isfinite(v) and v > 0 else None


def weekly(daily: Any) -> Any:
    return daily.resample("W-FRI").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna(subset=["close"])


def quarterly_growth(quarters: list[dict[str, Any]], as_of: date | None = None, cfg: "V5Config | None" = None) -> dict[str, Any]:
    """Year-on-year change for each of the latest four consecutive quarters on the latest quarter's statement basis, each against the same quarter a
    year earlier on that basis. Revenue and profit are counted separately, and only where both quarters have the figure: a missing figure is an unknown
    comparison, never a fall. Nothing is compared when the basis is unknown, the four quarters are not consecutive, or the latest is out of date."""
    cfg = cfg or CFG
    none = {"comparisons": 0, "revenue_comparisons": 0, "profit_comparisons": 0, "revenue_up": 0, "profit_up": 0}
    basis = quarters[-1].get("basis") if quarters else None
    if basis is None:                                   # the basis of the latest quarter is not known: no like-for-like comparison can be made
        return none
    same = sorted({q["period_end"]: q for q in quarters if q.get("basis") == basis}.values(), key=lambda q: q["period_end"])
    last4 = same[-4:]
    if len(last4) < 4 or any(not 60 <= (b["period_end"] - a["period_end"]).days <= 120 for a, b in zip(last4, last4[1:])):
        return none
    if as_of is not None and (as_of - last4[-1]["period_end"]).days > cfg.max_quarter_age_days:
        return none
    rev_c = pat_c = rev_up = pat_up = 0
    for q in last4:
        prev = next((p for p in same if 350 <= (q["period_end"] - p["period_end"]).days <= 380), None)
        if prev is None:
            continue
        if q["revenue"] is not None and prev["revenue"] is not None:
            rev_c += 1
            rev_up += q["revenue"] > prev["revenue"]
        if q["pat"] is not None and prev["pat"] is not None:
            pat_c += 1
            pat_up += q["pat"] > prev["pat"]
    return {"comparisons": min(rev_c, pat_c), "revenue_comparisons": rev_c, "profit_comparisons": pat_c, "revenue_up": rev_up, "profit_up": pat_up}


def _quarter_end(d: date) -> date:
    """The latest calendar quarter end on or before d."""
    if (d.month, d.day) in ((3, 31), (6, 30), (9, 30), (12, 31)):
        return d
    m = ((d.month - 1) // 3) * 3
    return date(d.year - 1, 12, 31) if m == 0 else date(d.year, m, 30 if m in (6, 9) else 31)


def _next_quarter_end(q: date) -> date:
    return {3: date(q.year, 6, 30), 6: date(q.year, 9, 30), 9: date(q.year, 12, 31), 12: date(q.year + 1, 3, 31)}[q.month]


def results_risk(quarters: list[dict[str, Any]], as_of: date | None, hold_days: int, results_in_sessions: int | None, window_sessions: int,
                 filings_matched: bool) -> str | None:
    """Why results may fall inside a trade started now, or None when they can be ruled out. Listed companies must publish quarterly results within
    45 days of the quarter's end (60 for the March quarter) and announce the board meeting at least five days ahead, so: an announced meeting inside
    the window, results for the last quarter not out yet, the next results expected inside the hold (judged by when the company reported the same
    quarter a year earlier), or filings that are not provably matched to the stock (an announcement could be missed) all count as a risk."""
    if results_in_sessions is not None and results_in_sessions <= window_sessions:
        return "Results are due within the holding period; wait until they are out."
    if as_of is None or not quarters:
        return "Quarterly results are not stored, so the next results date could not be checked."
    if not filings_matched:
        return "This stock's exchange filings are not all matched to it, so an announced results date cannot be ruled out."
    q = _quarter_end(as_of)
    verified = [r for r in quarters if r.get("filed_on_verified") and r.get("basis") in ("standalone", "consolidated")
                and r.get("period_end") is not None and r["period_end"] <= q and r.get("filed_on") is not None and r["filed_on"] <= as_of]
    if not verified:
        return "No verified official results filing date is stored, so pending results cannot be ruled out."
    if max(r["period_end"] for r in verified) < q:
        due = q + timedelta(days=60 if q.month == 3 else 45)
        return f"Results for the quarter ended {q.strftime('%d %b %Y')} are not out yet (due by {due.strftime('%d %b %Y')}); wait until they are."
    nq = _next_quarter_end(q)
    latest_basis = max(verified, key=lambda r: r["period_end"])["basis"]
    year_ago = next((r for r in verified if r["basis"] == latest_basis and abs((nq - r["period_end"]).days - 365) <= 10), None)
    if year_ago is not None:
        expected = nq + (year_ago["filed_on"] - year_ago["period_end"])
        if expected - timedelta(days=7) <= as_of + timedelta(days=hold_days):
            return f"Results are expected around {expected.strftime('%d %b %Y')}, going by when it reported a year earlier; that is inside the holding period."
    return None


def _levels(entry: float, stop: float, rr: float, rr2: float, low: float, high: float, price: float, trigger: str | None = None) -> dict[str, Any]:
    r = entry - stop
    out = {"status": "available", "engine": VERSION, "planned_entry": _px(entry), "entry_zone": {"low": _px(low), "high": _px(high)}, "stop": _px(stop),
           "targets": [{"label": "Target 1", "price": _px(entry + rr * r)}, {"label": "Target 2", "price": _px(entry + rr2 * r)}], "reference_close": _px(price)}
    out["entry_status"] = "BUY_STOP" if trigger else "ENTER_NOW"     # a trigger fills only when the price trades up through the entry; otherwise at the next open
    if trigger:
        out["trigger"] = trigger
    return out


def _odds(frame: Any, levels: dict[str, Any], horizon: str) -> tuple[bool | None, dict[str, Any] | None]:
    """Does this stock's own history favour these levels? (target before stop, weighted by reward and risk). None = too little history."""
    try:
        from app.services.call_tracker import timing_for_levels
        from app.services.stock_verdict import favourable_odds
        t = timing_for_levels(frame, levels, horizon)
        return (None, None) if t is None else (favourable_odds({**levels, "timing": t}), t)
    except Exception as exc:  # noqa: BLE001 - an estimate is never worth a failed verdict
        logger.warning("engine_v5_odds_failed error_class=%s", type(exc).__name__)
        return None, None


def _checks_confidence(checks: dict[str, tuple[bool | None, float]]) -> float:
    """Share of the weighted checks that pass, pulled toward 50 by the share that could not be checked."""
    known = {k: (ok, w) for k, (ok, w) in checks.items() if ok is not None}
    total = sum(w for _, w in checks.values())
    if not known or not total:
        return 50.0
    kw = sum(w for _, w in known.values())
    raw = sum(w for ok, w in known.values() if ok) / kw * 100.0
    return 50.0 + (raw - 50.0) * (kw / total)


# ---------------------------------------------------------------- positional

POS_EXITS = ["Exit after 26 weeks if neither the target nor the stop has been reached.",
             "At the first target, book half and move the stop to the entry price.",
             "Trail the rest under the 10-week average; exit on a weekly close below the 30-week average."]


def _as_of(daily: Any, as_of: date | None) -> date | None:
    if as_of is not None:
        return as_of
    try:
        return daily.index[-1].date()
    except Exception:  # noqa: BLE001 - a frame without dates gives no date
        return None


def positional(daily: Any, *, rs_pct: float | None, bench: Any = None, quarters: list[dict[str, Any]], long_term_decision: str | None, results_in_sessions: int | None,
               held: bool = False, event_feed_stale: bool = False, filings_matched: bool = False, as_of: date | None = None, cfg: V5Config = CFG) -> dict[str, Any]:
    if daily is None or len(daily) < 200:
        return _result("not_assessable", ["Needs about 40 weeks of daily prices."], None, exits=POS_EXITS)
    w = weekly(daily)
    if len(w) < 40:
        return _result("not_assessable", ["Needs about 40 weeks of weekly prices."], None, exits=POS_EXITS)
    close = float(daily["close"].iloc[-1])
    sma30, sma10 = _sma(w["close"], 30), _sma(w["close"], 10)
    s30, s30_prev, s10, s10_prev = float(sma30.iloc[-1]), float(sma30.iloc[-5]), float(sma10.iloc[-1]), float(sma10.iloc[-4])
    trend_ok = close > s30 and s30 > s30_prev
    broken = close < s30 and s30 < s30_prev
    # relative strength must be the stock's rank in the universe; beating the index alone is not the same test, so no rank means no positional buy
    rs_ok = None if rs_pct is None else rs_pct >= cfg.pos_rs_pct
    as_of = _as_of(daily, as_of)
    qg = quarterly_growth(quarters, as_of, cfg)
    biz_ok = None if qg["revenue_comparisons"] < 4 or qg["profit_comparisons"] < 4 else (qg["revenue_up"] >= 3 and qg["profit_up"] >= 3)
    lt_bad = long_term_decision in ("avoid",)
    base = w.iloc[-(cfg.pos_base_weeks + 1):-1]
    base_high, base_low = float(base["high"].max()), float(base["low"].min())
    tight = (base_high - base_low) / base_high <= cfg.pos_base_max_range
    recent_low = float(w["low"].iloc[-3:].min()) * 0.995
    setup, levels = None, None
    if tight and base_high < close <= base_high * 1.05:
        setup, entry = "breakout", close
        levels = _levels(entry, recent_low, cfg.pos_rr, 4.0, base_high, close, close)
    elif tight and base_high * 0.97 <= close <= base_high:
        setup, entry = "near_breakout", base_high * 1.002
        levels = _levels(entry, recent_low, cfg.pos_rr, 4.0, base_high, base_high * 1.01, close, trigger="a weekly close above the base high")
    elif s10 > s10_prev and float(w["low"].iloc[-2:].min()) <= s10 * 1.02 and s10 < close <= s10 * 1.05:
        setup, entry = "pullback", close
        stop = min(float(w["low"].iloc[-2:].min()), s10) * 0.98
        levels = _levels(entry, stop, cfg.pos_rr, 4.0, s10, close, close)
    stop_ok = None
    if levels is not None:
        e, s = float(levels["planned_entry"]), float(levels["stop"])
        stop_ok = s < e and (e - s) / e <= cfg.pos_stop_max
    odds_ok, timing = (None, None)
    if levels is not None and stop_ok:
        odds_ok, timing = _odds(daily, levels, "positional")
        if timing:
            levels["timing"] = timing
    checks = {"trend": (trend_ok, 25.0), "strength": (rs_ok, 20.0), "business": (biz_ok, 20.0), "setup": (setup is not None and bool(stop_ok), 15.0), "odds": (odds_ok, 20.0)}
    conf = _checks_confidence(checks)
    notes: list[str] = []
    if biz_ok is None:
        notes.append("Sales and profit for the latest four quarters and the same quarters a year earlier are not all stored, so growth could not be checked.")
    held_exit = held and broken
    if lt_bad:
        return _result("review_exit" if held else "avoid", ["The long-term check found a red flag or weak business, so no positional entry."], 100.0 - conf, exits=POS_EXITS, notes=notes)
    if held_exit:
        return _result("review_exit", ["The price is below a falling 30-week average: the positional trend has broken."], 100.0 - conf, exits=POS_EXITS, notes=notes)
    if broken:
        return _result("avoid", ["The price is below a falling 30-week average."], 100.0 - conf, exits=POS_EXITS, notes=notes)
    why: list[str] = []
    if not trend_ok:
        why.append("The long-term trend is not rising yet.")
    if rs_ok is False:
        why.append("The stock is not among the stronger performers of the last six months.")
    if biz_ok is False:
        why.append("Sales and profit have not grown in most of the last four quarters.")
    if setup is None:
        why.append("No base breakout or pullback to the 10-week average right now.")
    elif not stop_ok:
        why.append("The stop would be too far below the entry for a sensible position.")
    if odds_ok is False:
        why.append("This stock's own history does not favour these levels.")
    elif odds_ok is None and setup is not None and stop_ok:
        why.append("Too little history to check whether these levels have worked for this stock.")
    if rs_ok is None:
        why.append("The stock's relative strength rank is not available today, so strength could not be checked.")
    if why or biz_ok is None:
        return _result("watch", why or ["Sales and profit growth could not be checked."], conf, exits=POS_EXITS, notes=notes)
    risk = results_risk(quarters, as_of, 14, results_in_sessions, cfg.pos_results_sessions, filings_matched)
    if risk:
        return _result("watch", [risk], conf, exits=POS_EXITS, notes=notes)
    if event_feed_stale:
        return _result("watch", ["The results calendar has not updated recently, so a results date cannot be ruled out."], conf, exits=POS_EXITS, notes=notes)
    good = {"breakout": "The price has broken out of a tight base.", "near_breakout": "A tight base is forming; buy only on a weekly close above it.",
            "pullback": "The price has pulled back to a rising 10-week average and held."}[setup]
    decision = "buy_on_trigger" if setup == "near_breakout" else "buy_now"
    return _result(decision, [good, "The trend is rising and the business is growing."], conf, levels=levels, exits=POS_EXITS, notes=notes)


# ---------------------------------------------------------------- swing

SWING_EXITS = ["Exit after 15 sessions if neither the target nor the stop has been reached.", "Exit at the target; do not hold a swing trade through results."]


def swing(daily: Any, *, bench: Any, long_term_decision: str | None, results_in_sessions: int | None, event_feed_stale: bool = False, held: bool = False,
          quarters: list[dict[str, Any]] | None = None, filings_matched: bool = False, as_of: date | None = None, cfg: V5Config = CFG) -> dict[str, Any]:
    if daily is None or len(daily) < 60:
        return _result("not_assessable", ["Needs about three months of daily prices."], None, exits=SWING_EXITS)
    c, h, low, v = daily["close"], daily["high"], daily["low"], daily["volume"]
    close = float(c.iloc[-1])
    value_cr = float(median((c.iloc[-20:] * v.iloc[-20:]).tolist())) / 1e7
    liquid = value_cr >= cfg.swing_min_value_cr
    sma50, sma20 = _sma(c, 50), _sma(c, 20)
    s50, s50_prev, s20 = float(sma50.iloc[-1]), float(sma50.iloc[-11]), float(sma20.iloc[-1])
    trend_ok = close > s50 and s50 > s50_prev
    market_ok = None
    if bench is not None and len(bench) >= 200:
        b = bench.loc[:daily.index[-1]]
        if len(b) >= 200:
            market_ok = float(b.iloc[-1]) > float(b.iloc[-200:].mean())
    atr = _atr(daily)
    prior_high = float(h.iloc[-21:-1].max())
    vol_med = float(median(v.iloc[-21:-1].tolist()))
    recent_low = float(low.iloc[-3:].min()) * 0.995
    setup, levels = None, None
    if close > prior_high and vol_med > 0 and float(v.iloc[-1]) >= cfg.swing_volume_mult * vol_med:
        setup = "breakout"
        levels = _levels(close, recent_low, cfg.swing_rr, 3.0, prior_high, close, close)
    elif float(low.iloc[-3:].min()) <= s20 * 1.01 and close > s20 and close >= float(daily["open"].iloc[-1]):
        setup = "pullback"
        levels = _levels(close, min(recent_low, s20 * 0.99), cfg.swing_rr, 3.0, s20, close, close)
    elif prior_high * 0.98 <= close <= prior_high:
        setup = "near_breakout"
        entry = prior_high * 1.002
        levels = _levels(entry, recent_low, cfg.swing_rr, 3.0, prior_high, prior_high * 1.01, close, trigger="a close above the 20-day high on strong volume")
    stop_ok = None
    if levels is not None and atr:
        e, s = float(levels["planned_entry"]), float(levels["stop"])
        stop_ok = s < e and (e - s) <= cfg.swing_stop_atr * atr
    odds_ok, timing = None, None
    if levels is not None and stop_ok:
        odds_ok, timing = _odds(daily, levels, "swing")
        if timing:
            levels["timing"] = timing
    checks = {"liquidity": (liquid, 10.0), "trend": (trend_ok, 25.0), "market": (market_ok, 15.0), "setup": (setup is not None and bool(stop_ok), 20.0), "odds": (odds_ok, 30.0)}
    conf = _checks_confidence(checks)
    notes = [] if market_ok is not None else ["The index history is too short to check the market's trend."]
    if not liquid:
        return _result("avoid", ["Too little trading to enter and exit a swing trade cleanly."], 100.0 - conf, exits=SWING_EXITS, notes=notes)
    if long_term_decision == "avoid":
        return _result("review_exit" if held else "avoid", ["The long-term check found a red flag or weak business, so no swing entry."], 100.0 - conf, exits=SWING_EXITS, notes=notes)
    why: list[str] = []
    if not trend_ok:
        why.append("The price is not above a rising 50-day average.")
    if market_ok is False:
        why.append("The market is below its 200-day average, so swing entries are paused.")
    elif market_ok is None:
        why.append("The market's trend could not be checked, so swing entries are paused.")
    if setup is None:
        why.append("No pullback to the 20-day average or breakout on volume right now.")
    elif not stop_ok:
        why.append("The stop would be too far for a swing trade.")
    if odds_ok is False:
        why.append("This stock's own history does not favour these levels.")
    elif odds_ok is None and setup is not None and stop_ok:
        why.append("Too little history to check whether these levels have worked for this stock.")
    if why:
        return _result("watch", why, conf, exits=SWING_EXITS, notes=notes)
    risk = results_risk(quarters or [], _as_of(daily, as_of), 21, results_in_sessions, cfg.swing_results_sessions, filings_matched)
    if risk:
        return _result("watch", [risk], conf, exits=SWING_EXITS, notes=notes)
    if event_feed_stale:
        return _result("watch", ["The results calendar has not updated recently, so a results date cannot be ruled out."], conf, exits=SWING_EXITS, notes=notes)
    good = {"breakout": "The price broke above its 20-day high on strong volume.", "pullback": "The price pulled back to a rising 20-day average and held.",
            "near_breakout": "The price is just under its 20-day high; buy only on a close above it with strong volume."}[setup]
    return _result("buy_on_trigger" if setup == "near_breakout" else "buy_now", [good, "The trend and the market are both supportive."], conf, levels=levels, exits=SWING_EXITS, notes=notes)


# ---------------------------------------------------------------- one stock

def headline(horizons: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if not horizons:
        return None
    h = min(horizons, key=lambda k: (_ORDER.index(horizons[k]["decision"]), -(horizons[k].get("confidence") or 0)))
    return {"horizon": h, **{k: horizons[h].get(k) for k in ("decision", "label", "confidence", "band")}}


def assess(*, annual: list[dict[str, Any]], quarters: list[dict[str, Any]], kind: str, daily: Any, bench: Any, as_of: date, shares: float | None,
           pledge_pct: float | None = None, pledge_history: Sequence[float] = (), governance_events: list[dict[str, Any]] | None = None,
           peers: list[dict[str, float | None]] | None = None, rs_pct: float | None = None, results_in_sessions: int | None = None,
           event_feed_stale: bool = False, held: bool = False, governance_since: date | None = None, pledge_note: str | None = None,
           governance_note: str | None = None, cfg: V5Config = CFG) -> dict[str, Any]:
    price = None if daily is None or len(daily) == 0 else float(daily["close"].iloc[-1])
    lt = long_term(annual, kind=kind, price=price, shares=shares, as_of=as_of, pledge_pct=pledge_pct, pledge_history=pledge_history,
                   governance_events=governance_events, peers=peers, governance_since=governance_since, pledge_note=pledge_note,
                   governance_note=governance_note, cfg=cfg)
    if held and lt["decision"] == "avoid":
        lt.update(decision="review_exit", label=LABELS["review_exit"])
    if held and lt.get("sell_triggers") and lt["decision"] not in ("not_assessable",):
        lt.update(decision="review_exit", label=LABELS["review_exit"], why=(lt.get("sell_triggers") or [])[:2] + lt["why"][:2])
    lt_dec = "avoid" if lt.get("flags") or (lt["decision"] in ("avoid", "review_exit") and lt.get("quality") == "Weak") else lt["decision"]
    matched = governance_note is None and governance_events is not None       # the stock's exchange filings are provably matched to it
    pos = positional(daily, rs_pct=rs_pct, bench=bench, quarters=quarters, long_term_decision=lt_dec, results_in_sessions=results_in_sessions, held=held,
                     event_feed_stale=event_feed_stale, filings_matched=matched, as_of=as_of, cfg=cfg)
    sw = swing(daily, bench=bench, long_term_decision=lt_dec, results_in_sessions=results_in_sessions, event_feed_stale=event_feed_stale, held=held,
               quarters=quarters, filings_matched=matched, as_of=as_of, cfg=cfg)
    if kind in NOT_ASSESSED:
        reason = NOT_ASSESSED[kind]
        for horizon, current in (("positional", pos), ("swing", sw)):
            if current.get("decision") not in ("avoid", "review_exit"):
                (pos if horizon == "positional" else sw).update(
                    decision="not_assessable", label=LABELS["not_assessable"], confidence=None, band=None, levels=None,
                    why=[reason, "A dedicated assessment is required before this business type can receive a research call."],
                )
    elif kind == "lender":
        reason = "Banks and NBFCs remain watch-only until lender-specific asset-quality and capital metrics are available."
        for current in (pos, sw):
            if current.get("decision") in BUY:
                current.update(decision="watch", label=LABELS["watch"], confidence=min(current.get("confidence") or WATCH_MAX_CONFIDENCE, WATCH_MAX_CONFIDENCE),
                               band=band(min(current.get("confidence") or WATCH_MAX_CONFIDENCE, WATCH_MAX_CONFIDENCE)), levels=None,
                               why=[reason, *(current.get("why") or [])[:2]])
    hz = {"swing": sw, "positional": pos, "long_term": lt}
    return {"version": VERSION, "as_of": as_of.isoformat(), "horizons": hz, "headline": headline(hz)}


# ---------------------------------------------------------------- stored data

_PEER_CACHE: dict[tuple[str, date], list[dict[str, float | None]]] = {}


def _industry_peers(db: Any, industry: str | None, kind: str, exclude: Any, today: date, cfg: V5Config = CFG) -> list[dict[str, float | None]]:
    """Quality measures of the other stocks in the same industry (same provider text), cached for the day."""
    if not industry:
        return []
    key = (industry.casefold(), today)
    if key not in _PEER_CACHE:
        from sqlalchemy import func, select

        from app.models import InstrumentFundamental, ValuationProviderInput
        ids = list(db.scalars(select(ValuationProviderInput.instrument_id).where(ValuationProviderInput.metric == "industry",
                                                                                 func.lower(ValuationProviderInput.text_value) == industry.casefold()).distinct().limit(400)))
        by: dict[Any, list[Any]] = {}
        for k in range(0, len(ids), 500):
            for r in db.scalars(select(InstrumentFundamental).where(InstrumentFundamental.instrument_id.in_(ids[k:k + 500]), InstrumentFundamental.period_type == "annual")):
                by.setdefault(r.instrument_id, []).append(r)
        out = []
        for iid, rows in by.items():
            yrs = last_years(annual_rows(rows), cfg.years)
            if len(yrs) >= cfg.years and (today - yrs[-1]["period_end"]).days <= cfg.max_annual_age_days:     # five-year peers only, like the stock itself
                out.append({"_id": iid, **quality_metrics(yrs, kind)})
        if len(_PEER_CACHE) > 512:
            _PEER_CACHE.clear()
        _PEER_CACHE[key] = out
    return [p for p in _PEER_CACHE[key] if p.get("_id") != exclude]


def _results_in_sessions(db: Any, instrument_id: Any, today: date, window: int) -> int | None:
    """Trading sessions until the next results meeting named in a stored NSE filing, if within the window; None if none found."""
    from datetime import datetime, time, timezone

    from sqlalchemy import select

    from app.models import NewsItem
    from app.services.gates_v2 import parse_event_dates, sessions_between
    since = datetime.combine(today - timedelta(days=60), time.min, tzinfo=timezone.utc)
    best = None
    for it in db.scalars(select(NewsItem).where(NewsItem.instrument_id == instrument_id, NewsItem.source == "nse", NewsItem.published_at >= since)):
        for kind, d in parse_event_dates(it.headline, it.category):
            if kind == "results" and d >= today:
                n = sessions_between(today, d)
                if n <= window and (best is None or n < best):
                    best = n
    return best


_AUDITOR_RESIGNED = re.compile(r"resignation of (the )?(statutory |joint statutory )?auditors?|auditors?('s)? resignation|auditors? (has |have )?resigned", re.I)
_REG_ORDER = re.compile(r"orders? passed|action\(s\) (taken|initiated)|adjudication order|final order|interim order|penalty|debar|restrain|prohibit|impound", re.I)

def governance_events_from(items: Iterable[tuple[str, str | None, date]]) -> list[dict[str, Any]]:
    """Auditor resignations and regulator orders from NSE announcements [(headline, category, date)]. An order is material only when SEBI passed it (not a show cause
    notice); other regulators' orders (tax, GST and the like) are warnings."""
    out = []
    for headline, category, on in items:
        text = f"{headline or ''} {category or ''}"
        if _AUDITOR_RESIGNED.search(text):
            out.append({"kind": "auditor_resignation", "on": on})
        elif _REG_ORDER.search(text):
            low = text.casefold()
            material = ("sebi" in low or "securities and exchange board" in low) and "show cause" not in low
            out.append({"kind": "regulatory_order", "on": on, "material": material})
    return out


def pledge_state(snaps: Sequence[Any], today: date, cfg: V5Config = CFG) -> tuple[float | None, list[float], str | None]:
    """The pledge as of the latest filing that reports it, and the history of known pledges, oldest first.
    Only shareholding-pattern filings report a pledge (other sources store it as unknown), so those are the ones read. The latest such filing decides:
    a blank pledge there, or a filing older than the freshness limit, is unknown (None) with the reason, even if an older filing had a figure.
    A filing with no promoter holding at all means nothing can be pledged (0)."""
    filings = sorted((s for s in snaps if getattr(s, "source", None) != "dhan"), key=lambda s: (getattr(s, "quarter_end", None) or s.captured_on, s.captured_on))
    if not filings:
        return None, [], "Promoter pledge data is not stored for this stock, so the pledge could not be checked."

    def known(s: Any) -> float | None:
        if s.pledged_pct_of_promoter is not None:
            return float(s.pledged_pct_of_promoter)
        if s.promoter_pct is not None and float(s.promoter_pct) == 0.0:
            return 0.0
        return None

    history = [v for v in (known(s) for s in filings) if v is not None]
    latest = filings[-1]
    as_of = getattr(latest, "quarter_end", None) or latest.captured_on
    if (today - as_of).days > cfg.pledge_max_age_days:
        return None, history, f"The latest promoter pledge figure stored is from {as_of.strftime('%d %b %Y')}, too old to rely on."
    now = known(latest)
    if now is None:
        return None, history, "The latest shareholding filing does not state the promoter pledge, so the pledge could not be checked."
    return now, history, None


def _governance(db: Any, instrument: Any, today: date, cfg: V5Config = CFG) -> tuple[list[dict[str, Any]] | None, date | None, str | None]:
    """Governance events from this stock's stored NSE announcements, the date from which the check is complete, and why it is not (None, None, reason).
    The announcements feed lists every company, so the period covered is the unbroken run of fetched feed windows up to today (a failed window breaks
    it). Within that period the stock's filings must be provably matched to it: its ISIN must be known (filings are matched by ISIN, so a renamed
    company keeps its history), it must have filings linked to it, and no unmatched filing may carry its ISIN or, lacking an ISIN, its symbol."""
    from datetime import datetime, time, timezone

    from sqlalchemy import func, select

    from app.models import NewsItem
    from app.services.isin_links import issuer_key, unresolved
    from app.services.nse_coverage import ANNOUNCEMENTS, covered_since
    since = covered_since(db, ANNOUNCEMENTS, today)
    if since is None:
        return None, None, "Auditor and regulator filings are not stored for a continuous recent period, so governance could not be checked."
    key = issuer_key(getattr(instrument, "isin", None))
    if key is None:
        return None, None, "This stock's ISIN is not stored yet, so its exchange filings cannot be confirmed as matched to it and governance could not be checked."
    lo = datetime.combine(since, time.min, tzinfo=timezone.utc)
    linked = db.scalar(select(func.count()).select_from(NewsItem).where(NewsItem.instrument_id == instrument.id, NewsItem.source == "nse", NewsItem.published_at >= lo))
    if not linked:
        return None, None, "No exchange filings are matched to this stock, so its governance could not be checked."
    # Query the shared database on every assessment: process-local caches can hide new unresolved
    # filings and ISIN links from this worker and are never coherent across multiple workers.
    keys, symbols = unresolved(db, lo)
    if key in keys or (getattr(instrument, "symbol", "") or "").strip().upper() in symbols:
        return None, None, "Some exchange filings that may belong to this stock could not be matched to it, so its governance could not be fully checked."
    start = datetime.combine(max(since, today - timedelta(days=365 * cfg.governance_years)), time.min, tzinfo=timezone.utc)
    rows = db.execute(select(NewsItem.headline, NewsItem.category, NewsItem.published_at).where(
        NewsItem.instrument_id == instrument.id, NewsItem.source == "nse", NewsItem.published_at >= start)).all()
    return governance_events_from((h, c, p.date()) for h, c, p in rows), since, None


def build_section(db: Any, instrument: Any, sections: dict[str, Any], frame: Any, bench: Any, today: date) -> dict[str, Any]:
    """V5 for one stock from stored data and the brief's other sections (only the sector text, the factor rank's relative strength and the event feed
    freshness are read from them; no V1-V4 score or verdict)."""
    from sqlalchemy import select

    from app.models import InstrumentFundamental, ValuationProviderInput
    from app.models.fundamental_snapshots import ShareholdingSnapshot
    from app.services.research_pipeline import is_lender
    rows = list(db.scalars(select(InstrumentFundamental).where(InstrumentFundamental.instrument_id == instrument.id)))
    annual, quarters = annual_rows(rows), quarterly_rows(rows)
    val: dict[str, Any] = {}
    for m in db.scalars(select(ValuationProviderInput).where(ValuationProviderInput.instrument_id == instrument.id)):
        if m.provider == "dhan" or m.metric not in val:
            val[m.metric] = m.text_value if m.metric in ("sector", "industry") else (float(m.value) if m.value is not None else None)
    snap_vals = ((sections.get("fundamentals") or {}).get("snapshot") or {}).get("values") or {}
    sector_text = " ".join(str(x) for x in (val.get("sector"), val.get("industry"), (snap_vals.get("sector") or {}).get("value"), (snap_vals.get("industry") or {}).get("value")) if x)
    kind = entity_kind(sector_text, is_lender(sector_text), getattr(instrument, "display_name", "") or "")
    industry = val.get("industry") or (snap_vals.get("industry") or {}).get("value")
    price = None if frame is None or len(frame) == 0 else float(frame["close"].iloc[-1])
    shares = next((r["shares"] for r in reversed(annual) if r["shares"]), None)
    mcap = val.get("market_cap") or _f(snap_vals.get("market_cap"))
    if price and mcap:
        implied = mcap / price
        if shares is None or abs(implied - shares) / implied > 0.3:
            shares = implied                    # the current share count from market value; a stored count far from it is out of date or in other units
    snaps = list(db.scalars(select(ShareholdingSnapshot).where(ShareholdingSnapshot.instrument_id == instrument.id).order_by(ShareholdingSnapshot.captured_on)))
    pledge_now, pledges, pledge_note = pledge_state(snaps, today)
    rs = None
    fr = ((sections.get("factor_rank") or {}).get("horizons") or {}).get("positional") or {}
    for g in fr.get("groups") or []:
        if g.get("key") == "relative_strength" and g.get("percentile") is not None:
            rs = float(g["percentile"])
    feed = (sections.get("gates_v2") or {}).get("event_feed") or {}
    gov, gov_since, gov_note = _governance(db, instrument, today)
    return assess(annual=annual, quarters=quarters, kind=kind, daily=frame, bench=bench, as_of=today, shares=shares,
                  pledge_pct=pledge_now, pledge_history=pledges[-4:], pledge_note=pledge_note, governance_events=gov, governance_since=gov_since,
                  governance_note=gov_note, peers=_industry_peers(db, industry, kind, instrument.id, today), rs_pct=rs,
                  results_in_sessions=_results_in_sessions(db, instrument.id, today, max(CFG.pos_results_sessions, CFG.swing_results_sessions)), event_feed_stale=bool(feed.get("stale")))


def public(section: dict[str, Any] | None) -> dict[str, Any] | None:
    """What leaves the server: verdicts, confidence, levels, reasons, exits, fair value range and quality band; no internal scores or thresholds."""
    if not isinstance(section, dict):
        return section
    from app.services.call_tracker import strip_odds
    out = {k: v for k, v in section.items() if k != "horizons"}
    out["horizons"] = {h: strip_odds({k: v for k, v in (hv or {}).items() if not k.startswith("_")}) for h, hv in (section.get("horizons") or {}).items()}
    return out
