"""The business quality score: how good the company looks as a business, 0 to 100, from its offer document. Separate from the listing-day outlook, which
rests on bids and the market; this one says whether the company is worth holding.

Seven parts, each with fixed points (config.Quality and the bands below, set before any result was seen):
  growth (20)      revenue growth a year over the years shown, less 5 when revenue fell in the latest year
  profit (20)      no loss in any year shown, and the latest profit margin
  debt (15)        borrowings against net worth in the latest year
  returns (15)     return on net worth in the latest year
  price (15)       the issue's P/E (upper band / diluted EPS) against the median P/E of the listed peers the document names, from the app's stored valuations
  money use (5)    how much of the offer is new money for the company, less 2 when repaying loans is the main use
  governance (10)  10, less points for each checked finding: proceedings against promoters or directors, auditor remarks, negative operating cash flow,
                   pledged promoter shares, large related-party dealings, customer concentration, shares issued well below the offer price, pending approvals
Every number comes from code reading the document's own tables (documents.py) or from a reader answer whose quote was found on its page; a part whose inputs
are missing is left out, and the score is the points earned over the points of the parts known. No score when the known parts are worth fewer than
Quality.min_known_points or growth and profit are not both known. Decision support, not investment advice."""
from __future__ import annotations

from typing import Any

from app.research.ipo import documents as D
from app.research.ipo.config import DEFAULT, IpoConfig

GOVERNANCE = {"criminal_or_regulatory_against_promoters": 5, "auditor_remarks": 4, "negative_operating_cash_flow": 3, "promoter_pledge": 3,
              "related_party_large": 2, "customer_concentration": 2, "supplier_concentration": 2, "recent_allotment_below_price": 2, "pending_approvals": 1}
GOV_TEXT = {"criminal_or_regulatory_against_promoters": "proceedings against promoters or directors", "auditor_remarks": "auditor remarks",
            "negative_operating_cash_flow": "negative operating cash flow", "promoter_pledge": "pledged promoter shares",
            "related_party_large": "large related-party dealings", "customer_concentration": "a few customers bring most revenue",
            "supplier_concentration": "a few suppliers provide most of the key materials or services",
            "recent_allotment_below_price": "shares issued recently well below the offer price", "pending_approvals": "approvals still pending"}
LABELS = {"growth": "Growth", "profit": "Profit", "debt": "Debt", "returns": "Returns", "price": "Price against peers", "money_use": "Use of the money",
          "governance": "Governance"}

# A yes/no governance question with a sibling question asking to quote the actual percentage, and the threshold reader.py's yes/no wording asks about.
_CONCENTRATION_QIDS = {"customer_concentration": "customer_concentration_pct", "supplier_concentration": "supplier_concentration_pct",
                        "related_party_large": "related_party_pct"}


def _pct_quoted(qid: str, answers: dict[str, Any]) -> float | None:
    pct_qid = _CONCENTRATION_QIDS.get(qid)
    if pct_qid is None:
        return None
    a = answers.get(pct_qid) or {}
    if not a.get("verified"):
        return None
    pct = D.pct_from_quote(a.get("quote") or "")
    return float(pct) if pct is not None else None


def _governance_loss(qid: str, answers: dict[str, Any], base_pts: int, cfg: IpoConfig) -> int:
    """GOVERNANCE[qid]'s points lost: graded by the quoted percentage (code-parsed from a reader-verified quote) when there is one, else the flat rate."""
    pct = _pct_quoted(qid, answers)
    if pct is None:
        return base_pts
    Q = cfg.quality
    threshold = Q.related_party_threshold_pct if qid == "related_party_large" else Q.concentration_threshold_pct
    ratio = pct / threshold
    if ratio >= Q.severity_ratio_severe:
        return base_pts + 2
    if ratio >= Q.severity_ratio_full:
        return base_pts + 1
    return max(1, base_pts - 1)


def _gov_text(qid: str, answers: dict[str, Any]) -> str:
    pct = _pct_quoted(qid, answers)
    return f"{GOV_TEXT[qid]} ({pct:g}%)" if pct is not None else GOV_TEXT[qid]


