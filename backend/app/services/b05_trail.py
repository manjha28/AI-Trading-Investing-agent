"""B05: the plain-words stage trail on a stock card (Gates -> Quality -> Timing) and the empty ``ml_tiebreak`` slot reserved for B06. Presentation only: it reads a finished verdict and changes none of it.
Decision support, not investment advice."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

ML_TIEBREAK: None = None      # B06 fills this slot later; it stays null until then and never changes a verdict
NOT_TRADABLE_VETOES = ("liquidity", "instrument")
VERDICT_WORDS = {"buy_now": "buy now", "buy_on_trigger": "buy on trigger", "watch": "watch", "not_now": "not now", "avoid": "avoid"}
HORIZON_WORDS = {"swing": "swing", "positional": "positional", "long_term": "long-term"}


def instrument_gate(instrument: Any) -> dict[str, str]:
    """Gate 1: equity only. ETFs and funds are excluded (stored instrument kind, ISIN prefix INF as the fallback inside instrument_kind)."""
    if instrument is None:
        return {"result": "unknown", "reason": "The instrument type is not known."}
    from app.services import instrument_kind
    if (getattr(instrument, "asset_class", None) or "") not in ("equity", "etf"):
        return {"result": "fail", "reason": "Not an equity."}
    if instrument_kind.is_fund(instrument):
        return {"result": "fail", "reason": "An ETF or fund is not a stock."}
    if (getattr(instrument, "instrument_kind", None) or "") not in ("stock", "fund") and (getattr(instrument, "asset_class", None) or "") != "equity":
        return {"result": "unknown", "reason": "The instrument type is not known."}
    return {"result": "pass", "reason": "Equity."}


def _level(x: Any) -> str | None:
    try:
        return f"{Decimal(str(x)):,.2f}".rstrip("0").rstrip(".")
    except (InvalidOperation, ValueError, TypeError):
        return None


def stage_trail(horizon: str, d: dict[str, Any], levels: dict[str, Any] | None, inst_gate: dict[str, str] | None = None, klass: str | None = None) -> dict[str, Any]:
    """-> {gates, quality, timing, stage_failed, text}. ``d`` is a decide() result (verdict, veto, reasons, unknown_veto)."""
    verdict, veto, reasons, unknown = d.get("verdict"), d.get("veto"), d.get("reasons") or [], d.get("unknown_veto") or []
    reason = (reasons[0] if reasons else "").rstrip(".")
    gate_vetoes = ("liquidity", "event", "material_news", "governance", "instrument")
    gate_unknown = [u for u in unknown if u in ("stale_data", "liquidity")] if (verdict == "watch" and veto is None) else []      # an unknown only counts as a gate result when it is what capped the verdict
    gov_note = " (governance-event feed not confirmed)" if "governance" in unknown else ""
    if inst_gate and inst_gate["result"] == "fail":
        gates, failed = f"failed ({inst_gate['reason'].rstrip('.')})", "gates"
    elif veto in gate_vetoes:
        gates, failed = f"failed ({reason})", "gates"
    elif gate_unknown:
        gates, failed = f"unknown ({reason})", "gates"
    else:
        gates, failed = "passed" + gov_note, None
    if horizon != "long_term":
        quality = "not used for " + HORIZON_WORDS[horizon]
    elif veto == "fundamentals" or (verdict == "not_now" and failed is None and veto is None and "class" in reason.lower()):
        quality, failed = f"failed ({reason})", failed or "quality"
    elif "fundamentals" in unknown:
        quality, failed = "not assessable yet (never a buy)", failed or "quality"
    elif failed:
        quality = "not reached"
    else:
        quality = f"passed ({(klass or 'class').replace('_', ' ')})"
    if failed or quality.startswith(("failed", "not assessable")):
        timing = "not reached"
    elif verdict in ("buy_now", "buy_on_trigger"):
        px = _level(((levels or {}).get("planned_entry")))
        timing = (f"waiting for the entry{f' near {px}' if px else ''} ({VERDICT_WORDS[verdict]})" if verdict == "buy_on_trigger" else f"entry is live{f' near {px}' if px else ''} ({VERDICT_WORDS[verdict]})")
    else:
        failed = failed or "timing"
        timing = f"{reason or 'not ready'} ({VERDICT_WORDS.get(verdict, verdict)})"
    text = f"Gates: {gates}. Quality: {quality}. Timing: {timing}."
    return {"gates": gates, "quality": quality, "timing": timing, "stage_failed": failed, "not_tradable": veto in NOT_TRADABLE_VETOES or bool(inst_gate and inst_gate["result"] == "fail"), "text": text}
