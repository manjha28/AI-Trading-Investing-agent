"""Replay the recommendation engine on past sessions: for each sampled date, the most traded stocks of that day get the engine's full read (features.stock_features), the
factor-rank inputs ranked across that day's universe, the market regime, the yearly fundamentals known then, and two outcomes per horizon:
  fwd_ret_{h}  the close-to-close return over the horizon's sessions (15 / 60 / 250), unknown when the history ends first
  card_{h}     when the card had a plan: the card trade exactly as the live card is backtested (technical_backtest.simulate_card: next-open or resting limit for 5 sessions,
               stop checked before T1, time exit after CARD_HOLD sessions); card_win 1 = T1 before the stop, card_r = result in R after 0.2% costs; unfilled or invalid = no trade (unknown)
Only bars up to the date feed the features; only bars after it feed the outcomes. Decision support, not investment advice."""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Iterable

import numpy as np
import pandas as pd

from app.research.engine_replay import features as F

logger = logging.getLogger(__name__)
FWD = {"swing": 15, "positional": 60, "long_term": 250}
COST_PCT = 0.2


@dataclass(frozen=True)
class ReplayConfig:
    sample_every: int = 10          # sessions between sampled dates
    universe: int = 500             # most traded stocks (60-session median traded value) on each sampled date
    min_bars: int = 260             # a stock needs about a year of bars to be read
    first: date = date(2012, 1, 1)


