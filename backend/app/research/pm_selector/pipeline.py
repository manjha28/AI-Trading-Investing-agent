"""PM Selector: implements docs/pm-selector-methodology.md. Research only, not imported by the app.

Operates on plain pandas DataFrames (instruments, annual+quarterly fundamentals, snapshots,
liquidity), not a live DB session, because local Postgres is unreachable in this environment -
the dataframes are built from a one-off read-only pull of the production VM's Postgres (see
run_today.py). A later integration could swap the loaders for real queries without touching the
scoring logic below.

HONESTY NOTE on what could and could not be built, checked against the real stored schema
(instrument_fundamentals has no working-capital split, no retained-earnings split, no
receivables/SG&A/gross-margin breakdown, and extra_metrics' observed keys across the whole table
are only: profit_before_tax, interest_expense, total_income, other_income, operating_profit, ebit,
fixed_assets, cash, cfo_6m, depreciation (13 rows only), conflicts. No promoter/pledge/shareholding
or auditor field exists anywhere):
  - The calibrated Altman Z-Score needs working capital and retained earnings, which are not
    stored. DISTRESS_PROXY below is a simplified two-ratio stand-in (EBIT/Assets, Equity/Liabilities)
    and is explicitly NOT the Altman Z-Score - do not compare it to published Z-Score thresholds.
  - The calibrated Beneish M-Score needs 8 variables; only the accruals ratio (TATA) and a
    sales-growth check are computable here. ACCRUAL_FLAG below is a standalone accruals screen
    (a real, standalone red flag in its own right), explicitly NOT the Beneish M-Score.
  - Promoter pledge and auditor flags: zero coverage in the stored schema. Both are marked
    UNSCREENED for every instrument, universe-wide, per the methodology doc's own rule that a
    missing check must never be silently treated as a pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

DISCOUNT_RATE = 0.12          # assumed cost of equity for the reverse-DCF sleeve (documented hypothesis, not calibrated)
ASSUMED_TAX_RATE = 0.25
HYPOTHETICAL_TICKET_RS = 1_000_000.0   # a PM "can I build this position" reference size (documented hypothesis)
MAX_ADTV_PARTICIPATION = 0.05           # never plan to be more than 5% of a day's traded value
SECTOR_CAP_CORE = 3                     # at most this many "core candidate" slots per sector


@dataclass
class VetoResult:
    dilution_flag: bool | None = None          # None = unscreened
    fcf_quality_flag: bool | None = None
    accrual_flag: bool | None = None            # standalone accruals screen, NOT Beneish M-Score
    distress_proxy_flag: bool | None = None     # simplified 2-ratio stand-in, NOT Altman Z-Score
    promoter_trend_flag: bool | None = None     # None = unscreened. NOT pledge%: no pledge/encumbrance endpoint was
                                                 # found working (see nse_disclosures.py docstring); this is "promoter
                                                 # +group holding fell >3pp" from NSE's real quarterly shareholding data.
    auditor_flag: bool | None = None            # None = unscreened. Real NSE corporate-announcements text match.
    reasons: list[str] = field(default_factory=list)

    @property
    def vetoed(self) -> bool:
        return bool(self.dilution_flag or self.fcf_quality_flag or self.accrual_flag or self.distress_proxy_flag
                    or self.promoter_trend_flag or self.auditor_flag)

    @property
    def unscreened_checks(self) -> list[str]:
        out = []
        for name, val in (("dilution", self.dilution_flag), ("fcf_quality", self.fcf_quality_flag),
                          ("accrual", self.accrual_flag), ("distress_proxy", self.distress_proxy_flag),
                          ("promoter_trend", self.promoter_trend_flag), ("auditor_flag", self.auditor_flag)):
            if val is None:
                out.append(name)
        return out


def _annual(fund: pd.DataFrame, iid: str) -> pd.DataFrame:
    sub = fund[(fund["instrument_id"] == iid) & (fund["period_type"] == "annual")].copy()
    return sub.sort_values("period_end")


def _quarterly(fund: pd.DataFrame, iid: str) -> pd.DataFrame:
    sub = fund[(fund["instrument_id"] == iid) & (fund["period_type"] == "quarterly")].copy()
    return sub.sort_values("period_end")


def veto_screen(fund: pd.DataFrame, iid: str, disclosure_entry: dict[str, Any] | None = None, symbol: str | None = None) -> VetoResult:
    ann = _annual(fund, iid)
    r = VetoResult()
    if disclosure_entry is not None or symbol is not None:
        try:
            from . import nse_disclosures as nd
        except ImportError:
            import nse_disclosures as nd
        r.promoter_trend_flag, pt_reason = nd.promoter_trend_flag(disclosure_entry, symbol)
        if pt_reason:
            r.reasons.append(pt_reason)
        r.auditor_flag, au_reason = nd.auditor_flag(disclosure_entry)
        if au_reason:
            r.reasons.append(au_reason)
    if len(ann) >= 3:
        last3 = ann.tail(3)
        so0, soN = last3["shares_outstanding"].iloc[0], last3["shares_outstanding"].iloc[-1]
        ni0, niN = last3["net_income"].iloc[0], last3["net_income"].iloc[-1]
        if pd.notna(so0) and pd.notna(soN) and so0 > 0:
            share_cagr = (soN / so0) ** (1 / 2) - 1
            ni_cagr = (niN / ni0) ** (1 / 2) - 1 if pd.notna(ni0) and pd.notna(niN) and ni0 > 0 and niN > 0 else None
            r.dilution_flag = bool(share_cagr > 0.08 and (ni_cagr is None or share_cagr > ni_cagr + 0.05))
            if r.dilution_flag:
                r.reasons.append(f"shares outstanding grew {share_cagr:.1%}/yr over 3y, materially ahead of earnings growth")
        pos_ni_neg_fcf = ((last3["net_income"] > 0) & (last3["free_cash_flow"] < 0)).sum()
        if last3["net_income"].notna().all() and last3["free_cash_flow"].notna().all():
            r.fcf_quality_flag = bool(pos_ni_neg_fcf >= 3)
            if r.fcf_quality_flag:
                r.reasons.append("positive accounting profit with negative free cash flow in all of the last 3 annual periods")
    if len(ann) >= 1:
        last = ann.iloc[-1]
        if pd.notna(last["net_income"]) and pd.notna(last["operating_cash_flow"]) and pd.notna(last["total_assets"]) and last["total_assets"] > 0:
            tata = (last["net_income"] - last["operating_cash_flow"]) / last["total_assets"]
            r.accrual_flag = bool(tata > 0.10)
            if r.accrual_flag:
                r.reasons.append(f"accruals-to-assets {tata:.2f} (net income well above operating cash flow) - standalone earnings-quality flag, not the full Beneish M-Score")
        ebit = _extra(last, "ebit")
        if ebit is not None and pd.notna(last["total_assets"]) and last["total_assets"] > 0 and pd.notna(last["total_equity"]) and pd.notna(last["total_liabilities"]) and last["total_liabilities"] > 0:
            x3 = ebit / last["total_assets"]
            x4 = last["total_equity"] / last["total_liabilities"]
            r.distress_proxy_flag = bool(x3 < 0 and x4 < 1.0)
            if r.distress_proxy_flag:
                r.reasons.append(f"operating loss (EBIT/assets {x3:.2f}) with liabilities exceeding equity (equity/liabilities {x4:.2f}) - simplified distress proxy, not the Altman Z-Score")
    return r


def _extra(row: pd.Series, key: str) -> float | None:
    em = row.get("extra_metrics")
    if not isinstance(em, dict):
        return None
    item = em.get(key)
    if not isinstance(item, dict):
        return None
    try:
        v = item.get("value")
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def quality_subscore(fund: pd.DataFrame, iid: str) -> float | None:
    """Sub-metrics averaged BEFORE cross-sectional percentile ranking (ranking happens in rank_universe)."""
    ann = _annual(fund, iid)
    if ann.empty:
        return None
    last = ann.iloc[-1]
    ebit = _extra(last, "ebit")
    parts = []
    if ebit is not None and pd.notna(last["total_debt"]) and pd.notna(last["total_equity"]) and (last["total_debt"] + last["total_equity"]) > 0:
        nopat = ebit * (1 - ASSUMED_TAX_RATE)
        roic = nopat / (last["total_debt"] + last["total_equity"])
        parts.append(roic)
    if len(ann) >= 3 and ann["operating_margin"].tail(4).notna().sum() >= 3:
        parts.append(-float(ann["operating_margin"].tail(4).std()))         # lower volatility -> better, sign-flipped
    if len(ann) >= 2:
        cash0 = _extra(ann.iloc[-2], "cash") or 0.0
        cashN = _extra(last, "cash") or 0.0
        nd0 = (ann.iloc[-2]["total_debt"] or 0) - cash0
        ndN = (last["total_debt"] or 0) - cashN
        if pd.notna(last["total_assets"]) and last["total_assets"] > 0:
            parts.append(-(ndN - nd0) / last["total_assets"])              # shrinking net debt -> better
    return float(np.mean(parts)) if parts else None


def valuation_subscore(fund: pd.DataFrame, snap_row: pd.Series | None, iid: str) -> float | None:
    """Simplified single-stage Gordon-growth reverse solve: g = (r*(1/PE) ... ) rearranged from P = E(1+g)/(r-g).
    NOT a multi-stage DCF - documented hypothesis, see methodology doc. Lower implied growth relative to the
    company's own trailing growth = more attractive (positive sign here; percentile-ranked later)."""
    ann = _annual(fund, iid)
    if ann.empty or snap_row is None or pd.isna(snap_row.get("market_cap")):
        return None
    last = ann.iloc[-1]
    ni = last["net_income"]
    mcap = snap_row["market_cap"]
    if pd.isna(ni) or ni <= 0 or pd.isna(mcap) or mcap <= 0:
        return None
    pe = mcap / ni
    implied_g = (DISCOUNT_RATE * pe - 1) / (pe + 1)
    if len(ann) >= 3 and ann["revenue"].iloc[-3] and ann["revenue"].iloc[-3] > 0 and pd.notna(ann["revenue"].iloc[-1]):
        trailing_g = (ann["revenue"].iloc[-1] / ann["revenue"].iloc[-3]) ** (1 / 2) - 1
    else:
        trailing_g = None
    if trailing_g is None:
        return -implied_g
    return trailing_g - implied_g        # positive = market implies LESS growth than delivered -> attractive


