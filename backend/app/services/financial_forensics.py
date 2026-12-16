"""Conservative cash-flow quality checks over stored, sourced annual statements.

These are review indicators, not fraud findings. Inputs must share a known statement
basis and currency; absent or conflicting data is reported as unknown.
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

VERSION = "cash-flow-review-0.1.0"
WINDOW_YEARS = 3
LOW_CASH_CONVERSION = Decimal("0.75")


def _value(period: dict[str, Any], field: str) -> Decimal | None:
    raw = (period.get("values") or {}).get(field)
    raw = raw.get("value") if isinstance(raw, dict) else raw
    if raw is None or raw == "":
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return value if value.is_finite() else None


def _field_ref(period: dict[str, Any], field: str) -> dict[str, str]:
    entry = (period.get("values") or {}).get(field)
    entry = entry if isinstance(entry, dict) else {}
    return {key: str(entry[key]) for key in ("field_path", "source", "fetched_at", "source_url") if entry.get(key)}


LENDER_REASON = ("Not applied to banks and finance companies: their operating cash flow moves with lending and deposits, "
                 "so it running below profit is normal for them.")


def analyze_cash_flow_quality(periods: list[dict[str, Any]], lender: bool = False) -> dict[str, Any]:
    """Return evidence-backed checks; never infer zero for a missing statement line.

    Cash conversion is cumulative operating cash flow / cumulative net income over
    the latest up to three annual periods. It is computed only with at least two
    adjacent annual periods, positive cumulative PAT, and known equal basis/currency.
    A value below 0.75 is a review indicator; positive PAT with negative CFO in an
    individual year is separately surfaced. The threshold is provisional.
    """
    if lender:
        return {"version": VERSION, "status": "not_applicable", "reason": LENDER_REASON, "findings": [], "cash_conversion": None}
    annual = sorted((p for p in periods if p.get("period_type") == "annual"), key=lambda p: str(p.get("period_end") or ""))[-WINDOW_YEARS:]
    if len(annual) < 2:
        return {"version": VERSION, "status": "insufficient_data", "reason": "At least two annual periods are needed for cash-flow quality review.", "findings": [], "cash_conversion": None}

    currencies = {p.get("currency") for p in annual}
    bases = {p.get("statement_basis") for p in annual}
    if None in currencies or len(currencies) != 1:
        return {"version": VERSION, "status": "insufficient_data", "reason": "Annual periods have missing or mixed currencies; no conversion is applied.", "findings": [], "cash_conversion": None}
    if None in bases or len(bases) != 1:
        return {"version": VERSION, "status": "insufficient_data", "reason": "Annual periods do not share a known standalone/consolidated basis.", "findings": [], "cash_conversion": None}

    parsed_dates: list[date] = []
    try:
        parsed_dates = [date.fromisoformat(str(p["period_end"])) for p in annual]
    except (KeyError, TypeError, ValueError):
        return {"version": VERSION, "status": "insufficient_data", "reason": "An annual reporting period is missing or invalid.", "findings": [], "cash_conversion": None}
    if any(not 300 <= (later - earlier).days <= 430 for earlier, later in zip(parsed_dates, parsed_dates[1:])):
        return {"version": VERSION, "status": "insufficient_data", "reason": "Annual periods are not consecutive comparable years.", "findings": [], "cash_conversion": None}

    findings: list[dict[str, Any]] = []
    for period in annual:
        pat, cfo = _value(period, "net_income"), _value(period, "operating_cash_flow")
        if pat is not None and cfo is not None and pat > 0 and cfo < 0:
            findings.append({
                "code": "positive_pat_negative_operating_cash_flow", "severity": "review",
                "state": "indicator", "period_end": period["period_end"],
                "message": "Reported net income was positive while operating cash flow was negative; review working capital, non-cash items and statement notes.",
                "evidence": [_field_ref(period, "net_income"), _field_ref(period, "operating_cash_flow")],
            })

    complete: list[dict[str, Any]] = []
    for period in reversed(annual):
        if _value(period, "net_income") is None or _value(period, "operating_cash_flow") is None:
            break  # a missing latest period must not be hidden by using older, non-adjacent years
        complete.insert(0, period)
    cash_conversion: dict[str, Any] | None = None
    if len(complete) >= 2:
        cumulative_pat = sum((_value(p, "net_income") for p in complete), Decimal(0))
        cumulative_cfo = sum((_value(p, "operating_cash_flow") for p in complete), Decimal(0))
        if cumulative_pat > 0:
            ratio = cumulative_cfo / cumulative_pat
            cash_conversion = {      # the review cut-off and the formula stay in code: the app shows the company's own figure only
                "value": str(ratio), "periods": [p["period_end"] for p in complete],
                "evidence": [_field_ref(p, name) for p in complete for name in ("net_income", "operating_cash_flow")],
            }
            if ratio < LOW_CASH_CONVERSION:
                findings.append({
                    "code": "low_cumulative_cash_conversion", "severity": "review", "state": "indicator",
                    "period_end": complete[-1]["period_end"],
                    "message": "Cash from operations has run well below reported profit over the recent comparable years; review working capital and non-cash earnings.",
                    "evidence": cash_conversion["evidence"],
                })

    return {
        "version": VERSION,
        "status": "available" if cash_conversion is not None or findings else "insufficient_data",
        "basis": next(iter(bases)), "currency": next(iter(currencies)),
        "periods_reviewed": [p["period_end"] for p in annual],
        "cash_conversion": cash_conversion,
        "findings": findings,
        "limitations": ["Indicators flag areas for review; they do not establish misconduct."] if findings else [],
    }