def frames(prices: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """symbol -> daily frame indexed by Timestamp with open/high/low/close/volume/traded_value/deliv_per."""
    out = {}
    px = prices.copy()
    px["date"] = pd.to_datetime(px["date"])
    for sym, g in px.groupby("symbol", sort=False):
        out[sym] = g.drop(columns="symbol").drop_duplicates("date").set_index("date").sort_index()
    return out


def sample_dates(sessions: pd.DatetimeIndex, cfg: ReplayConfig) -> list[pd.Timestamp]:
    s = sessions[sessions >= pd.Timestamp(cfg.first)]
    return list(s[:: cfg.sample_every])


def universe_on(day: pd.Timestamp, fr: dict[str, pd.DataFrame], cfg: ReplayConfig) -> list[str]:
    scored = []
    for sym, df in fr.items():
        pos = df.index.searchsorted(day, side="right") - 1
        if pos < cfg.min_bars - 1 or df.index[pos] != day:
            continue
        tv = df["traded_value"].iloc[max(0, pos - 59): pos + 1].median()
        if tv == tv and tv > 0:
            scored.append((tv, sym))
    return [s for _, s in sorted(scored, reverse=True)[: cfg.universe]]


def factor_inputs(day: pd.Timestamp, syms: list[str], fr: dict[str, pd.DataFrame], bench: pd.Series | None) -> dict[str, dict[str, float]]:
    """The factor-rank raw inputs and per-horizon composite percentiles across that day's universe (factor_rank.rank_table on the last 300 sessions)."""
    from app.services import factor_rank
    close = pd.DataFrame({s: fr[s]["close"].loc[:day].tail(300) for s in syms})
    vol = pd.DataFrame({s: fr[s]["volume"].loc[:day].tail(300) for s in syms})
    if close.shape[1] < factor_rank.MIN_UNIVERSE or len(close) < factor_rank.MIN_BARS:
        return {}
    t = factor_rank.rank_table(close, vol, None if bench is None else bench.loc[:day])
    out = {}
    for s in syms:
        row = {k: (None if pd.isna(v) else float(v)) for k, v in t["raw"].loc[s].items()}
        for h in F.HZ:
            v = t[h].loc[s, "percentile"]
            row[f"rank_{F.PREFIX[h]}"] = None if pd.isna(v) else float(v)
        out[s] = row
    return out


def regime_on(day: pd.Timestamp, syms: list[str], fr: dict[str, pd.DataFrame], nifty: pd.Series | None) -> dict[str, float]:
    from app.services import stock_lenses as sl
    above = []
    for s in syms:
        c = fr[s]["close"].loc[:day]
        if len(c) >= 60:
            above.append(float(c.iloc[-1] > c.iloc[-50:].mean()))
    breadth = sum(above) / len(above) if len(above) >= 30 else None
    reg = sl.market_regime(None if nifty is None else nifty.loc[:day], breadth)
    code = {"uptrend": 1.0, "range": 0.0, "downtrend": -1.0}.get(str(reg.get("regime")), F.NAN)
    n = None if nifty is None else nifty.loc[:day]
    ret63 = float(n.iloc[-1] / n.iloc[-64] - 1) if n is not None and len(n) >= 64 else F.NAN
    return {"m_regime": code, "m_breadth_50": F.NAN if breadth is None else breadth, "m_nifty_ret_63d": ret63}


class Fundamentals:
    """The multibagger history (annual statements as filed, prices, splits), split per stock once, read point in time: only statements filed by the date count."""

    def __init__(self, hist: Any):
        self.hist = hist
        self.by = {s: g for s, g in hist.fundamentals.groupby("symbol", sort=False)} if hist is not None and not hist.fundamentals.empty else {}

    def on(self, day: pd.Timestamp, sym: str) -> dict[str, float | None]:
        fund = self.by.get(sym)
        px = None if self.hist is None else self.hist.prices.get(sym)
        if fund is None or px is None:
            return {}
        return fundamentals_on(day, sym, fund, px, self.hist.splits.get(sym, []))


def fundamentals_on(day: pd.Timestamp, sym: str, fund: pd.DataFrame, px: pd.DataFrame, splits: list) -> dict[str, float | None]:
    from app.research.multibagger_ml import features as MF
    from app.research.multibagger_ml.config import TimingConfig
    feats, _ = MF.compute(fund, px, splits, day.date(), TimingConfig())
    keep = ("log_mcap", "earnings_yield", "fcf_yield", "book_to_market", "sales_to_price", "roce", "roe", "op_margin", "cash_conversion", "rev_cagr_3y", "pat_cagr_3y",
            "growth_consistency", "reinvest_gap", "debt_to_equity", "dilution_3y", "history_years")
    return {k: feats.get(k) for k in keep}


def outcomes(df: pd.DataFrame, pos: int, plans: dict[str, Any]) -> dict[str, float]:
    from app.services import technical_backtest as tb
    out: dict[str, float] = {}
    close = float(df["close"].iloc[pos])
    after = df.iloc[pos + 1:]
    for h in F.HZ:
        n = FWD[h]
        out[f"fwd_ret_{F.PREFIX[h]}"] = float(df["close"].iloc[pos + n] / close - 1) if pos + n < len(df) else F.NAN
        win, r = F.NAN, F.NAN
        plan = plans.get(h)
        if plan and all(plan[k] == plan[k] for k in ("planned", "stop", "t1")):
            hold = tb.CARD_HOLD[h]
            res = tb.simulate_card(plan["status"], plan["planned"], plan["stop"], plan["t1"], after["open"].to_numpy(), after["high"].to_numpy(),
                                   after["low"].to_numpy(), after["close"].to_numpy(), hold)
            if res.get("outcome") in ("t1", "stop", "time"):
                risk = res["entry"] - plan["stop"]
                if risk > 0:
                    r = (res["exit"] - res["entry"]) / risk - (COST_PCT / 100 * res["entry"]) / risk
                    win = 1.0 if res["outcome"] == "t1" else 0.0
        out[f"card_win_{F.PREFIX[h]}"], out[f"card_r_{F.PREFIX[h]}"] = win, r
    return out


def replay_day(day: pd.Timestamp, fr: dict[str, pd.DataFrame], bench: pd.Series | None, nifty: pd.Series | None, fund: Fundamentals | None, cfg: ReplayConfig,
               with_outcomes: bool = True) -> list[dict[str, Any]]:
    syms = universe_on(day, fr, cfg)
    if not syms:
        return []
    fac = factor_inputs(day, syms, fr, bench)
    reg = regime_on(day, syms, fr, nifty)
    rows = []
    b = None if bench is None else bench.loc[:day]
    for s in syms:
        df = fr[s]
        pos = int(df.index.searchsorted(day, side="right") - 1)
        window = df.iloc[max(0, pos - F.WINDOW_BARS + 1): pos + 1][["open", "high", "low", "close", "volume"]]
        deliv = df["deliv_per"].iloc[max(0, pos - 199): pos + 1] if "deliv_per" in df else None
        try:
            feats, plans = F.stock_features(window, b, day, delivery=deliv if deliv is not None and deliv.notna().any() else None,
                                            factor_inputs=fac.get(s), fund=None if fund is None else fund.on(day, s))
        except Exception as exc:  # noqa: BLE001 - one stock's failure never stops the replay
            logger.warning("replay_stock_failed symbol=%s day=%s error=%s", s, day.date(), type(exc).__name__)
            continue
        row = {"symbol": s, "d": day, **reg, **feats}
        if with_outcomes:
            row.update(outcomes(df, pos, plans))
        rows.append(row)
    return rows


def label(rows: pd.DataFrame, cost: float = 0.003) -> pd.DataFrame:
    """Adds beat_{h}: the forward return after costs beats that day's median stock (the wider model's label), unknown when the return is unknown."""
    out = rows.copy()
    for h in F.HZ:
        c = f"fwd_ret_{F.PREFIX[h]}"
        med = out.groupby("d")[c].transform("median")
        out[f"beat_{F.PREFIX[h]}"] = np.where(out[c].isna(), np.nan, ((out[c] - cost) > med).astype(float))
    return out


def feature_columns(df: pd.DataFrame) -> list[str]:
    skip = {"symbol", "d"}
    return [c for c in df.columns if c not in skip and not c.startswith(("fwd_ret_", "card_win_", "card_r_", "beat_"))]


def families(cols: Iterable[str]) -> dict[str, list[str]]:
    """Feature families for the step-by-step test: chart (the engine read and the chart lens), plan (the trade plan and grade), factor, delivery, fundamentals, market."""
    fam: dict[str, list[str]] = {"chart": [], "plan": [], "factor": [], "delivery": [], "fundamentals": [], "market": []}
    plan_keys = ("setup_", "enter_now", "has_plan", "entry_dist", "stop_pct", "risk_atr", "t1_rr", "t2_rr", "t1_dist", "extension_atr", "ready_to_buy", "grade", "failed_", "liquid")
    for c in cols:
        if c.startswith(("s_", "p_", "l_")):
            fam["plan" if any(k in c for k in plan_keys) else "chart"].append(c)
        elif c.startswith(("f_", "x_")):
            fam["factor"].append(c)
        elif c.startswith("d_"):
            fam["delivery"].append(c)
        elif c.startswith("q_"):
            fam["fundamentals"].append(c)
        elif c.startswith("m_"):
            fam["market"].append(c)
    return fam


def _isnan(x: Any) -> bool:
    return isinstance(x, float) and math.isnan(x)
