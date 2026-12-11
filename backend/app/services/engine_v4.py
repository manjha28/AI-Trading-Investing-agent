"""Recommendation engine v4: one decision and one confidence score per stock and horizon, built on top of the versions that already run.

The earlier versions keep running unchanged and are its inputs:
  v1  research_scoring.assess_horizons      BUY / HOLD / AVOID, a 0-100 score and the share of weight backed by data
  v2  factor_rank                           the stock's percentile in the universe for the horizon
  v3  stock_verdict (nightly, shadow table) verdict, vetoes, 7-lens evidence score, setup grade, measured win rate of similar past setups
  ML  ml_screener ranks                     the screener's rank that day, as a percentile
  ML  engine_v4_model.json                  a logistic model trained on the same past setups (walk-forward); used only once it passes its test

Confidence (0-100) answers one question: how strongly does everything we know support this call? It blends
  evidence 30%, agreement between the versions 20%, track record of similar past setups 20%, the trained model 15% (only when validated),
  setup grade 10% and data completeness 5%. Missing parts are left out and the score is pulled toward 50 by the share that is missing, so thin
  data can never look confident. For Avoid and Review holding the score is turned around (100 - S): it is the confidence in the negative call.
Pure functions; nothing here fetches data or computes a price. Decision support, not investment advice.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

VERSION = "engine-v4-0.1.0"
MODEL_PATH = Path(__file__).with_name("engine_v4_model.json")
HORIZONS = ("swing", "positional", "long_term")

WEIGHTS = {"evidence": 0.30, "agreement": 0.20, "track_record": 0.20, "ml_model": 0.15, "grade": 0.10, "data": 0.05}
PART_LABELS = {"evidence": "Evidence across the research lenses", "agreement": "Agreement between the app's rankings", "track_record": "Track record of similar past setups",
               "ml_model": "Trained model", "grade": "Setup quality", "data": "Data completeness"}
BUY_MIN_CONFIDENCE = 55          # a buy verdict below this is shown as Watch: the case is not strong enough yet
MIN_DATA = 50                    # below this share of the evidence backed by data there is no call
MIN_SCREENER_COVERAGE = 0.85     # a screener rank built on fewer of its inputs does not count
HIGH, MEDIUM = 70, 50

DECISIONS = {"buy_now": "Buy now", "buy_on_trigger": "Buy on trigger", "review_exit": "Review holding", "watch": "Watch", "avoid": "Avoid", "not_assessable": "Not enough data"}
_ORDER = ("buy_now", "buy_on_trigger", "review_exit", "watch", "avoid", "not_assessable")
_V1_VOTE = {"BUY": 100.0, "HOLD": 50.0, "AVOID": 0.0}
_V3_VOTE = {"buy_now": 100.0, "buy_on_trigger": 85.0, "watch": 50.0, "not_now": 35.0, "avoid": 0.0}
_GRADE = {"A": 90.0, "B": 65.0, "C": 40.0}
_VETO_TEXT = {"liquidity": "Too little trading to enter and exit cleanly.", "event": "Results or a company event are due within a few sessions.",
              "news": "Recent material news needs to settle first.", "governance": "A governance concern is open."}

# pass marks for the trained model, on walk-forward (out-of-sample) predictions only
ML_MIN_AUC = 0.58
ML_L2 = 5.0
ML_FOLDS = 5


def _num(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def band(conf: float | None) -> str | None:
    if conf is None:
        return None
    return "High" if conf >= HIGH else "Medium" if conf >= MEDIUM else "Low"


# ───────────────────────── trained model (ML layer) ─────────────────────────
def _design(rows: Sequence[dict[str, Any]], vocab: Sequence[tuple[str, str]]) -> Any:
    import numpy as np

    idx = {(f, v): i for i, (f, v) in enumerate(vocab)}
    X = np.zeros((len(rows), len(vocab)))
    for i, bins in enumerate(rows):
        for f, v in (bins or {}).items():
            j = idx.get((f, v))
            if j is not None:
                X[i, j] = 1.0
    return X


def train_horizon(setups: Sequence[dict[str, Any]], *, walk_forward_possible: bool = True, folds: int = ML_FOLDS) -> dict[str, Any]:
    """Fit one horizon on past setups ({bins, win, finish}). Validation is walk-forward over the later half: each fold is predicted by a model
    trained only on setups that finished before it, and compared with the base rate known at that time."""
    import numpy as np

    from app.research.ml_scanner.logistic import fit_logistic, roc_auc

    rows = sorted((s for s in setups if s.get("bins")), key=lambda s: s.get("finish") or "")
    vocab = sorted({(f, str(v)) for s in rows for f, v in s["bins"].items() if v is not None})
    X = _design([{f: (None if v is None else str(v)) for f, v in s["bins"].items()} for s in rows], vocab)
    y = np.array([1.0 if s.get("win") else 0.0 for s in rows])
    n = len(rows)
    validation: dict[str, Any] = {"passed": False, "auc": None, "brier": None, "brier_base_rate": None, "n_test": 0, "window": None, "min_auc": ML_MIN_AUC}
    if n >= 100 and 0 < y.sum() < n:
        start = n // 2
        cuts = np.linspace(start, n, folds + 1).astype(int)
        preds = np.full(n, np.nan)
        for a, b in zip(cuts[:-1], cuts[1:]):
            if b > a:
                preds[a:b] = fit_logistic(X[:a], y[:a], l2=ML_L2).predict_proba(X[a:b])
        yy, pp = y[start:], preds[start:]
        base = np.array([y[:i].mean() for i in range(start, n)])
        auc, brier, bb = float(roc_auc(yy, pp)), float(np.mean((pp - yy) ** 2)), float(np.mean((base - yy) ** 2))
        validation.update(auc=round(auc, 3), brier=round(brier, 5), brier_base_rate=round(bb, 5), n_test=int(n - start),
                          window=[rows[start].get("finish"), rows[-1].get("finish")], passed=bool(walk_forward_possible and auc >= ML_MIN_AUC and brier < bb))
    if not walk_forward_possible:
        validation["note"] = "Outcomes take 12 months and overlap, so a fair walk-forward test is not possible yet; the model stays in learning mode."
    model = fit_logistic(X, y, l2=ML_L2) if n else None
    return {"p0": float(y.mean()) if n else None, "n": n, "vocab": [list(v) for v in vocab],
            "coef": [] if model is None else [round(float(c), 6) for c in model.coef],
            "mean": [] if model is None else [round(float(c), 6) for c in model.feature_mean],
            "std": [] if model is None else [round(float(c), 6) for c in model.feature_std], "validation": validation}


def train_model(replay: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """replay: the stored win_confidence model (its per-horizon ``setups`` are the labelled replay dataset)."""
    out: dict[str, Any] = {"version": VERSION, "built_at": (now or datetime.now(timezone.utc)).isoformat(), "source": replay.get("version"), "sample": replay.get("sample"), "horizons": {}}
    for h in HORIZONS:
        hz = (replay.get("horizons") or {}).get(h) or {}
        out["horizons"][h] = train_horizon(hz.get("setups") or [], walk_forward_possible=(h != "long_term"))
    return out


_MODEL: dict[str, Any] | None = None


def load_model() -> dict[str, Any]:
    global _MODEL
    if _MODEL is None:
        try:
            _MODEL = json.loads(MODEL_PATH.read_text())
        except (OSError, ValueError):
            _MODEL = {}
    return _MODEL


def ml_probability(horizon: str, bins: dict[str, Any] | None, model: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The trained model's chance that this setup wins, with its test result. None when there are no features or no model."""
    model = model if model is not None else load_model()
    hz = (model.get("horizons") or {}).get(horizon) or {}
    if not bins or not hz.get("coef"):
        return None
    vocab = [tuple(v) for v in hz["vocab"]]
    x = _design([{f: (None if v is None else str(v)) for f, v in bins.items()}], vocab)[0]
    z = hz["coef"][0] + sum(c * (xi - m) / (s or 1.0) for c, xi, m, s in zip(hz["coef"][1:], x, hz["mean"], hz["std"]))
    p = 1.0 / (1.0 + math.exp(-z)) if z >= 0 else math.exp(z) / (1.0 + math.exp(z))
    val = hz.get("validation") or {}
    return {"p": round(p, 4), "p0": hz.get("p0"), "validated": bool(val.get("passed")), "auc": val.get("auc"), "note": val.get("note")}


