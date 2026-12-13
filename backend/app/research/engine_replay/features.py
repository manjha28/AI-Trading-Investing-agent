"""The recommendation engine's own inputs for ONE stock on ONE past (or today's) session, flattened into numbers for the wider model.

Same code as the live recommendation, called the same way: ``technical_engine.analyze`` with the v2 levels (as ``pipeline_v2.evaluate`` runs it), the levels card
(``research_levels.build_levels``), the setup grade (``setup_grade.grade``), the chart lens with its thirteen detectors and delivery (``stock_lenses.chart_lens``), the
liquidity gate, the factor-rank inputs, and the fundamentals of the yearly statements known on that date. Each horizon gives its direction, scores, indicators, the
trade plan (setup, enter now or wait, entry, stop and targets as distances from the close, reward to risk) and its grade. Unknown stays NaN, never zero.
Not rebuilt for the past (the app keeps no history of them): news, upcoming results dates, pledge and surveillance flags, the shareholding pattern."""
from __future__ import annotations

import math
from typing import Any

import pandas as pd

HZ = ("swing", "positional", "long_term")
PREFIX = {"swing": "s", "positional": "p", "long_term": "l"}
WINDOW_BARS = 1800                                   # the live engine reads up to 1,800 stored daily bars (research_pipeline._daily_frame)
DIRECTION = {"STRONG_BULLISH": 2.0, "BULLISH": 1.0, "NEUTRAL": 0.0, "BEARISH": -1.0, "STRONG_BEARISH": -2.0}
REGIME = {"STRONG_UPTREND": 2.0, "WEAK_UPTREND": 1.0, "SIDEWAYS": 0.0, "VOLATILITY_CONTRACTION": 0.5, "DOWNTREND": -1.0}
SETUPS = ("PULLBACK_ENTRY", "BREAKOUT_ENTRY", "MOMENTUM_ENTRY")
GRADE = {"A": 3.0, "B": 2.0, "C": 1.0}
DETECTORS = ("trend_stack", "market_structure", "trend_strength", "relative_strength", "volatility_contraction", "breakout", "breakout_retest", "flag",
             "accumulation", "distribution", "extension", "headroom", "momentum_regime")
NAN = float("nan")


def _n(x: Any) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return NAN
    return v if math.isfinite(v) else NAN


def _rel(a: Any, close: float) -> float:
    v = _n(a)
    return v / close - 1.0 if close > 0 and v == v else NAN


def engine_and_cards(window: pd.DataFrame, bench: pd.Series | None, as_of: pd.Timestamp) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.services import technical_engine as te
    from app.services.research_levels import build_levels
    eng = te.analyze(window, bench, cfg=te.EngineConfig(levels_v2=True, guardrails=False), as_of=as_of)
    all_buy = {"horizons": {h: {"recommendation": "BUY"} for h in HZ}}
    cards = build_levels({"status": "available"}, all_buy, eng) if eng.get("status") == "available" else {"horizons": {}}
    return eng, cards


