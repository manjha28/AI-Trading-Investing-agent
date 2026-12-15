"""The IPO verdict, built from layers: demand (category bids), the offer document, the issue itself, the market, and the trained model. Each layer adds or takes away
points and says why; the total gives Apply, Apply small or Skip. The model is one layer, and it counts only once it has passed its yearly tests: until then its
reading is shown and given no points. Pure functions on numbers the caller read; nothing here fetches anything. Decision support, not investment advice."""
from __future__ import annotations

from typing import Any

from app.research.ipo.config import DEFAULT, IpoConfig
from app.research.ipo.quality import doc_points

LAYER_ORDER = ("demand", "document", "issue", "market", "model")
LABELS = {"demand": "Demand (category bids)", "document": "Offer document", "issue": "The issue", "market": "Market mood", "model": "Trained model"}
# The points each layer can give, lowest and highest. The page draws each layer's points on its own range, so the weighting is visible.
RANGES = {"demand": (-2, 2), "document": (-2, 1), "issue": (-1, 0), "market": (-1, 1), "model": (-1, 1)}


def _x(v: float | None) -> str:
    return "—" if v is None else (f"{v:.0f}x" if v >= 100 else f"{v:.2f}x")


def _layer(key: str, points: int | None, text: str, *, counted: bool = True, span: tuple[int, int] | None = None) -> dict[str, Any]:
    """points None: the layer could not be judged (its data is missing). counted False: shown, but given no points (``reading`` keeps what it would give).
    ``span``: the points the layer can give right now, when narrower than its full range (an early demand reading)."""
    lo, hi = span or RANGES[key]
    return {"key": key, "label": LABELS[key], "points": points if counted else 0 if points is not None else None, "counted": counted and points is not None,
            "reading": points, "min": lo, "max": hi, "full_min": RANGES[key][0], "full_max": RANGES[key][1], "text": text}


def _judge(qib: float | None, total: float | None, L: Any) -> int:
    if (qib is not None and qib < L.weak_times) or (total is not None and total < L.weak_times):
        return -2
    if qib is not None and total is not None and qib >= L.strong_qib and total >= L.strong_total:
        return 2
    if qib is not None and total is not None and qib >= L.fair_qib and total >= L.fair_total:
        return 1
    return 0


def demand(cats: dict[str, Any] | None, *, final: bool, cfg: IpoConfig = DEFAULT, phase: dict[str, Any] | None = None,
           projection: dict[str, Any] | None = None) -> tuple[dict[str, Any], bool]:
    """The demand layer and whether it is a hard Skip (weak closing bids). ``final``: the reading is in the closing window (the last bidding day from 3 PM, or
    the closing numbers) and counts in full. Before that the reading never takes points away: with a projection (bidphase.project) it is judged on the
    projected closing numbers and adds at most DayWise.early_max_points; without one it adds nothing."""
    L = cfg.layers

    def t(k: str) -> float | None:
        v = ((cats or {}).get(k) or {}).get("times")
        return float(v) if isinstance(v, (int, float)) else None
    qib, total, nii, retail = t("qib"), t("total"), t("nii"), t("retail")
    if qib is None and total is None:
        return _layer("demand", None, "No category bids stored yet."), False
    seen = f"QIB {_x(qib)}, NII {_x(nii)}, retail {_x(retail)}, total {_x(total)}"
    if final:
        pts = _judge(qib, total, L)
        if pts == -2:
            return _layer("demand", -2, f"Weak demand: {seen}."), True
        if pts == 2:
            return _layer("demand", 2, f"Strong demand: {seen} (strong is QIB at least {L.strong_qib:g}x and total at least {L.strong_total:g}x)."), False
        if pts == 1:
            return _layer("demand", 1, f"Fair demand: {seen}."), False
        return _layer("demand", 0, f"Middling demand: {seen}."), False
    when = (phase or {}).get("label") or "Early reading"
    left = (phase or {}).get("days_left")
    if projection and projection.get("available"):
        f = projection["final"]
        q, tt = (f.get("qib") or {}), (f.get("total") or {})
        pts = _judge(q.get("median"), tt.get("median"), L)
        cap = cfg.daywise.early_max_points
        pts = max(0, min(cap, pts))
        days = "the last day" if left == 0 else f"{left} bidding day{'s' if left != 1 else ''} left"
        proj = []
        if q:
            proj.append(f"QIB near {_x(q['median'])} ({_x(q['low'])} to {_x(q['high'])})")
        if tt:
            proj.append(f"total near {_x(tt['median'])} ({_x(tt['low'])} to {_x(tt['high'])})")
        text = (f"{when}: {seen} so far. The {projection['neighbours']} past issues that stood nearest to this with {days} closed at " + " and ".join(proj)
                + f". Early reading: it can add up to +{cap} and does not count against the issue until 3 PM on the last day.")
        return _layer("demand", pts, text, span=(0, cap)), False
    why = f" {projection['reason']}" if projection and projection.get("reason") else ""
    return _layer("demand", 0, f"{when}: {seen} so far. Early reading: big institutions mostly bid on the last day, so it does not count for or against the issue "
                              f"until 3 PM on the last day.{why}", span=(0, 0)), False


