"""The apply-or-skip model: a chance of listing above the issue price (logistic) and an expected listing gain (ridge), from category bids, issue size, the market's
month before opening, rule-change switches, and what code read in the offer document.

Tested year by year (config.Tests): each test year is predicted by a model trained only on issues that listed before it, and compared with the simple rule. The model is
``passed`` only if it clears the frozen mark in every test year; otherwise it is ``learning`` and its verdicts are for reading only. Missing inputs are filled with the
training median and flagged by a 0/1 'missing' column; a row with no category bids is never scored."""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.research.ipo import config as C
from app.research.ml_scanner.logistic import LogisticModel, fit_logistic, roc_auc

MODEL_PATH = Path(__file__).with_name("model.json")
SERVER_MODEL_PATH = Path(__file__).parents[2] / "services" / "var" / "ipo_model.json"   # trained on the server by deploy/vm/build-ipo-history.sh; wins over the repo copy

SUBS = ("qib", "nii", "retail", "total")
BASE_FEATURES = ("log_qib", "log_nii", "log_retail", "log_total", "log_size_cr", "nifty_30d_pct", "nii_split", "t3_listing", "anchor_40",
                 "doc_red", "doc_amber", "doc_good", "rev_cagr_pct", "loss_latest", "issue_pe", "layer_points")
MISSING_GROUPS = {"size_missing": ("log_size_cr",), "market_missing": ("nifty_30d_pct",), "doc_missing": ("doc_red", "doc_amber", "doc_good"),
                  "fin_missing": ("rev_cagr_pct", "loss_latest", "issue_pe"), "verdict_missing": ("layer_points",)}
FEATURES = BASE_FEATURES + tuple(MISSING_GROUPS)
# The inputs of a model file saved before it listed its own features (model 0.1): such a file is read with exactly these.
LEGACY_FEATURES = ("log_qib", "log_nii", "log_retail", "log_total", "log_size_cr", "nifty_30d_pct", "nii_split", "t3_listing", "anchor_40",
                   "doc_red", "doc_amber", "doc_good", "rev_cagr_pct", "loss_latest", "issue_pe", "size_missing", "market_missing", "doc_missing", "fin_missing")


def _log1p(v: Any) -> float:
    return math.log1p(float(v)) if v is not None and not (isinstance(v, float) and math.isnan(v)) and float(v) >= 0 else float("nan")


def feature_row(*, categories: dict[str, Any], open_date: date | None, size_cr: Decimal | None, nifty_30d_pct: float | None, analysis: dict[str, Any] | None) -> dict[str, float]:
    """One issue's raw features (NaN where unknown). ``analysis``: {'flags': [...], 'facts': {'derived': {...}}} of the latest offer document, or None."""
    def times(cat: str) -> Any:
        return (categories.get(cat) or {}).get("times")
    row: dict[str, float] = {"log_qib": _log1p(times("qib")), "log_nii": _log1p(times("nii")), "log_retail": _log1p(times("retail")), "log_total": _log1p(times("total"))}
    row["log_size_cr"] = math.log(float(size_cr)) if size_cr is not None and size_cr > 0 else float("nan")
    row["nifty_30d_pct"] = float(nifty_30d_pct) if nifty_30d_pct is not None else float("nan")
    row["nii_split"] = float(open_date >= C.NII_SPLIT) if open_date else float("nan")
    row["t3_listing"] = float(open_date >= C.T3_LISTING) if open_date else float("nan")
    row["anchor_40"] = float(open_date >= C.ANCHOR_40) if open_date else float("nan")
    if analysis is not None:
        levels = [f.get("level") for f in analysis.get("flags") or []]
        row["doc_red"], row["doc_amber"], row["doc_good"] = float(levels.count("red")), float(levels.count("amber")), float(levels.count("good"))
        d = (analysis.get("facts") or {}).get("derived") or {}
        row["rev_cagr_pct"] = float(d["revenue_cagr_pct"]) if d.get("revenue_cagr_pct") is not None else float("nan")
        row["loss_latest"] = float(bool(d["loss_latest_year"])) if d.get("loss_latest_year") is not None else float("nan")
        row["issue_pe"] = float(d["issue_pe"]) if d.get("issue_pe") is not None else float("nan")
    else:
        for k in ("doc_red", "doc_amber", "doc_good", "rev_cagr_pct", "loss_latest", "issue_pe"):
            row[k] = float("nan")
    row["layer_points"] = float("nan")       # set by the caller from our verdict's other layers (service.verdict_for, track records)
    return row