def horizon_features(h: str, eng_h: dict[str, Any], card: dict[str, Any], factor_inputs: dict[str, Any] | None, chart: dict[str, Any], liquidity: dict[str, Any] | None,
                     close: float) -> dict[str, float]:
    from app.services import setup_grade
    p = PREFIX[h] + "_"
    f: dict[str, float] = {}
    ok = eng_h.get("status") == "available"
    f[p + "engine_ok"] = 1.0 if ok else 0.0
    f[p + "direction"] = DIRECTION.get(eng_h.get("direction"), NAN) if ok else NAN
    f[p + "tech_score"] = _n(eng_h.get("technical_score")) if ok else NAN
    for c in ("trend", "structure", "momentum"):
        f[p + c] = _n(((eng_h.get("components") or {}).get(c) or {}).get("score")) if ok else NAN
    f[p + "regime"] = REGIME.get(eng_h.get("market_regime"), NAN) if ok else NAN
    ind = (eng_h.get("indicators") or {}) if ok else {}
    f[p + "rsi"] = _n(ind.get("rsi14"))
    f[p + "adx"] = _n(ind.get("adx14"))
    f[p + "macd_hist"] = _n(ind.get("macd_hist")) / close if close > 0 else NAN
    for e in ("ema20", "ema50", "ema200"):
        f[p + "over_" + e] = _rel(close, _n(ind.get(e))) if _n(ind.get(e)) > 0 else NAN
    f[p + "rvol"] = _n(ind.get("rvol"))
    f[p + "natr_pct"] = _n(ind.get("natr_percentile"))
    f[p + "natr"] = _n((eng_h.get("atr") or {}).get("natr")) if ok else NAN
    rs = (eng_h.get("relative_strength") or {}) if ok else {}
    pts = rs.get("vs_benchmark_pct_points") if rs.get("available") else None
    f[p + "rs_short"], f[p + "rs_long"] = (_n(pts[0]), _n(pts[1])) if pts else (NAN, NAN)
    f[p + "watch_only"] = (1.0 if eng_h.get("watch_only") else 0.0) if ok else NAN
    setup = eng_h.get("selected_setup") if ok else None
    for s in SETUPS:
        f[p + "setup_" + s.split("_")[0].lower()] = (1.0 if setup == s else 0.0) if ok else NAN
    f[p + "enter_now"] = (1.0 if eng_h.get("entry_status") == "ENTER_NOW" else 0.0) if ok else NAN
    have = card.get("status") == "available"
    f[p + "has_plan"] = 1.0 if have else 0.0
    tg = card.get("targets") or [] if have else []
    f[p + "entry_dist"] = _rel(card.get("planned_entry"), close) if have else NAN
    f[p + "stop_pct"] = _n(card.get("stop_percent")) if have else NAN
    f[p + "risk_atr"] = _n(card.get("risk_atr")) if have else NAN
    f[p + "t1_rr"] = _n(tg[0].get("risk_reward")) if len(tg) > 0 else NAN
    f[p + "t2_rr"] = _n(tg[1].get("risk_reward")) if len(tg) > 1 else NAN
    f[p + "t1_dist"] = _rel(tg[0].get("price"), close) if len(tg) > 0 else NAN
    f[p + "extension_atr"] = _n(card.get("extension_atr")) if have else NAN
    f[p + "ready_to_buy"] = (1.0 if card.get("ready_to_buy") else 0.0) if have else NAN
    g = setup_grade.grade(h, card if have else None, {"inputs": factor_inputs or {}})
    f[p + "grade"] = GRADE.get(g.get("grade"), 0.0)
    f[p + "failed_vetoes"] = float(len(g.get("failed_vetoes") or []))
    f[p + "failed_soft"] = float(len(g.get("failed_soft") or []))
    f[p + "chart_score"] = _n(chart.get("score"))
    f[p + "chart_coverage"] = _n(chart.get("coverage"))
    det = {d.get("id"): d.get("value") for d in chart.get("detectors") or []}
    for d in DETECTORS:
        v = det.get(d)
        f[p + "det_" + d] = NAN if v is None else 1.0 if v else 0.0
    f[p + "liquid"] = NAN if liquidity is None or liquidity.get("status") == "unknown" else (1.0 if liquidity.get("pass") else 0.0)
    return f


def stock_features(window: pd.DataFrame, bench: pd.Series | None, as_of: pd.Timestamp, *, delivery: pd.Series | None = None,
                   factor_inputs: dict[str, Any] | None = None, fund: dict[str, Any] | None = None) -> tuple[dict[str, float], dict[str, Any]]:
    """(features, plans): the flat engine features for one stock on ``as_of`` and, per horizon, the trade plan as the card shows it (for labelling).
    ``window`` holds completed daily bars up to and including ``as_of`` only."""
    from app.services import gates_v2, stock_lenses as sl
    close = float(window["close"].iloc[-1])
    eng, cards = engine_and_cards(window, bench, as_of)
    feats: dict[str, float] = {}
    plans: dict[str, Any] = {}
    for h in HZ:
        eng_h = (eng.get("horizons") or {}).get(h) or {}
        card = (cards.get("horizons") or {}).get(h) or {}
        tg = card.get("targets") or []
        head_r = _n(tg[0].get("risk_reward")) if card.get("status") == "available" and tg else None
        chart = sl.chart_lens(window, h, bench, delivery_pct=delivery, headroom_r=head_r if head_r == head_r else None, as_of=as_of)
        try:
            liq = gates_v2.liquidity_gate(window, h)
        except Exception:  # noqa: BLE001 - a gate that cannot be computed is unknown
            liq = None
        feats.update(horizon_features(h, eng_h, card, factor_inputs, chart, liq, close))
        if card.get("status") == "available" and tg:
            plans[h] = {"status": card.get("entry_status"), "planned": _n(card.get("planned_entry")), "stop": _n(card.get("stop")), "t1": _n(tg[0].get("price"))}
    for k, v in (factor_inputs or {}).items():
        feats["f_" + k] = _n(v)
    tv = (window["close"] * window["volume"]).tail(20)
    feats["x_log_traded_value"] = math.log(float(tv.median())) if len(tv) >= 15 and float(tv.median()) > 0 else NAN
    if delivery is not None and len(delivery):
        d = delivery.dropna()
        feats["d_deliv_20"] = float(d.tail(20).mean()) if len(d.tail(20)) >= 10 else NAN
        feats["d_deliv_trend"] = float(d.tail(20).mean() - d.tail(120).mean()) if len(d.tail(120)) >= 60 else NAN
        dv = (delivery * window["close"] * window["volume"]).dropna() if "volume" in window else pd.Series(dtype=float)
        feats["d_deliv_value_trend"] = float(dv.tail(20).mean() / dv.tail(120).mean() - 1) if len(dv.tail(120)) >= 60 and dv.tail(120).mean() > 0 else NAN
    else:
        feats.update(d_deliv_20=NAN, d_deliv_trend=NAN, d_deliv_value_trend=NAN)
    for k, v in (fund or {}).items():
        feats["q_" + k] = _n(v)
    return feats, plans