def sue_subscore(fund: pd.DataFrame, iid: str) -> float | None:
    q = _quarterly(fund, iid)
    if len(q) < 5:
        return None
    hist = q["net_income"].iloc[-5:-1]
    latest = q["net_income"].iloc[-1]
    if hist.notna().sum() < 3 or pd.isna(latest) or hist.std(ddof=0) == 0 or pd.isna(hist.std(ddof=0)):
        return None
    return float((latest - hist.mean()) / hist.std(ddof=0))


def position_worthiness(adtv: float | None, sector: str | None) -> dict[str, Any]:
    if adtv is None or pd.isna(adtv):
        return {"status": "unscreened", "reason": "no recent traded-value data"}
    ok = (adtv * MAX_ADTV_PARTICIPATION) >= HYPOTHETICAL_TICKET_RS
    return {"status": "ok" if ok else "illiquid_for_ticket", "adtv_rs": float(adtv),
            "max_participation_rs": float(adtv * MAX_ADTV_PARTICIPATION), "hypothetical_ticket_rs": HYPOTHETICAL_TICKET_RS}


def _pctrank(s: pd.Series) -> pd.Series:
    return s.rank(pct=True, na_option="keep") * 100


def rank_universe(instruments: pd.DataFrame, fund: pd.DataFrame, snaps: pd.DataFrame, liq: pd.DataFrame,
                   disclosures: dict[str, dict[str, Any]] | None = None) -> pd.DataFrame:
    snaps_by_id = snaps.set_index("instrument_id") if not snaps.empty else pd.DataFrame()
    liq_by_id = liq.set_index("instrument_id") if not liq.empty else pd.DataFrame()
    rows = []
    for _, inst in instruments.iterrows():
        iid, sym = inst["id"], inst["symbol"]
        veto = veto_screen(fund, iid, (disclosures or {}).get(sym), symbol=sym)
        snap_row = snaps_by_id.loc[iid] if iid in snaps_by_id.index else None
        sector = snap_row["sector"] if snap_row is not None and pd.notna(snap_row.get("sector")) else None
        adtv = liq_by_id.loc[iid, "adtv"] if iid in liq_by_id.index else None
        rows.append({
            "instrument_id": iid, "symbol": sym, "sector": sector,
            "vetoed": veto.vetoed, "veto_reasons": veto.reasons, "unscreened_checks": veto.unscreened_checks,
            "quality_raw": quality_subscore(fund, iid),
            "valuation_raw": valuation_subscore(fund, snap_row, iid),
            "sue_raw": sue_subscore(fund, iid),
            "adtv": adtv,
            "price_at_pick": (snap_row["market_cap"] / fund.loc[(fund.instrument_id == iid) & (fund.period_type == "annual"), "shares_outstanding"].dropna().iloc[-1]
                              if snap_row is not None and pd.notna(snap_row.get("market_cap")) and
                              not fund.loc[(fund.instrument_id == iid) & (fund.period_type == "annual"), "shares_outstanding"].dropna().empty else None),
        })
    df = pd.DataFrame(rows)
    survivors = df[~df["vetoed"]].copy()
    survivors["quality_pct_universe"] = _pctrank(survivors["quality_raw"])
    survivors["valuation_pct_universe"] = _pctrank(survivors["valuation_raw"])
    survivors["sue_pct_universe"] = _pctrank(survivors["sue_raw"])
    survivors["quality_pct_sector"] = survivors.groupby("sector")["quality_raw"].transform(lambda s: _pctrank(s))
    survivors["valuation_pct_sector"] = survivors.groupby("sector")["valuation_raw"].transform(lambda s: _pctrank(s))
    survivors["sue_pct_sector"] = survivors.groupby("sector")["sue_raw"].transform(lambda s: _pctrank(s))
    survivors["position"] = survivors.apply(lambda r: position_worthiness(r["adtv"], r["sector"]), axis=1)
    sleeve_cols = ["quality_pct_universe", "valuation_pct_universe", "sue_pct_universe"]
    survivors["_tier_rank_only"] = survivors[sleeve_cols].mean(axis=1, skipna=True)   # tiering convenience only, never shown as "the score"
    survivors = survivors.sort_values("_tier_rank_only", ascending=False, na_position="last").reset_index(drop=True)

    def tier_for(row_idx: int, row: pd.Series, sector_counts: dict[str, int]) -> str:
        if row["position"]["status"] == "illiquid_for_ticket":
            return "watch"
        if pd.isna(row["_tier_rank_only"]):
            return "excluded_insufficient_data"
        n = len(survivors)
        if row_idx < max(1, n // 10):
            sec = row["sector"] or "unknown"
            if sector_counts.get(sec, 0) >= SECTOR_CAP_CORE:
                return "watch"
            sector_counts[sec] = sector_counts.get(sec, 0) + 1
            return "core_candidate"
        if row_idx < max(1, n // 10) + max(1, n // 5):
            return "watch"
        return "excluded_lower_rank"

    counts: dict[str, int] = {}
    survivors["tier"] = [tier_for(i, row, counts) for i, row in survivors.iterrows()]
    excluded = df[df["vetoed"]].copy()
    excluded["tier"] = "excluded_veto"
    return pd.concat([survivors, excluded], ignore_index=True)