def has_bids(row: dict[str, float] | pd.Series) -> bool:
    return not math.isnan(row["log_total"]) and not (math.isnan(row["log_qib"]) and math.isnan(row["log_retail"]))


def rule_score(df: pd.DataFrame, cfg: C.IpoConfig = C.DEFAULT) -> np.ndarray:
    qib = np.expm1(df["log_qib"].to_numpy(dtype=float))
    tot = np.expm1(df["log_total"].to_numpy(dtype=float))
    return ((np.nan_to_num(qib, nan=-1) >= cfg.rule.min_qib_times) & (np.nan_to_num(tot, nan=-1) >= cfg.rule.min_total_times)).astype(float)


def _split(features: list[str] | tuple[str, ...]) -> tuple[list[str], list[str]]:
    return [f for f in features if f in BASE_FEATURES], [f for f in features if f in MISSING_GROUPS]


def _prepared(df: pd.DataFrame, medians: dict[str, float], features: list[str] | tuple[str, ...] = FEATURES) -> np.ndarray:
    base, groups = _split(features)
    X = df[base].astype(float).copy()
    out = pd.DataFrame(index=df.index)
    for g in groups:
        out[g] = df[list(MISSING_GROUPS[g])].astype(float).isna().any(axis=1).astype(float)
    for c in base:
        X[c] = X[c].fillna(medians.get(c, 0.0))
    return np.hstack([X.to_numpy(dtype=float), out.to_numpy(dtype=float)])


def active_features(df: pd.DataFrame, cfg: C.IpoConfig = C.DEFAULT) -> list[str]:
    """The features known for enough training issues to learn from (config.ModelSettings.min_known_rows), with the missing flag of each group
    that keeps at least one of them. A feature almost never known in training (say, offer-document counts while past documents were not read)
    would otherwise get a weight from a handful of issues and swing every new issue that has it."""
    base = [c for c in BASE_FEATURES if c in df.columns and int(df[c].astype(float).notna().sum()) >= cfg.model.min_known_rows]
    groups = [g for g, cols in MISSING_GROUPS.items() if any(c in base for c in cols)]
    return base + groups


def _medians(df: pd.DataFrame) -> dict[str, float]:
    out = {}
    for c in BASE_FEATURES:
        m = df[c].astype(float).median() if c in df.columns else float("nan")
        out[c] = 0.0 if pd.isna(m) else float(m)
    return out


def _fit_gain(X: np.ndarray, y: np.ndarray, l2: float) -> dict[str, Any]:
    mean, std = X.mean(axis=0), X.std(axis=0)
    std = np.where(std > 0, std, 1.0)
    Xs = np.hstack([np.ones((len(X), 1)), (X - mean) / std])
    pen = np.eye(Xs.shape[1]) * l2
    pen[0, 0] = 0
    beta = np.linalg.solve(Xs.T @ Xs + pen, Xs.T @ y)
    return {"coef": beta.tolist(), "mean": mean.tolist(), "std": std.tolist()}


def _predict_gain(g: dict[str, Any], X: np.ndarray) -> np.ndarray:
    mean, std, coef = np.array(g["mean"]), np.array(g["std"]), np.array(g["coef"])
    return np.hstack([np.ones((len(X), 1)), (X - mean) / std]) @ coef


def fit(train: pd.DataFrame, cfg: C.IpoConfig = C.DEFAULT) -> dict[str, Any]:
    med = _medians(train)
    features = active_features(train, cfg)
    X = _prepared(train, med, features)
    y = train["y"].to_numpy(dtype=float)
    m = fit_logistic(X, y, l2=cfg.model.l2)
    lo, hi = cfg.model.gain_clip
    g = _fit_gain(X, np.clip(train["gain_pct"].to_numpy(dtype=float), lo, hi), cfg.model.gain_l2)
    return {"coef": m.coef.tolist(), "mean": m.feature_mean.tolist(), "std": m.feature_std.tolist(), "medians": med, "gain": g,
            "features": features, "max_z": cfg.model.max_z}