def document(flags: list[dict[str, Any]] | None, kind: str | None, cfg: IpoConfig = DEFAULT, *, quality: dict[str, Any] | None = None) -> tuple[dict[str, Any], int]:
    """The offer-document layer and the number of red flags. With a business quality score (quality.py) the points come from the score; without one, from
    the flags."""
    if flags is None:
        return _layer("document", None, "The offer document has not been read yet."), 0
    reds = [f for f in flags if f.get("level") == "red"]
    goods = [f for f in flags if f.get("level") == "good"]
    ambers = [f for f in flags if f.get("level") == "amber"]
    name = {"rhp": "red herring prospectus", "prospectus": "prospectus", "drhp": "draft (DRHP)"}.get(kind or "", "offer document")
    counts = f"{len(reds)} red, {len(ambers)} amber, {len(goods)} good in the {name}"
    if quality and quality.get("score") is not None:
        pts = doc_points(quality, cfg)
        Q = cfg.quality
        return _layer("document", pts, f"Business quality {quality['score']}/100 ({quality['band']}) from the {name}; {counts}. Counts +1 from {Q.doc_plus}, "
                                       f"0 from {Q.doc_zero}, -1 from {Q.doc_minus}, -2 below."), len(reds)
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
        parts.append(f"the last {listings} listings of the past year closed {avg_gain_pct:+.1f}% on average on their first day")
        pts += 1 if avg_gain_pct >= L.market_good_pct else -1 if avg_gain_pct < L.market_bad_pct else 0
    if nifty_30d_pct is not None:
        known = True
        parts.append(f"NIFTY 50 {nifty_30d_pct:+.1f}% over the 30 days before bidding")
        if nifty_30d_pct <= L.nifty_bad_pct:
            pts -= 1
    if not known:
        return _layer("market", None, f"Fewer than {L.market_min_listings} listings from the past year are checked against NSE's prices, and NIFTY's last 30 days are not stored.")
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


def other_points(layers: list[dict[str, Any]]) -> float | None:
    """The points of the counted layers other than the model, which the model takes as one input (it learns from the verdict record how far these points held
    up). None while demand is unknown, as no verdict is given then."""
    by = {x["key"]: x for x in layers}
    if not by.get("demand") or by["demand"]["points"] is None:
        return None
    return float(sum(x["points"] for x in layers if x["counted"] and x["key"] != "model"))


def combine(layers: list[dict[str, Any]], *, hard_skip: bool, red_flags: int, cfg: IpoConfig = DEFAULT) -> dict[str, Any]:
    """The verdict from the layers. No verdict while demand is unknown: bids are what a verdict needs first."""
    by = {x["key"]: x for x in layers}
    score = sum(x["points"] for x in layers if x["counted"])
    out: dict[str, Any] = {"verdict": None, "score": score, "reasons": [], "thresholds": thresholds(cfg)}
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


def aim(verdict: str | None, quality: dict[str, Any] | None, cfg: IpoConfig = DEFAULT) -> dict[str, Any] | None:
    """For an Apply or Apply small: whether to hold after listing (business quality at least Quality.hold) or apply for the listing gain only."""
    if verdict not in {"apply", "apply_small"}:
        return None
    s = (quality or {}).get("score")
    if s is not None and s >= cfg.quality.hold:
        return {"key": "hold", "text": f"Apply to hold: business quality {s}/100 (holding needs {cfg.quality.hold} or more)."}
    if s is None:
        return {"key": "listing_gain", "text": "Apply for the listing gain: the business quality score is not known yet, so holding is not suggested."}
    return {"key": "listing_gain", "text": f"Apply for the listing gain: business quality {s}/100 is below {cfg.quality.hold}, so holding is not suggested."}


def thresholds(cfg: IpoConfig = DEFAULT) -> dict[str, int]:
    """The totals where the verdict changes: Apply small from ``apply_small``, Apply from ``apply`` (and no red flag)."""
    return {"apply_small": cfg.layers.small_points, "apply": cfg.layers.apply_points}


def score_range() -> tuple[int, int]:
    """Lowest and highest total the layers can give (demand -2..+2, document -2..+1, issue -1..0, market -1..+1, model -1..+1)."""
    return -7, 5