# ───────────────────────── one horizon ─────────────────────────
def _parts(*, v1: dict[str, Any] | None, v3: dict[str, Any] | None, horizon: str, factor_pct: float | None, screener_pct: float | None, ml: dict[str, Any] | None) -> dict[str, float | None]:
    ev = (v3 or {}).get("evidence") or {}
    evidence = _num(ev.get("score"))
    if evidence is None and v1 is not None:
        evidence = _num(v1.get("score"))
    votes = [x for x in (_V1_VOTE.get((v1 or {}).get("recommendation") or ""), _V3_VOTE.get((v3 or {}).get("verdict") or ""), _num(factor_pct), _num(screener_pct)) if x is not None]
    agreement = sum(votes) / len(votes) if len(votes) >= 2 else None
    wc = (v3 or {}).get("confidence") or {}
    cal, base, n = _num(wc.get("calibrated")), _num(wc.get("base_rate_pct")), _num(wc.get("n_matches"))
    track = None
    if cal is not None and base is not None and n:
        raw = _clamp(50.0 + (cal - base) * 2.5)
        track = 50.0 + (raw - 50.0) * n / (n + 100.0)
    ml_part = None
    if ml and ml.get("validated") and _num(ml.get("p")) is not None and _num(ml.get("p0")) is not None:
        ml_part = _clamp(50.0 + (float(ml["p"]) - float(ml["p0"])) * 250.0)
    grade = _GRADE.get((v3 or {}).get("grade") or "")
    if grade is None and v3 is not None:
        grade = _num(ev.get("L")) if horizon == "long_term" else 30.0
    data = _num(ev.get("D"))
    if data is None and v1 is not None and _num(v1.get("scored_weight")) is not None:
        data = 100.0 * float(v1["scored_weight"])
    return {"evidence": evidence, "agreement": agreement, "track_record": track, "ml_model": ml_part, "grade": grade, "data": data}