def predict(params: dict[str, Any], df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Chance of listing higher and expected gain. Each input is held within max_z training standard deviations of its training mean, so an issue
    far outside what the model was trained on gets the edge of what it learned, not an extrapolated 0% or 100%."""
    X = _prepared(df, params["medians"], params.get("features") or LEGACY_FEATURES)
    mean, std = np.array(params["mean"]), np.array(params["std"])
    z = float(params.get("max_z") or C.DEFAULT.model.max_z)
    X = np.clip(X, mean - z * std, mean + z * std)
    m = LogisticModel(coef=np.array(params["coef"]), feature_mean=mean, feature_std=std)
    return m.predict_proba(X), _predict_gain(params["gain"], X)


def walk_forward(df: pd.DataFrame, cfg: C.IpoConfig = C.DEFAULT) -> dict[str, Any]:
    years: list[dict[str, Any]] = []
    for yr in cfg.tests.test_years:
        start = pd.Timestamp(date(yr, 1, 1))
        train = df[df["listed_on"] < start]
        test = df[(df["listed_on"] >= start) & (df["listed_on"] < pd.Timestamp(date(yr + 1, 1, 1)))]
        entry: dict[str, Any] = {"year": yr, "train_rows": int(len(train)), "test_rows": int(len(test)),
                                 "test_listed_higher": int(test["y"].sum()) if len(test) else 0}
        if len(train) < cfg.tests.min_train_rows or len(test) < cfg.tests.min_test_rows or test["y"].nunique() < 2 or train["y"].nunique() < 2:
            entry["status"] = "too_few"
            years.append(entry)
            continue
        params = fit(train, cfg)
        p, gain = predict(params, test)
        y = test["y"].to_numpy(dtype=int)
        auc = float(roc_auc(y, p))
        rule = rule_score(test, cfg)
        rule_auc = float(roc_auc(y, rule)) if len(set(rule.tolist())) > 1 else 0.5
        picks = p >= cfg.decision.apply_p
        entry.update({"status": "tested", "auc": round(auc, 3), "rule_auc": round(rule_auc, 3),
                      "base_rate": round(float(y.mean()), 3), "apply_picks": int(picks.sum()),
                      "apply_hit_rate": round(float(y[picks].mean()), 3) if picks.any() else None,
                      "apply_mean_gain_pct": round(float(test["gain_pct"].to_numpy()[picks].mean()), 1) if picks.any() else None,
                      "all_mean_gain_pct": round(float(test["gain_pct"].mean()), 1),
                      "rule_picks": int(rule.sum()), "rule_hit_rate": round(float(y[rule > 0].mean()), 3) if rule.any() else None,
                      "gain_mae_pct": round(float(np.abs(np.clip(test["gain_pct"].to_numpy(dtype=float), *cfg.model.gain_clip) - gain).mean()), 1)})
        entry["passed"] = bool(auc >= cfg.tests.min_auc and (not cfg.tests.must_beat_rule or auc > rule_auc))
        years.append(entry)
    tested = [y for y in years if y.get("status") == "tested"]
    passed = len(tested) == len(cfg.tests.test_years) and all(y["passed"] for y in tested)
    return {"years": years, "passed": passed,
            "reason": None if passed else ("Every test year needs enough listed issues to test." if len(tested) < len(cfg.tests.test_years)
                                           else "Did not clear the mark in every test year (AUC at least 0.70 and above the simple rule).")}


def train(df: pd.DataFrame, cfg: C.IpoConfig = C.DEFAULT) -> dict[str, Any]:
    """The model document. ``df`` has the raw feature columns, 'y', 'gain_pct' and 'listed_on' (Timestamp); rows without bids are dropped here."""
    df = df[df.apply(has_bids, axis=1)].copy() if len(df) else df
    for c in BASE_FEATURES:                   # a frame built before a feature existed has it as unknown
        if c not in df.columns:
            df[c] = float("nan")
    doc: dict[str, Any] = {"version": C.VERSION, "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "config": cfg.as_dict(), "features": list(FEATURES),
                           "rows": int(len(df)), "listed_higher": int(df["y"].sum()) if len(df) else 0}
    if len(df):
        doc["data_range"] = {"from": df["listed_on"].min().date().isoformat(), "to": df["listed_on"].max().date().isoformat()}
    doc["validation"] = walk_forward(df, cfg) if len(df) else {"years": [], "passed": False, "reason": "No listed issues with category bids are stored yet."}
    if len(df) < cfg.tests.min_train_rows or (len(df) and df["y"].nunique() < 2):
        doc["state"] = "not_trained"
        doc["reason"] = f"Only {len(df)} listed issues with category bids and a listing price are stored; at least {cfg.tests.min_train_rows} are needed."
        return doc
    params = fit(df, cfg)
    doc["model"] = params
    doc["features"] = params["features"]
    doc["left_out"] = [f for f in FEATURES if f not in params["features"]]
    doc["weights"] = sorted(({"feature": f, "weight": round(float(w), 3)} for f, w in zip(params["features"], params["coef"][1:])), key=lambda x: -abs(x["weight"]))
    doc["state"] = "passed" if doc["validation"]["passed"] else "learning"
    return doc


def save(doc: dict[str, Any], path: Path | None = None) -> None:
    (path or MODEL_PATH).write_text(json.dumps(doc, indent=1, default=str))


def load(path: Path | None = None) -> dict[str, Any] | None:
    for p in ([path] if path else [SERVER_MODEL_PATH, MODEL_PATH]):
        try:
            out: dict[str, Any] = json.loads(p.read_text())
            return out
        except (OSError, ValueError):
            continue
    return None


def score(doc: dict[str, Any] | None, row: dict[str, float]) -> dict[str, Any] | None:
    """{'p_higher', 'expected_gain_pct'} for one issue; None when there is no trained model or the issue has no bids yet."""
    if not doc or doc.get("state") not in {"learning", "passed"} or "model" not in doc or not has_bids(row):
        return None
    p, g = predict(doc["model"], pd.DataFrame([{"layer_points": float("nan"), **row}]))
    lo, hi = C.DEFAULT.model.gain_clip
    return {"p_higher": round(float(p[0]), 3), "expected_gain_pct": round(float(np.clip(g[0], lo, hi)), 1)}


def decide(*, p_higher: float | None, expected_gain_pct: float | None, retail_times: float | None, lot_value: Decimal | None, red_flags: int,
           cfg: C.IpoConfig = C.DEFAULT) -> dict[str, Any]:
    """Apply / Apply small / Skip with the reasons, from the model's numbers. The allotment chance for a retail application is about 1 / retail times subscribed (one lot
    per application by lottery when oversubscribed); expected value = chance x expected gain x one lot's value."""
    out: dict[str, Any] = {"verdict": None, "allotment_chance": None, "expected_value": None, "reasons": []}
    if retail_times is not None and retail_times > 0:
        out["allotment_chance"] = round(min(1.0, 1.0 / retail_times), 4)
    if out["allotment_chance"] is not None and expected_gain_pct is not None and lot_value is not None:
        ev = Decimal(str(round(out["allotment_chance"] * expected_gain_pct / 100.0, 6))) * lot_value
        out["expected_value"] = format(ev.quantize(Decimal("1")), "f")
    if p_higher is None:
        out["reasons"].append("No model score yet (needs category bids and a trained model).")
        return out
    ev_pos = out["expected_value"] is not None and Decimal(out["expected_value"]) > 0
    pct, apply_pct, small_pct = round(p_higher * 100), round(cfg.decision.apply_p * 100), round(cfg.decision.small_p * 100)
    strong = p_higher >= cfg.decision.apply_p
    if strong and red_flags == 0 and ev_pos:
        out["verdict"] = "apply"
        out["reasons"].append(f"Chance of listing higher {pct}% (Apply needs {apply_pct}%) and the expected value is above zero.")
    elif strong and red_flags > 0:
        out["verdict"] = "apply_small"
        out["reasons"].append(f"Demand is strong ({pct}%), but the document has {red_flags} red flag{'s' if red_flags > 1 else ''}.")
    elif strong:
        out["verdict"] = "apply_small"
        out["reasons"].append(f"Chance of listing higher {pct}%, but the expected value is not above zero or cannot be worked out (lot value or retail demand unknown).")
    elif p_higher >= cfg.decision.small_p:
        out["verdict"] = "apply_small"
        out["reasons"].append(f"Chance of listing higher {pct}%, between {small_pct}% and {apply_pct}%.")
    else:
        out["verdict"] = "skip"
        out["reasons"].append(f"Chance of listing higher {pct}%, below {small_pct}%.")
    return out