def _part(key: str, points: int, max_points: int, text: str, page: int | None = None) -> dict[str, Any]:
    return {"key": key, "label": LABELS[key], "points": max(0, min(points, max_points)), "max": max_points, "text": text, "page": page}


def _missing(key: str, max_points: int, text: str) -> dict[str, Any]:
    return {"key": key, "label": LABELS[key], "points": None, "max": max_points, "text": text, "page": None}


def score(facts: dict[str, Any] | None, answers: dict[str, Any] | None, *, ofs_share_pct: float | None = None, peer_pe_median: float | None = None,
          peers_with_pe: int = 0, kind: str | None = None, cfg: IpoConfig = DEFAULT) -> dict[str, Any] | None:
    """{"score", "band", "parts", "known_points", "document_kind", "reason"}; None when no document has been read."""
    if facts is None:
        return None
    Q = cfg.quality
    d = (facts or {}).get("derived") or {}
    fin = (facts or {}).get("financials") or {}
    answers = answers or {}
    rev_page = (fin.get("revenue") or {}).get("page")
    pat_page = (fin.get("pat") or {}).get("page")
    parts: list[dict[str, Any]] = []

    cagr = d.get("revenue_cagr_pct")
    if cagr is None:
        parts.append(_missing("growth", 20, "Revenue for two or more full years was not read from the document."))
    else:
        pts = 20 if cagr >= 25 else 15 if cagr >= 15 else 10 if cagr >= 8 else 5 if cagr >= 0 else 0
        fell = bool(d.get("revenue_fell_last_year"))
        parts.append(_part("growth", pts - (5 if fell else 0), 20, f"Revenue grew {cagr}% a year ({d.get('revenue_cagr_years')})"
                           + (", but fell in the latest year." if fell else "."), rev_page))

    if d.get("loss_in_any_year") is None:
        parts.append(_missing("profit", 20, "Profit for the years shown was not read from the document."))
    elif d.get("loss_latest_year"):
        parts.append(_part("profit", 0, 20, "Loss in the latest full year.", pat_page))
    elif d.get("core_loss_latest_year"):
        parts.append(_part("profit", 2, 20, "The latest year's profit comes from one-off items or tax credits; before them it was a loss.", pat_page))
    elif (d.get("tax_credit_share_pct") or 0) >= 50:
        parts.append(_part("profit", 4, 20, f"{d['tax_credit_share_pct']}% of the latest year's profit is a tax credit, not earnings from the business.", pat_page))
    elif d.get("loss_in_any_year") or d.get("core_loss_years"):
        parts.append(_part("profit", 6, 20, "Profitable in the latest year, with a loss in an earlier year shown"
                           + (" before one-off items and tax." if not d.get("loss_in_any_year") else "."), pat_page))
    else:
        m = d.get("pat_margin_pct")
        cash_gap = bool(d.get("pat_not_cash_backed"))
        pts = (12 if m is None else 20 if m >= 15 else 16 if m >= 8 else 12 if m >= 3 else 8) - (6 if cash_gap else 0)
        text = "Profitable in every year shown (margin not read)." if m is None else f"Profitable in every year shown; {m}% net margin in the latest year."
        if cash_gap:
            text += " But operating cash flow in the latest year does not back the profit shown."
        parts.append(_part("profit", pts, 20, text, pat_page))

    dnw = d.get("debt_to_net_worth")
    if dnw is None:
        parts.append(_missing("debt", 15, "Borrowings and net worth for the same year were not read."))
    else:
        pts = 15 if dnw < 0.25 else 11 if dnw < 0.75 else 6 if dnw < 1.5 else 3 if dnw <= 2 else 0
        parts.append(_part("debt", pts, 15, f"Borrowings are {dnw} times net worth.", (fin.get("borrowings") or {}).get("page")))

    roe = d.get("roe_pct")
    if roe is None:
        parts.append(_missing("returns", 15, "Profit and net worth for the same year were not read."))
    else:
        pts = 15 if roe >= 25 else 11 if roe >= 15 else 7 if roe >= 10 else 3 if roe >= 0 else 0
        parts.append(_part("returns", pts, 15, f"Return on net worth {roe}% in the latest year.", pat_page))

    pe = d.get("issue_pe_post") or d.get("issue_pe")
    on = " on the shares after the issue" if d.get("issue_pe_post") else ""
    if pe is None:
        parts.append(_missing("price", 15, "The issue's P/E is not known (no positive diluted EPS read, or no price band yet)."))
    elif peer_pe_median is None or peer_pe_median <= 0:
        parts.append(_missing("price", 15, f"Issue P/E {pe}{on}; the listed peers' P/E is not stored, so the price is not compared."))
    else:
        ratio = pe / peer_pe_median
        pts = 15 if ratio <= 0.8 else 12 if ratio <= 1.0 else 8 if ratio <= 1.25 else 4 if ratio <= 1.6 else 0
        parts.append(_part("price", pts, 15, f"Issue P/E {pe}{on} against a median of {round(peer_pe_median, 1)} for {peers_with_pe} listed peers named in the document."))

    offer = (facts or {}).get("offer") or {}
    ofs = 100.0 if (offer.get("ofs_only") or {}).get("value") else 0.0 if (offer.get("fresh_only") or {}).get("value") else ofs_share_pct
    if ofs is None:
        parts.append(_missing("money_use", 5, "How much of the offer is new money is not known."))
    else:
        pts = 0 if ofs >= 100 else 1 if ofs >= 70 else 3 if ofs >= 40 else 5
        loans = (answers.get("loan_repayment_main_object") or {})
        repay = bool(loans.get("verified") and loans.get("answer") == "yes")
        text = ("No new money: the whole offer is existing holders selling." if ofs >= 100 else f"{round(100 - ofs)}% of the offer is new money for the company")
        if ofs < 100:
            text += ", mainly to repay loans." if repay else "."
        parts.append(_part("money_use", pts - (2 if repay else 0), 5, text))

    answered = [q for q in GOVERNANCE if (answers.get(q) or {}).get("answer") in {"yes", "no"} and not (answers.get(q) or {}).get("section_missing")]
    if len(answered) < 4:
        parts.append(_missing("governance", 10, "The document's risk, litigation and capital chapters have not been read by the reader yet."))
    else:
        found = [q for q in GOVERNANCE if (answers.get(q) or {}).get("verified") and (answers.get(q) or {}).get("answer") == "yes"]
        lost = sum(_governance_loss(q, answers, GOVERNANCE[q], cfg) for q in found)
        text = ("Checked findings: " + "; ".join(_gov_text(q, answers) for q in found) + ".") if found else f"No checked finding in the {len(answered)} questions answered."
        parts.append(_part("governance", 10 - lost, 10, text))

    known = [p for p in parts if p["points"] is not None]
    known_points = sum(p["max"] for p in known)
    out: dict[str, Any] = {"score": None, "band": None, "parts": parts, "known_points": known_points, "document_kind": kind, "reason": None}
    have = {p["key"] for p in known}
    if known_points < Q.min_known_points or not {"growth", "profit"} <= have:
        out["reason"] = (f"Too little was read from the document to score it: parts worth {known_points} of 100 points are known"
                         f"{'' if {'growth', 'profit'} <= have else ', and growth and profit are both needed'}.")
        return out
    s = round(100 * sum(p["points"] for p in known) / known_points)
    out["score"] = s
    out["band"] = "strong" if s >= Q.strong else "fair" if s >= Q.fair else "weak"
    return out


def doc_points(quality: dict[str, Any] | None, cfg: IpoConfig = DEFAULT) -> int | None:
    """The offer-document layer's points from the quality score, or None when there is no score."""
    s = (quality or {}).get("score")
    if s is None:
        return None
    Q = cfg.quality
    return 1 if s >= Q.doc_plus else 0 if s >= Q.doc_zero else -1 if s >= Q.doc_minus else -2
