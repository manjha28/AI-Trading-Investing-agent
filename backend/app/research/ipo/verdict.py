"""The IPO verdict, built from layers: demand (category bids), the offer document, the issue itself, the market, and the trained model. Each layer adds or takes away
points and says why; the total gives Apply, Apply small or Skip. The model is one layer, and it counts only once it has passed its yearly tests: until then its
reading is shown and given no points. Pure functions on numbers the caller read; nothing here fetches anything. Decision support, not investment advice."""
from __future__ import annotations

from typing import Any

from app.research.ipo.config import DEFAULT, IpoConfig

LAYER_ORDER = ("demand", "document", "issue", "market", "model")
LABELS = {"demand": "Demand (category bids)", "document": "Offer document", "issue": "The issue", "market": "Market mood", "model": "Trained model"}


def _x(v: float | None) -> str:
    return "—" if v is None else (f"{v:.0f}x" if v >= 100 else f"{v:.2f}x")


def _layer(key: str, points: int | None, text: str, *, counted: bool = True) -> dict[str, Any]:
    """points None: the layer could not be judged (its data is missing). counted False: shown, but given no points."""
    return {"key": key, "label": LABELS[key], "points": points if counted else 0 if points is not None else None, "counted": counted and points is not None,
            "text": text}


def demand(cats: dict[str, Any] | None, *, final: bool, cfg: IpoConfig = DEFAULT) -> tuple[dict[str, Any], bool]:
    """The demand layer and whether it is a hard Skip (weak final bids)."""
    L = cfg.layers

    def t(k: str) -> float | None:
        v = ((cats or {}).get(k) or {}).get("times")
        return float(v) if isinstance(v, (int, float)) else None
    qib, total, nii, retail = t("qib"), t("total"), t("nii"), t("retail")
    if qib is None and total is None:
        return _layer("demand", None, "No category bids stored yet."), False
    seen = f"QIB {_x(qib)}, NII {_x(nii)}, retail {_x(retail)}, total {_x(total)}"
    weak = (qib is not None and qib < L.weak_times) or (total is not None and total < L.weak_times)
    if weak:
        if final:
            return _layer("demand", -2, f"Weak demand: {seen}."), True
        return _layer("demand", -1, f"Weak so far: {seen}. Big institutions usually bid on the last day, so this is an early reading."), False
    if qib is not None and total is not None and qib >= L.strong_qib and total >= L.strong_total:
        return _layer("demand", 2, f"Strong demand: {seen} (strong is QIB at least {L.strong_qib:g}x and total at least {L.strong_total:g}x)."), False
    if qib is not None and total is not None and qib >= L.fair_qib and total >= L.fair_total:
        return _layer("demand", 1, f"Fair demand: {seen}."), False
    return _layer("demand", 0, f"Middling demand: {seen}."), False


def document(flags: list[dict[str, Any]] | None, kind: str | None, cfg: IpoConfig = DEFAULT) -> tuple[dict[str, Any], int]:
    """The offer-document layer and the number of red flags."""
    if flags is None:
        return _layer("document", None, "The offer document has not been read yet."), 0
    reds = [f for f in flags if f.get("level") == "red"]
    goods = [f for f in flags if f.get("level") == "good"]
    ambers = [f for f in flags if f.get("level") == "amber"]
    name = {"rhp": "red herring prospectus", "prospectus": "prospectus", "drhp": "draft (DRHP)"}.get(kind or "", "offer document")
    counts = f"{len(reds)} red, {len(ambers)} amber, {len(goods)} good in the {name}"
    if len(reds) >= 2:
        return _layer("document", -2, f"{counts}: " + "; ".join(str(f.get("text", "")).rstrip(".") for f in reds[:2]) + "."), len(reds)
    if reds:
        return _layer("document", -1, f"{counts}: {str(reds[0].get('text', '')).rstrip('.')}."), 1
    if len(goods) >= cfg.layers.doc_good_points:
        return _layer("document", 1, f"{counts}, no red flag."), 0
    return _layer("document", 0, f"{counts}."), 0


