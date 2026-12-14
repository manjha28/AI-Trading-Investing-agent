"""Training entry point, the model file, and today's scores for the owner's universe.

States: ``not_trained`` (no model file: the history needed to label multi-year outcomes is not loaded yet), ``learning`` (trained, did not pass its frozen test: scores are shown for
reading only), ``passed`` (passed; still shadow until the owner decides it may be used). In every state nothing else in the app uses these scores."""
from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.research.ml_scanner.logistic import LogisticModel
from app.research.multibagger_ml import dataset, features as F, validate
from app.research.multibagger_ml.config import DEFAULT, VERSION, MLConfig
from app.research.multibagger_ml.history import History

MODEL_PATH = Path(__file__).with_name("model.json")
SERVER_MODEL_PATH = Path(__file__).parents[2] / "services" / "var" / "multibagger_ml_model.json"   # trained on the server (deploy/vm/build-multibagger-history.sh); wins over the file in the repo
_CACHE: dict[str, Any] = {}
_LOCK = threading.Lock()
CACHE_SECONDS = 30 * 60


def train(hist: History, cfg: MLConfig = DEFAULT) -> dict[str, Any]:
    """Builds the panel, runs the walk-forward test, then fits the final model on every labelled cohort. Returns the model document (also when there is too little to train)."""
    df, coverage = dataset.build(hist, cfg)
    lab = df[df["y"].notna()]
    doc: dict[str, Any] = {"version": VERSION, "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "config": cfg.as_dict(), "features": list(validate.MODEL_COLUMNS),
                           "coverage": coverage, "rows": int(len(df)), "labelled_rows": int(len(lab)), "labelled_cohorts": int(lab["t0"].nunique()) if len(lab) else 0,
                           "positives": int(lab["y"].sum()) if len(lab) else 0}
    wf = validate.walk_forward(df, cfg)
    doc["validation"] = wf
    if len(lab) < 200 or doc["positives"] < 10:
        doc["state"] = "not_trained"
        doc["reason"] = (f"Only {doc['labelled_rows']} labelled stock-years ({doc['positives']} multibaggers) in {doc['labelled_cohorts']} cohorts: a {cfg.label.horizon_years}-year outcome "
                         f"needs statements and prices going back at least {cfg.label.horizon_years + 3} years.")
        return doc
    lab = lab.copy()
    lab["y"] = lab["y"].astype(int)
    m = validate.fit(lab, cfg)
    doc["model"] = {"coef": m.coef.tolist(), "mean": m.feature_mean.tolist(), "std": m.feature_std.tolist()}
    doc["state"] = "passed" if wf["summary"]["passed"] else "learning"
    return doc


def save(doc: dict[str, Any], path: Path | None = None) -> None:
    (path or MODEL_PATH).write_text(json.dumps(doc, indent=1, default=str))
    _CACHE.clear()


def load(path: Path | None = None) -> dict[str, Any] | None:
    for p in ([path] if path else [SERVER_MODEL_PATH, MODEL_PATH]):
        try:
            doc: dict[str, Any] = json.loads(p.read_text())
            return doc
        except (OSError, ValueError):
            continue
    return None


def _model(doc: dict[str, Any]) -> LogisticModel:
    m = doc["model"]
    return LogisticModel(coef=np.array(m["coef"]), feature_mean=np.array(m["mean"]), feature_std=np.array(m["std"]))


def score_history(doc: dict[str, Any], hist: History, as_of: date, cfg: MLConfig = DEFAULT) -> list[dict[str, Any]]:
    """Scores every stock of ``hist`` that passes the floors on ``as_of``. Ranks are taken within that set."""
    rows = []
    by_symbol = {s: g.reset_index(drop=True) for s, g in hist.fundamentals.groupby("symbol")} if not hist.fundamentals.empty else {}
    for sym, px in hist.prices.items():
        fund = by_symbol.get(sym)
        if fund is None:
            continue
        feats, facts = F.compute(fund, px, hist.splits.get(sym, []), as_of, cfg.timing)
        if F.passes_floors(facts, cfg.universe):
            rows.append({"symbol": sym, "t0": as_of, **feats, "mcap_cr": facts["mcap_cr"]})
    if not rows:
        return []
    df = pd.DataFrame(rows)
    ranks = F.rank_matrix(df)
    X = ranks[list(validate.MODEL_COLUMNS)].to_numpy(dtype=float)
    m = _model(doc)
    prob = m.predict_proba(X)
    contrib = ((X - m.feature_mean) / m.feature_std) * m.coef[1:]
    names = list(validate.MODEL_COLUMNS)
    pct = pd.Series(prob).rank(pct=True).to_numpy()
    out = []
    for i, r in enumerate(rows):
        order = np.argsort(-contrib[i])
        drivers = [F.LABELS.get(names[j], names[j]) for j in order[:3] if contrib[i][j] > 0 and names[j] != "missing_share"]
        out.append({"symbol": r["symbol"], "probability": round(float(prob[i]), 4), "percentile": round(float(pct[i]) * 100, 1), "mcap_cr": None if r["mcap_cr"] is None else round(float(r["mcap_cr"]), 1),
                    "drivers": drivers, "missing_share": round(float(ranks["missing_share"].iloc[i]), 2)})
    return sorted(out, key=lambda x: -x["probability"])


def summary(doc: dict[str, Any] | None) -> dict[str, Any]:
    cfg = DEFAULT
    if doc is None:
        return {"state": "not_trained", "version": VERSION, "label": {"multiple": cfg.label.multiple, "horizon_years": cfg.label.horizon_years},
                "reason": "No trained model yet. It needs company statements and prices going back 10+ years, including companies that later failed or were delisted; the app stores 3 to 4 years.",
                "pass_criteria": cfg.as_dict()["passing"]}
    label = (doc.get("config") or {}).get("label") or {}
    return {"state": doc.get("state"), "version": doc.get("version"), "built_at": doc.get("built_at"), "label": {"multiple": label.get("multiple"), "horizon_years": label.get("horizon_years")},
            "reason": doc.get("reason"), "source": (doc.get("coverage") or {}).get("source"), "statement_coverage": (doc.get("coverage") or {}).get("statement_coverage"),
            "labelled_rows": doc.get("labelled_rows"), "labelled_cohorts": doc.get("labelled_cohorts"), "positives": doc.get("positives"),
            "validation": (doc.get("validation") or {}).get("summary"), "cohorts": (doc.get("validation") or {}).get("cohorts"), "pass_criteria": (doc.get("config") or {}).get("passing")}


def today(db: Any, user_id: Any, *, limit: int = 30) -> dict[str, Any]:
    """Status plus, when a model exists, today's top scores across every NSE/BSE listed stock (the research universe). Cached for 30 minutes."""
    doc = load()
    out = summary(doc)
    if doc is None or "model" not in doc:
        return {**out, "items": [], "as_of": None}
    key = f"{user_id}:{doc.get('built_at')}"
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return {**out, **hit[1]}
    from app.research.multibagger_ml.history import load_db
    from app.research_daily import research_universe
    syms = sorted({i.symbol for i in research_universe(db, user_id)})     # every NSE/BSE listed stock
    hist = load_db(db, symbols=syms, since=date.today() - timedelta(days=420))
    as_of = hist.data_end or date.today()
    items = score_history(doc, hist, as_of)
    body = {"items": items[:limit], "scored": len(items), "universe": len(syms), "as_of": as_of.isoformat()}
    with _LOCK:
        _CACHE[key] = (time.time(), body)
    return {**out, **body}