def assess(horizon: str, *, v1: dict[str, Any] | None, v3: dict[str, Any] | None, factor_pct: float | None = None, screener_pct: float | None = None,
           ml: dict[str, Any] | None = None, held: bool = False, stale: bool = False) -> dict[str, Any]:
    """One decision and one confidence for one horizon. ``v1`` is the assessment horizon, ``v3`` the stored stock verdict
    ({verdict, veto, evidence, confidence, grade}); missing inputs are left out, never filled with a favourable default."""
    parts = _parts(v1=v1, v3=v3, horizon=horizon, factor_pct=factor_pct, screener_pct=screener_pct, ml=ml)
    ml_counts = parts["ml_model"] is not None
    possible = sum(w for k, w in WEIGHTS.items() if k != "ml_model" or ml_counts)
    avail = {k: v for k, v in parts.items() if v is not None}
    used_w = sum(WEIGHTS[k] for k in avail)
    s = None
    if avail:
        raw = sum(WEIGHTS[k] * v for k, v in avail.items()) / used_w
        s = 50.0 + (raw - 50.0) * (used_w / possible)
    part_rows = [{"key": k, "label": PART_LABELS[k], "value": None if parts[k] is None else round(parts[k]), "weight": WEIGHTS[k], "used": parts[k] is not None} for k in WEIGHTS]
    if ml is not None:
        auc_txt = "" if ml.get("auc") is None else " (AUC %s, needs %s)" % (ml["auc"], ML_MIN_AUC)
        part_rows[3]["note"] = "Used: passed its walk-forward test" if ml.get("validated") else "Learning, not used yet: did not pass its test" + auc_txt
    else:
        part_rows[3]["note"] = "Learning, not used yet"

    why: list[str] = []
    verdict = (v3 or {}).get("verdict")
    rec = (v1 or {}).get("recommendation")
    data = parts["data"]
    if stale:
        decision, why = "not_assessable", ["The price data is not current, so there is no call today."]
    elif v3 is None and (v1 is None or rec in (None, "INSUFFICIENT_EVIDENCE")):
        decision, why = "not_assessable", ["Not enough research data for a call yet."]
    elif data is not None and data < MIN_DATA:
        decision, why = "not_assessable", [f"Only {round(data)}% of the evidence is backed by data."]
    else:
        if verdict is not None:
            base = {"buy_now": "buy_now", "buy_on_trigger": "buy_on_trigger", "avoid": "avoid"}.get(verdict, "watch")
        else:
            base = {"BUY": "buy_on_trigger", "AVOID": "avoid"}.get(rec or "", "watch")
        veto = (v3 or {}).get("veto")
        if base == "avoid":
            decision = "review_exit" if held else "avoid"
            why.append(_VETO_TEXT.get(veto or "", "The evidence points against a new entry."))
            if held:
                why.append("You hold it, so review whether to keep it.")
        elif base in ("buy_now", "buy_on_trigger") and (s is None or s < BUY_MIN_CONFIDENCE):
            decision = "watch"
            why.append("The buy signal is there, but the overall case is not strong enough yet.")
        else:
            decision = base
            why.append({"buy_now": "Price is in the buy zone and the checks pass.", "buy_on_trigger": "The setup is ready; buy only if price reaches the entry zone.",
                        "watch": "No buy setup yet; worth keeping an eye on."}[base])
    conf = None if decision == "not_assessable" or s is None else round(_clamp(100.0 - s if decision in ("avoid", "review_exit") else s))
    if decision != "not_assessable":
        strong = sorted((r for r in part_rows if r["used"] and r["key"] != "data"), key=lambda r: -abs((r["value"] or 50) - 50))[:2]
        why += [f"{r['label']}: {r['value']}/100." for r in strong]
        if used_w < possible:
            why.append("Some inputs are missing, so the score is pulled toward the middle.")
    return {"version": VERSION, "decision": decision, "label": DECISIONS[decision], "confidence": conf, "band": band(conf), "why": why[:4], "parts": part_rows}


def headline(horizons: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The horizon to show first: the most actionable decision, then the highest confidence."""
    if not horizons:
        return None
    h = min(horizons, key=lambda k: (_ORDER.index(horizons[k]["decision"]), -(horizons[k].get("confidence") or 0)))
    return {"horizon": h, **{k: horizons[h][k] for k in ("decision", "label", "confidence", "band")}}


def screener_percentiles(ranks: Iterable[tuple[Any, int | None]]) -> dict[Any, float]:
    """{instrument: percentile 0-100} from the screener's rank (1 = best that day), re-ranked among the stocks passed in."""
    ranked = sorted(((k, r) for k, r in ranks if r is not None), key=lambda kr: kr[1])
    n = len(ranked)
    if n < 2:
        return {}
    return {k: round(100.0 * (n - 1 - i) / (n - 1), 1) for i, (k, _) in enumerate(ranked)}