def issue_layer(ofs_share_pct: float | None, cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    if ofs_share_pct is None:
        return _layer("issue", None, "How much is new money and how much is existing holders selling is not known yet.")
    if ofs_share_pct >= cfg.layers.ofs_heavy_pct:
        return _layer("issue", -1, f"{round(ofs_share_pct)}% of the offer is existing holders selling; the company gets little new money.")
    return _layer("issue", 0, f"{round(100 - ofs_share_pct)}% of the offer is new money for the company.")


def market(avg_gain_pct: float | None, listings: int, nifty_30d_pct: float | None, cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    L = cfg.layers
    parts: list[str] = []
    pts = 0
    known = False
    if avg_gain_pct is not None and listings >= L.market_min_listings:
        known = True
        parts.append(f"the last {listings} listings closed {avg_gain_pct:+.1f}% on average on their first day")
        pts += 1 if avg_gain_pct >= L.market_good_pct else -1 if avg_gain_pct < L.market_bad_pct else 0
    if nifty_30d_pct is not None:
        known = True
        parts.append(f"NIFTY 50 {nifty_30d_pct:+.1f}% over the 30 days before bidding")
        if nifty_30d_pct <= L.nifty_bad_pct:
            pts -= 1
    if not known:
        return _layer("market", None, f"Fewer than {L.market_min_listings} recent listings are checked against NSE's prices, and NIFTY's last 30 days are not stored.")
    pts = max(-1, min(1, pts))
    text = "; ".join(parts)
    return _layer("market", pts, text[0].upper() + text[1:] + ".")


def model_layer(state: str, p_higher: float | None, cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    if p_higher is None:
        return _layer("model", None, "No model reading: it needs the category bids and a trained model." if state != "not_trained"
                      else "Not trained yet: too few past issues with bids and checked listing prices are stored.")
    pct = round(p_higher * 100)
    pts = 1 if p_higher >= cfg.decision.apply_p else -1 if p_higher < cfg.layers.ml_skip_p else 0
    if state != "passed":
        return _layer("model", pts, f"Chance of listing higher {pct}%. Learning mode: it has not passed its yearly tests, so it is shown and not counted.", counted=False)
    return _layer("model", pts, f"Chance of listing higher {pct}% (counts +1 at {round(cfg.decision.apply_p * 100)}% or more, -1 below {round(cfg.layers.ml_skip_p * 100)}%).")


def combine(layers: list[dict[str, Any]], *, hard_skip: bool, red_flags: int, cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    """The verdict from the layers. No verdict while demand is unknown: bids are what a verdict needs first."""
    by = {x["key"]: x for x in layers}
    score = sum(x["points"] for x in layers if x["counted"])
    out: dict[str, Any] = {"verdict": None, "score": score, "reasons": []}
    if not by.get("demand") or by["demand"]["points"] is None:
        out["reasons"].append("No verdict until bidding opens: demand is the layer the verdict needs first. The other layers below are shown already.")
        return out
    L = cfg.layers
    if hard_skip:
        out["verdict"] = "skip"
        out["reasons"].append("Skip: final bids are weak, and weak demand outweighs every other layer.")
    elif score >= L.apply_points and red_flags == 0:
        out["verdict"] = "apply"
        out["reasons"].append(f"Apply: the layers add up to {score:+d} (Apply needs {L.apply_points:+d} or more and no red flag in the document).")
    elif score >= L.apply_points:
        out["verdict"] = "apply_small"
        out["reasons"].append(f"Apply small: the layers add up to {score:+d}, but the document has a red flag.")
    elif score >= L.small_points:
        out["verdict"] = "apply_small"
        out["reasons"].append(f"Apply small: the layers add up to {score:+d} (Apply small from {L.small_points:+d}, Apply from {L.apply_points:+d}).")
    else:
        out["verdict"] = "skip"
        out["reasons"].append(f"Skip: the layers add up to {score:+d} (Apply small needs {L.small_points:+d} or more).")
    if by.get("document", {}).get("points") is None:
        out["reasons"].append("The offer document is not read yet, so the verdict rests on the other layers.")
    return out


def score_range() -> tuple[int, int]:
    """Lowest and highest total the layers can give (demand -2..+2, document -2..+1, issue -1..0, market -1..+1, model -1..+1)."""
    return -7, 5
