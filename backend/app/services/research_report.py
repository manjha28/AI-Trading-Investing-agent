"""Daily research report: which stocks to consider buying (with levels), which to hold, and which to avoid for new entry.

Pure classification over the stored research briefs (already computed in Python); the model adds nothing. Horizons are swing, positional and
long-term only. Intraday is a separate system. Missing or stale research is reported as such, never promoted to a recommendation.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Instrument, Portfolio
from app.research_daily import user_universe
from app.services import decision_log, engine_v4, research_alerts, research_confidence, research_pipeline
from app.services.research_levels import PARAMS

logger = logging.getLogger(__name__)

HORIZONS = tuple(PARAMS)            # swing, positional, long_term
VERDICT_KEEP_DAYS = timedelta(days=6)     # a stock's newest stock verdict stays in use for up to this long when a later nightly run has not reached it yet
STALE_GRACE = timedelta(hours=8)    # after a session's candle is published the nightly run (16:30 IST) works through the list; until then the previous session's run is still current
BUCKETS = ("buy", "in_trade", "radar", "hold", "no_new_entry", "stale_data", "not_enough_data")
BUCKETS_V2 = ("buy", "setup_waiting", "in_trade", "radar", "hold", "no_new_entry", "stale_data", "not_enough_data")      # Nexus v2: "Ready to buy" holds only in-band / enter-now cards


def held_details(db: Session, user_id: UUID) -> dict[str, dict[str, Any]]:
    """Held stocks from BOTH the manual ledger and the latest synced Dhan holdings, with the source of each quantity. A symbol in both sources is counted once (the larger quantity), not added:
    a manual ledger line and the Dhan mirror usually describe the same shares."""
    from app.api.portfolio_transactions import calculate_portfolio_ledger
    from app.models import BrokerMirror
    ledger: dict[str, Decimal] = {}
    for portfolio_id in db.scalars(select(Portfolio.id).where(Portfolio.user_id == user_id)):
        for symbol, position in calculate_portfolio_ledger(db, user_id, portfolio_id).positions.items():
            if position.quantity > 0:
                ledger[symbol.upper()] = ledger.get(symbol.upper(), Decimal(0)) + position.quantity
    dhan: dict[str, Decimal] = {}
    for m in db.scalars(select(BrokerMirror).where(BrokerMirror.user_id == user_id, BrokerMirror.broker == "dhan", BrokerMirror.kind == "holding")):
        if m.quantity and m.quantity > 0:
            dhan[m.symbol.strip().upper()] = dhan.get(m.symbol.strip().upper(), Decimal(0)) + m.quantity
    out: dict[str, dict[str, Any]] = {}
    for sym in set(ledger) | set(dhan):
        src = {k: v for k, v in (("ledger", ledger.get(sym)), ("dhan", dhan.get(sym))) if v is not None}
        out[sym] = {"quantity": max(src.values()), "sources": {k: str(v) for k, v in src.items()},
                    "text": "Held at Dhan: " + f"{dhan[sym].normalize():f}" if sym in dhan and sym not in ledger else "Held in your ledger: " + f"{ledger[sym].normalize():f}" if sym not in dhan else
                            f"Held at Dhan: {dhan[sym].normalize():f} (also in your ledger: {ledger[sym].normalize():f})"}
    return out


def held_quantities(db: Session, user_id: UUID) -> dict[str, Decimal]:
    return {sym: d["quantity"] for sym, d in held_details(db, user_id).items()}


def _insufficient_reasons(sections: dict[str, Any], horizons: dict[str, Any]) -> list[str]:
    """The reasons every horizon is INSUFFICIENT_EVIDENCE, from the assessment's own blockers and the data notes (deduplicated, stored text only)."""
    out: list[str] = []
    tech = sections.get("technicals") or {}
    if tech.get("status") not in (None, "available") and tech.get("message"):
        out.append(str(tech["message"]))
    for h in HORIZONS:
        for b in ((horizons.get(h) or {}).get("blockers") or []):
            out.append(str(b))
        for g in ((horizons.get(h) or {}).get("gates") or []):
            if g.get("detail"):
                out.append(str(g["detail"]))
    comps = ((sections.get("assessment") or {}).get("components") or {})
    for name, comp in comps.items():
        for b in (comp.get("blockers") or []):
            out.append(f"{name.replace('_', ' ')}: {b}")
    fund = sections.get("fundamentals") or {}
    if not any(p.get("period_type") == "annual" for p in (fund.get("periods") or [])):
        out.append("no annual statements stored")
    seen: list[str] = []
    for r in out:
        if r and r not in seen:
            seen.append(r)
    return seen[:6]


_NEEDS = re.compile(r"Only (\d+) completed (\w+) candles are stored; at least (\d+) are needed")


def horizon_data_note(sections: dict[str, Any], horizon: str) -> str | None:
    """Why a horizon has no read because the history is short, in plain words ("Listed recently: only 2 weekly candles; positional needs 40"), from the engine's own reason text. None when the data is not the problem."""
    card = (((sections.get("technical_engine") or {}).get("horizons")) or {}).get(horizon) or {}
    if card.get("status") not in ("unavailable", "insufficient_data"):
        return None
    reason = str(card.get("reason") or card.get("message") or "")
    m = _NEEDS.search(reason)
    if not m:
        return reason or None
    bars = (sections.get("technicals") or {}).get("bars_available")
    recent = "Listed recently: " if isinstance(bars, int) and bars < 300 else ""
    return f"{recent}only {m.group(1)} {m.group(2)} candles stored; {horizon.replace('_', '-')} needs {m.group(3)}"


def is_radar(sections: dict[str, Any]) -> bool:
    """A BUY on some horizon but no entry range could be determined for any BUY horizon (history too short, no usable structure, data gap)."""
    buys = research_alerts.buy_horizons(sections)
    if not buys:
        return False
    level_sets = (sections.get("levels") or {}).get("horizons") or {}
    return not any((level_sets.get(h) or {}).get("status") == "available" for h in buys)


def v2_bucket(bucket: str, recs: dict[str, str | None], level_sets: dict[str, Any]) -> str:
    """Nexus v2: "Ready to buy" holds only cards with a BUY horizon that is in its buy band or ENTER_NOW; the others with levels are "Set up, waiting"."""
    if bucket == "buy" and not any((level_sets.get(h) or {}).get("ready_to_buy") for h in HORIZONS if recs.get(h) == "BUY"):
        return "setup_waiting"
    return bucket


def classify(recs: dict[str, str | None], held: bool, fresh: bool, has_range: bool = True) -> tuple[str, str]:
    """-> (bucket, plain-language action). ``recs`` maps horizon -> final recommendation.

    Two different situations that used to share "not enough data" are now separate: ``stale_data`` (the research or the stored close is not current, so
    nothing is said until it is refreshed) and ``not_enough_data`` (the data is current but too thin for any horizon to give a call)."""
    values = [recs.get(h) for h in HORIZONS]
    if not fresh:
        return "stale_data", ("Not current: keep holding; nothing newer to say until the close and the research are refreshed." if held else "Not current: no call until the close and the research are refreshed.")
    if all(v in (None, "INSUFFICIENT_EVIDENCE") for v in values):
        return "not_enough_data", ("Keep holding; the stored data is too thin for a call." if held else "No call: the stored data is too thin for any horizon.")
    if "BUY" in values and not has_range:
        return "radar", "On radar: a buy signal exists but no entry range can be determined yet. It is rechecked more often than other stocks."
    if "BUY" in values:
        return "buy", ("In your portfolio; a buy signal exists, so adding is possible at the levels below." if held else "Can be bought at the levels below.")
    if held:
        if all(v in ("AVOID", None, "INSUFFICIENT_EVIDENCE") for v in values):
            return "hold", "In your portfolio: keep holding, but make no new purchase."
        return "hold", "In your portfolio: keep holding."
    return "no_new_entry", "Do not make a new entry now."


def session_cutoff(now: datetime, grace: timedelta = timedelta(0)) -> datetime:
    """A research run is current when it finished after the newest completed session's candle was published (15:45 IST). Counted in sessions, not hours: weekends and
    holidays add no session, so Friday evening's run stays current through the weekend and until Monday's nightly run. ``grace`` keeps the previous session's run current
    for a few hours after the close while the nightly run catches up."""
    from datetime import time as _t
    from zoneinfo import ZoneInfo
    return datetime.combine(last_completed_session(now - grace), _t(15, 45), tzinfo=ZoneInfo("Asia/Kolkata"))


def last_completed_session(now: datetime) -> date:
    """The newest NSE session whose daily candle should be published: today after 15:45 IST on a trading day, otherwise the previous trading day."""
    from datetime import time as _t, timedelta as _td
    from zoneinfo import ZoneInfo

    from app.config import NSE_NON_TRADING_DATES
    local = now.astimezone(ZoneInfo("Asia/Kolkata"))
    day = local.date()
    trading = lambda d: d.weekday() < 5 and d not in NSE_NON_TRADING_DATES  # noqa: E731
    if not trading(day) or local.time() < _t(15, 45):
        day -= _td(days=1)
        while not trading(day):
            day -= _td(days=1)
    return day


def last_close_dates(db: Session, instrument_ids: list[Any]) -> dict[Any, date]:
    """Session date of each instrument's newest REAL daily bar (any real source), in India time."""
    from zoneinfo import ZoneInfo

    from app.models import MarketBar
    if not instrument_ids:
        return {}
    ist = ZoneInfo("Asia/Kolkata")
    rows = db.execute(select(MarketBar.instrument_id, func.max(MarketBar.timestamp)).where(MarketBar.instrument_id.in_(instrument_ids), MarketBar.interval == "1d", MarketBar.is_synthetic.is_(False)).group_by(MarketBar.instrument_id)).all()
    return {iid: (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(ist).date() for iid, ts in rows}


VERDICT_LABEL = {"buy_now": "Ready to buy", "buy_on_trigger": "Buy on trigger", "watch": "Watch", "not_now": "Not now", "avoid": "Avoid"}


def _verdict_conf(v3: dict[str, Any]) -> dict[str, Any]:
    """Phase 7: the stock verdict's own 7-lens evidence score (0-100) and grade, in the classic score/band shape so it renders through the existing ring -
    not the v2 factor-rank shape, since the verdict is a different, evidence-based measure."""
    grade = v3.get("grade")
    band = "High" if grade == "A" else "Medium" if grade == "B" else "Low"
    label = VERDICT_LABEL.get(v3["verdict"], v3["verdict"])
    return {"score": v3["evidence_score"] or 0.0, "band": band, "grade": grade, "label": label, "provisional": True, "basis": "stock_verdict",
            "note": f"Evidence score {round(v3['evidence_score'] or 0)}; stock verdict {label.lower()}. A 7-lens evidence score (chart, fundamentals, growth, valuation, "
                    "financial trends, news/events, market regime), not a probability of profit.",
            "parts": []}


def _buy_conf(sections: dict[str, Any], horizon: str, v3: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if settings.stock_verdict_enabled and v3 is not None:
        return _verdict_conf(v3)
    buys = research_alerts.buy_horizons(sections)
    if horizon not in buys:
        return None
    assessment = sections.get("assessment") or {}
    threshold = float((assessment.get("thresholds") or {}).get("buy", 65))
    return research_confidence.buy_confidence(assessment["horizons"][horizon], ((sections.get("levels") or {}).get("horizons") or {}).get(horizon), len(buys), threshold, PARAMS[horizon]["max_risk_atr"], sections.get("universe_rank"), horizon_key=horizon, factor=sections.get("factor_rank"))


BUY_VERDICTS = ("buy_now", "buy_on_trigger")


def _is_buy_like(h: str, recs: dict[str, str | None], v3_for_inst: dict[str, dict[str, Any]]) -> bool:
    """With the stock-verdict flag on, a horizon is buy-like by the verdict alone, never by v2's own recommendation - v3 stops depending on v2 entirely."""
    if settings.stock_verdict_enabled:
        return (v3_for_inst.get(h) or {}).get("verdict") in BUY_VERDICTS
    return recs[h] == "BUY"


def _v3_levels(v3_entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """The verdict's own entry zone, stop and targets (reasons.levels), in the same shape v2's level_sets already uses; v3 never falls back to v2's levels."""
    lv = (v3_entry or {}).get("levels")
    if not lv:
        return None
    return {**lv, "status": "available"}


def _radar_reason(h: str, sections: dict[str, Any], level_sets: dict[str, Any], v3_for_inst: dict[str, dict[str, Any]]) -> str:
    title = h.replace("_", "-").title()
    if settings.stock_verdict_enabled:
        verdict = (v3_for_inst.get(h) or {}).get("verdict")
        return f"{title}: {VERDICT_LABEL.get(verdict, 'no stock verdict yet')}"
    if (level_sets.get(h) or {}).get("status") != "available":
        return f"{title}: {(level_sets.get(h) or {}).get('reason') or 'no range'}"
    vetoes = ((_buy_conf(sections, h) or {}).get("setup") or {}).get("failed_vetoes") or ["setup checks"]
    return f"{title}: Not ready ({', '.join(vetoes)})"


def _engine(sections: dict[str, Any] | None, v3_for_inst: dict[str, dict[str, Any]], screener_pct: float | None, held: bool, stale: bool,
            wide: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Engine v4 for one stock: one decision and one confidence per horizon, from v1 (assessment), v2 (factor rank), v3 (stock verdict) and the ML screener.
    Every earlier version keeps running and keeps its own fields on the row; this only adds ``engine``."""
    sections = sections or {}
    v1_h = (sections.get("assessment") or {}).get("horizons") or {}
    factor = (sections.get("factor_rank") or {}).get("horizons") or {}
    out: dict[str, dict[str, Any]] = {}
    for h in HORIZONS:
        v3 = v3_for_inst.get(h)
        fh = factor.get(h) or {}
        ml = engine_v4.ml_probability(h, ((v3 or {}).get("confidence") or {}).get("bins"))
        w = (wide or {}).get(h)                       # the wider model (every stock, every sampled week) wins unless only the setup model passed its test
        if w and (w.get("validated") or not (ml or {}).get("validated")):
            ml = w
        out[h] = engine_v4.assess(h, v1=v1_h.get(h), v3=v3, factor_pct=fh.get("percentile") if fh.get("status") == "available" else None,
                                  screener_pct=screener_pct, ml=ml, held=held, stale=stale)
    return {"version": engine_v4.VERSION, "horizons": out, "headline": engine_v4.headline(out)}


STALE_LABEL = "Price not current"     # an old close is not missing data: the label says which it is (owner, 17 Dec 2026)
_V5_SHOWN = ("decision", "label", "confidence", "band", "why", "exits", "notes", "warnings", "flags", "sell_triggers", "quality", "fair_value")


def _engine_v5(sections: dict[str, Any] | None, held: bool, stale: bool) -> dict[str, Any] | None:
    """Engine v5 from the brief, as {engine, levels}: the shown decision per horizon and the levels of each buy horizon. None when the brief has no v5
    (researched before it existed, or v5 failed) or v4 is chosen in settings; the row then keeps v4."""
    from app.services import engine_v5
    v5 = (sections or {}).get("engine_v5")
    if settings.verdict_engine != "v5" or not isinstance(v5, dict) or not isinstance(v5.get("horizons"), dict):
        return None
    horizons: dict[str, dict[str, Any]] = {}
    levels: dict[str, Any] = {}
    for h in HORIZONS:
        hv = v5["horizons"].get(h) or {}
        if not hv.get("decision"):
            return None
        out = {k: hv.get(k) for k in _V5_SHOWN if k in hv}
        out["version"] = engine_v5.VERSION
        if stale:
            out.update(decision="not_assessable", label=STALE_LABEL, confidence=None, band=None, why=["The price data is not current, so there is no call today."])
        elif held and out["decision"] == "avoid":
            out.update(decision="review_exit", label=engine_v5.LABELS["review_exit"], why=(out.get("why") or [])[:2] + ["You hold it, so review whether to keep it."])
        elif held and h == "long_term" and out.get("sell_triggers") and out["decision"] != "not_assessable":
            # the nightly research does not know what is held; a long-term sell trigger on a holding is a review, whatever the buy verdict
            out.update(decision="review_exit", label=engine_v5.LABELS["review_exit"], confidence=None, band=None,
                       why=list(out["sell_triggers"])[:2] + ["You hold it, so review whether to keep it."])
        horizons[h] = out
        if out["decision"] in BUY_VERDICTS and isinstance(hv.get("levels"), dict):
            levels[h] = hv["levels"]
    return {"engine": {"version": engine_v5.VERSION, "horizons": horizons, "headline": engine_v5.headline(horizons)}, "levels": levels}


WIDE_SHOWN_BUCKETS = ("buy", "setup_waiting", "radar")
HORIZON_TEXT = {"long_term": "long-term", "positional": "positional", "swing": "swing"}
_WIDE_SEEN: dict[Any, dict[Any, tuple[Any, Any, bool]]] = {}     # user -> instrument -> (latest brief's run start, finish, brief has a BUY recommendation); each brief is read once


def listed_counts() -> dict[str, int] | None:
    from app.services import listed_universe
    return listed_universe.counts()


def wide_candidates(db: Session, user_id: UUID, base_ids: set[Any], v3_buy: set[Any], cutoff: datetime) -> list[Instrument]:
    """Stocks of the wider NSE/BSE research universe (outside the owner's own) whose current research has a buy signal, or whose stock verdict is buy.
    Reads only briefs that are new since the last report build, so the report stays quick with thousands of stocks researched."""
    if not settings.research_all_listed_enabled:
        return []
    from app.models import InstrumentResearchBrief, InstrumentResearchRun
    from app.research_daily import research_universe
    wide = [i for i in research_universe(db, user_id) if i.id not in base_ids]
    seen = _WIDE_SEEN.setdefault(user_id, {})
    latest: dict[Any, Any] = {}
    ids = [i.id for i in wide]
    for k in range(0, len(ids), 1000):
        for iid, started in db.execute(select(InstrumentResearchRun.instrument_id, func.max(InstrumentResearchRun.started_at))
                                       .join(InstrumentResearchBrief, InstrumentResearchBrief.run_id == InstrumentResearchRun.id)
                                       .where(InstrumentResearchRun.user_id == user_id, InstrumentResearchRun.instrument_id.in_(ids[k:k + 1000]))
                                       .group_by(InstrumentResearchRun.instrument_id)):
            latest[iid] = started
    out = []
    for inst in wide:
        started = latest.get(inst.id)
        if started is None:
            continue
        hit = seen.get(inst.id)
        if hit is None or hit[0] != started:
            found = research_pipeline.latest_brief(db, user_id, inst.id)
            if found is None:
                continue
            run, brief = found
            horizons = ((brief.sections or {}).get("assessment") or {}).get("horizons") or {}
            buy = any((horizons.get(h) or {}).get("recommendation") == "BUY" for h in HORIZONS)
            hit = (started, run.finished_at or run.started_at, buy)
            seen[inst.id] = hit
        finished = hit[1] if hit[1] is None or hit[1].tzinfo else hit[1].replace(tzinfo=timezone.utc)
        if finished is not None and finished >= cutoff and (hit[2] or inst.id in v3_buy):
            out.append(inst)
    return out


def latest_verdicts(db: Session, user_id: UUID) -> tuple[list[Any], dict[Any, date]]:
    """Each stock's OWN newest stock verdict of the last ``VERDICT_KEEP_DAYS``, not only the rows of the newest day. The nightly run stores stock by stock, so while it is
    still running (or after it stopped part-way, e.g. a restart) the newest day holds only some stocks; the rest used to drop out of Ready to buy / Set up waiting until the
    next full run, then come back. -> (verdict rows to use, instrument -> the day of the verdict used)."""
    from app.models.stock_verdict import StockVerdict
    latest_day = db.scalar(select(func.max(StockVerdict.as_of)).where(StockVerdict.user_id == user_id))
    if latest_day is None:
        return [], {}
    recent = list(db.scalars(select(StockVerdict).where(StockVerdict.user_id == user_id, StockVerdict.as_of >= latest_day - VERDICT_KEEP_DAYS)))
    day: dict[Any, date] = {}
    for v in recent:
        if v.instrument_id not in day or v.as_of > day[v.instrument_id]:
            day[v.instrument_id] = v.as_of
    return [v for v in recent if v.as_of == day[v.instrument_id]], day


def build_report(db: Session, user_id: UUID, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    verdict_by_instrument: dict[Any, dict[str, str]] = {}
    win_by_instrument: dict[Any, dict[str, dict[str, Any]]] = {}
    v3_by_instrument: dict[Any, dict[str, dict[str, Any]]] = {}
    eng_v3: dict[Any, dict[str, dict[str, Any]]] = {}        # engine v4 reads the nightly stock verdict whatever the display flag says
    verdicts, verdict_day = latest_verdicts(db, user_id)
    if verdicts:
        for v in verdicts:
            if settings.stock_verdict_enabled:
                verdict_by_instrument.setdefault(v.instrument_id, {})[v.horizon] = v.verdict
                v3_by_instrument.setdefault(v.instrument_id, {})[v.horizon] = {"verdict": v.verdict, "evidence_score": v.evidence_score, "grade": (v.reasons or {}).get("grade"), "levels": (v.reasons or {}).get("levels")}
            rs = v.reasons or {}
            eng_v3.setdefault(v.instrument_id, {})[v.horizon] = {"verdict": v.verdict, "veto": rs.get("veto"), "evidence": rs.get("evidence") or {"score": v.evidence_score},
                                                                  "confidence": rs.get("confidence") or {}, "grade": rs.get("grade"), "model_version": v.model_version}
            wc = rs.get("confidence") or {}
            if wc.get("line"):                                   # the measured win probability (Phase 7b), whatever the verdict flag says: a number with its sample, never an order
                win_by_instrument.setdefault(v.instrument_id, {})[v.horizon] = {k: wc.get(k) for k in ("line", "band", "band_label", "tooltip", "expected_r", "calibrated", "n_matches", "base_rate_pct")}
    held_info = held_details(db, user_id)
    held = {sym: d["quantity"] for sym, d in held_info.items()}
    from app.models.ml_screener import MlScreenerRank
    ml_by_instrument: dict[Any, MlScreenerRank] = {}
    ml_day = db.scalar(select(func.max(MlScreenerRank.scan_date)).where(
        MlScreenerRank.user_id == user_id, MlScreenerRank.weighting_version == "equal-v1", MlScreenerRank.data_variant == "full"))
    if ml_day is not None:
        for m in db.scalars(select(MlScreenerRank).where(
                MlScreenerRank.user_id == user_id, MlScreenerRank.scan_date == ml_day,
                MlScreenerRank.weighting_version == "equal-v1", MlScreenerRank.data_variant == "full")):
            ml_by_instrument[m.instrument_id] = m
    screener_pct = engine_v4.screener_percentiles((iid, m.rank) for iid, m in ml_by_instrument.items() if m.coverage is not None and float(m.coverage) >= engine_v4.MIN_SCREENER_COVERAGE)
    rows: list[dict[str, Any]] = []
    universe = user_universe(db, user_id)
    base_ids = {i.id for i in universe}
    current_cutoff = session_cutoff(now, STALE_GRACE)
    v3_buy = {iid for iid, hv in eng_v3.items() if any((d or {}).get("verdict") in BUY_VERDICTS for d in hv.values())}
    wider = wide_candidates(db, user_id, base_ids, v3_buy, current_cutoff)    # the rest of NSE/BSE: shown only when they have a buy signal (Ready, Set up waiting or On radar)
    universe = universe + wider
    last_closes = last_close_dates(db, [i.id for i in universe])
    from app.models import InstrumentResearchRun
    latest_attempt: dict[Any, datetime] = {}
    universe_ids = [i.id for i in universe]
    for offset in range(0, len(universe_ids), 1000):
        for iid, started_at in db.execute(
            select(InstrumentResearchRun.instrument_id, func.max(InstrumentResearchRun.started_at))
            .where(InstrumentResearchRun.user_id == user_id, InstrumentResearchRun.instrument_id.in_(universe_ids[offset:offset + 1000]))
            .group_by(InstrumentResearchRun.instrument_id)
        ):
            latest_attempt[iid] = started_at
    from app.services import engine_v4_wide
    wide_ml = engine_v4_wide.score_universe(db, [i.id for i in universe])   # {} until the wider model has been trained on the server
    completed = last_completed_session(now)
    completed_graced = last_completed_session(now - STALE_GRACE)
    from app.services import call_book
    locked_ids = call_book.active_instrument_ids(db, user_id)          # a stock with a locked call (waiting or in the trade) stays on the page whatever tonight's research says
    missing = locked_ids - {i.id for i in universe}
    if missing:
        universe = universe + list(db.scalars(select(Instrument).where(Instrument.id.in_(list(missing)))))
        last_closes.update(last_close_dates(db, list(missing)))
    log_items: list[dict[str, Any]] = []
    def _with_briefs(instruments: list, size: int = 200):
        for k in range(0, len(instruments), size):           # one query per 200 stocks instead of one per stock; chunked so the briefs are not all held at once
            part = instruments[k:k + size]
            got = research_pipeline.latest_briefs(db, user_id, [i.id for i in part])
            for item in part:
                yield item, got.get(item.id)

    for instrument, latest in _with_briefs(universe):
        row: dict[str, Any] = {"instrument_id": str(instrument.id), "symbol": instrument.symbol, "name": instrument.display_name, "venue": instrument.venue, "wider_market": instrument.id not in base_ids,
                               "held": instrument.symbol.upper() in held, "quantity": str(held[instrument.symbol.upper()]) if instrument.symbol.upper() in held else None,
                               "held_text": (held_info.get(instrument.symbol.upper()) or {}).get("text"), "held_sources": (held_info.get(instrument.symbol.upper()) or {}).get("sources"),
                               "research_attempted_at": latest_attempt[instrument.id].isoformat() if instrument.id in latest_attempt else None}
        ml = ml_by_instrument.get(instrument.id)
        row["ml_composite_score"] = float(ml.composite_score) if ml is not None and ml.composite_score is not None else None
        row["ml_rank"] = ml.rank if ml is not None else None
        if latest is None:
            row.update(bucket="not_enough_data", action="Research for this stock is starting now; it will appear here automatically.", researched_at=None, stale=True, horizons={}, levels={}, researching=True)
            row["engine"] = _engine(None, eng_v3.get(instrument.id) or {}, screener_pct.get(instrument.id), row["held"], True, wide_ml.get(instrument.id))
            rows.append(row)
            continue
        run, brief = latest
        sections = brief.sections or {}
        finished = run.finished_at or run.started_at
        finished = finished if finished.tzinfo else finished.replace(tzinfo=timezone.utc)
        from app.research_daily import _bar_day
        research_close = _bar_day((sections.get("technicals") or {}).get("latest_bar"))
        close_date = last_closes.get(instrument.id)
        stale_research_close = research_close is not None and research_close < completed and (   # researched with an older close than the one now stored (or past the grace window)
            (close_date is not None and close_date >= completed) or research_close < completed_graced)
        stale = finished < current_cutoff or (sections.get("technicals") or {}).get("status") != "available" or stale_research_close
        horizons = ((sections.get("assessment") or {}).get("horizons") or {})
        recs = {h: (horizons.get(h) or {}).get("recommendation") for h in HORIZONS}
        stale_close = close_date is not None and close_date < completed                        # the stored close is older than the last completed session: levels from it would be a guess
        row["last_close_date"], row["stale_close"] = close_date.isoformat() if close_date else None, stale_close
        bucket, action = classify(recs, row["held"], not stale and not stale_close, not is_radar(sections))
        level_sets = ((sections.get("levels") or {}).get("horizons") or {})
        v3_for_inst = v3_by_instrument.get(instrument.id) or {}
        if settings.levels_v2_active and v2_bucket(bucket, recs, level_sets) == "setup_waiting":
            bucket, action = "setup_waiting", "Set up, waiting: a buy signal and levels exist, but price is not in the buy band yet (see each card's entry label)."
        if settings.confidence_v2_active and bucket in ("buy", "setup_waiting"):
            graded = [h for h in HORIZONS if recs[h] == "BUY" and (_buy_conf(sections, h, v3_for_inst.get(h)) or {}).get("grade")]
            if not graded:
                bucket, action = "radar", "On radar: a buy signal exists, but no horizon passes the setup checks yet (Not ready); the failed checks are listed on the card."
        if bucket == "stale_data":
            if stale_research_close and not stale_close:
                why = f"researched with the {research_close.isoformat()} close; it is being redone with the {completed.isoformat()} close"
            elif stale_close and not stale:
                why = f"the last stored close is {close_date.isoformat() if close_date else 'missing'}, older than the last completed session ({completed.isoformat()}); levels are not built from it"
            else:
                why = (sections.get("technicals") or {}).get("message") or ((sections.get("market_data_recovery") or {}).get("latest_candle") or {}).get("reason") or f"the last research run finished before the {current_cutoff.date().isoformat()} session closed"
            row["not_enough_kind"], action = "not_current", f"Not current: {why}" + (" Keep holding; nothing newer to say." if row["held"] else "")
        elif bucket == "not_enough_data":
            blockers = _insufficient_reasons(sections, horizons)
            row["not_enough_kind"], row["insufficient_reasons"] = "insufficient_evidence", blockers
            action = "Insufficient evidence: " + ("; ".join(blockers[:3]) if blockers else "every horizon lacks enough stored data") + ("." if blockers else ".") + (" Keep holding." if row["held"] else "")
        if settings.stock_verdict_enabled and bucket not in ("not_enough_data", "stale_data"):      # Phase 7: with the flag on the buckets follow the stock verdict (Ready to buy = buy_now, Set up waiting = buy_on_trigger)
            verdicts = verdict_by_instrument.get(instrument.id) or {}
            if verdicts:
                best = min(verdicts.values(), key=lambda v: ("buy_now", "buy_on_trigger").index(v) if v in ("buy_now", "buy_on_trigger") else 9)
                row["stock_verdicts"] = verdicts
                if best == "buy_now":
                    bucket, action = "buy", "Ready to buy: the stock verdict is buy now on at least one horizon (see the levels below)."
                elif best == "buy_on_trigger":
                    bucket, action = "setup_waiting", "Set up, waiting: the stock verdict is buy on trigger (price is not in the band yet)."
                elif bucket in ("buy", "setup_waiting", "radar"):
                    bucket, action = ("hold", "In your portfolio: keep holding.") if row["held"] else ("no_new_entry", "Do not make a new entry now: the stock verdict has no buy horizon.")
        held_buy = bool(row["held"] and bucket in ("buy", "setup_waiting"))
        row["_win"] = win_by_instrument.get(instrument.id, {})
        if held_buy:      # already held (manual ledger or Dhan): not a new purchase candidate, so it is listed under Hold with the buy levels kept for adding
            bucket, action = "hold", f"Already held ({row.get('held_text') or 'in your portfolio'}): a buy signal exists, so adding is possible at the levels below. Listed under Hold, not Ready to buy."
        row.update(
            bucket=bucket, action=action, researched_at=finished.isoformat(), stale=stale,
            horizons={h: {"recommendation": recs[h], "verdict": (v3_for_inst.get(h) or {}).get("verdict") if settings.stock_verdict_enabled else None,
                          "score": (horizons.get(h) or {}).get("score"), "confidence": (horizons.get(h) or {}).get("confidence"),
                          "buy_confidence": _buy_conf(sections, h, v3_for_inst.get(h)), "data_note": horizon_data_note(sections, h),
                          "why_not": ((horizons.get(h) or {}).get("blockers") or [g.get("detail") for g in (horizons.get(h) or {}).get("gates", [])])[:2]} for h in HORIZONS},
            levels={h: (_v3_levels(v3_for_inst.get(h)) if settings.stock_verdict_enabled else level_sets.get(h)) for h in HORIZONS if _is_buy_like(h, recs, v3_for_inst)} if bucket in ("buy", "setup_waiting", "radar") or held_buy else {},
            radar_reasons=[_radar_reason(h, sections, level_sets, v3_for_inst) for h in HORIZONS if _is_buy_like(h, recs, v3_for_inst)] if bucket == "radar" else None,
            last_close=(sections.get("technicals") or {}).get("latest_close"),
            confidence=research_alerts.headline_confidence(sections) if bucket == "buy" else None,
            data_note=(((sections.get("market_data_recovery") or {}).get("latest_candle") or {}).get("reason") if stale else None),
        )
        row["engine"] = _engine(sections, eng_v3.get(instrument.id) or {}, screener_pct.get(instrument.id), row["held"], bool(stale or stale_close), wide_ml.get(instrument.id))
        v5 = _engine_v5(sections, row["held"], bool(stale or stale_close))
        if v5 is not None:          # V5 is the user-facing verdict (owner, 16 Dec 2026); V4 and earlier keep running and stay on the row as background evidence
            row["engine_v4"], row["engine"], row["levels"] = row["engine"], v5["engine"], v5["levels"]
            row.pop("stock_verdicts", None)
            head = v5["engine"].get("headline") or {}
            row["confidence"] = {"score": head.get("confidence"), "band": head.get("band"), "kind": "engine_v5"} if head.get("confidence") is not None else None
        if not stale and not stale_close and research_close is not None:      # the decision log: what every engine said on this session, written once
            log_items.extend(decision_log.items_for(instrument.id, research_close, sections, eng_v3.get(instrument.id) or {}, row["engine_v4"] if v5 is not None else row["engine"]))
        # The engine (V5, or V4 for a brief without V5) is the single user-facing verdict. Earlier versions remain stored and continue running as background evidence.
        if row["held"] and row["bucket"] == "not_enough_data" and v5 is None:
            row["bucket"], row["action"] = "hold", "In your portfolio: the latest research does not have enough evidence for a new verdict."
        if row["bucket"] != "stale_data" and (v5 is not None or row["bucket"] != "not_enough_data"):
            previous_candidate = row["bucket"] in ("buy", "setup_waiting", "radar")
            decisions = [row["engine"]["horizons"][h]["decision"] for h in HORIZONS]
            reviews = [h for h in HORIZONS if row["engine"]["horizons"][h]["decision"] == "review_exit"]
            if row["held"] and reviews:
                # a review on any horizon outranks a buy on another: the holding is listed first under Held stocks and no adding is suggested
                why = next(iter(row["engine"]["horizons"][reviews[0]].get("why") or []), None)
                row["holding_review"] = {"horizons": reviews, "reason": why}
                row["bucket"], row["action"] = "hold", (f"Review this holding: the {' and '.join(HORIZON_TEXT.get(h, h) for h in reviews)} view says review"
                                                        + (f" ({why.rstrip('.')})." if why else ".") + " Do not add to it until reviewed.")
            elif row["held"] and any(decision in BUY_VERDICTS for decision in decisions):
                row["bucket"], row["action"] = "hold", f"Already held ({row.get('held_text') or 'in your portfolio'}): the latest verdict is actionable at its stated levels."
            elif "buy_now" in decisions:
                row["bucket"], row["action"] = "buy", "Ready to buy: the latest research verdict is buy now."
            elif "buy_on_trigger" in decisions:
                row["bucket"], row["action"] = "setup_waiting", "Wait for the entry price: the latest research verdict is buy on trigger."
            elif row["held"]:
                row["bucket"], row["action"] = "hold", "In your portfolio: review the latest research verdict before changing your position."
            elif "watch" in decisions and previous_candidate:
                row["bucket"], row["action"] = "radar", "On radar: the latest research verdict is watch."
            elif ("not_assessable" in decisions) if v5 is None else all(d == "not_assessable" for d in decisions):
                row["bucket"], row["action"] = "not_enough_data", "Not enough current evidence for a verdict."
            else:
                row["bucket"], row["action"] = "no_new_entry", "The latest research verdict does not support a new entry."
        win = row.pop("_win", {})
        row["calls"] = []                                                  # filled by call_book.lock_rows below
        row["verdict_as_of"] = verdict_day[instrument.id].isoformat() if instrument.id in verdict_day else None
        if instrument.id not in base_ids and row["bucket"] not in WIDE_SHOWN_BUCKETS and instrument.id not in locked_ids:
            continue
        for h, hv in row["horizons"].items():
            if isinstance(hv.get("buy_confidence"), dict) and win.get(h):
                hv["buy_confidence"]["win_confidence"] = win[h]
        if isinstance(row.get("confidence"), dict):
            best = next((win[h] for h in HORIZONS if win.get(h) and isinstance((row["horizons"].get(h) or {}).get("buy_confidence"), dict)), None)
            if best:
                row["confidence"]["win_confidence"] = best
        rows.append(row)
    decision_log.record(db, user_id, log_items, now)
    try:
        tracked = call_book.lock_rows(db, user_id, rows, now)
    except Exception as exc:  # noqa: BLE001 - the report never fails for the calls list
        db.rollback()
        logger.warning("call_book_lock_failed error_class=%s", type(exc).__name__)
        tracked = {"calls": [], "summary": None}
    wider_rows = sum(1 for r in rows if r.get("wider_market"))
    rows_own = [r for r in rows if not r.get("wider_market")]
    researched = [r["researched_at"] for r in rows_own if r.get("researched_at")]
    listed = (listed_counts() or {}) if settings.research_all_listed_enabled else {}
    coverage = {"universe": len(rows_own), "researched_current": sum(1 for r in rows_own if r.get("researched_at") and not r.get("stale") and not r.get("stale_close")),
                "stale": sum(1 for r in rows_own if r.get("researched_at") and r.get("stale")),
                "not_current": sum(1 for r in rows_own if r.get("not_enough_kind") == "not_current"), "insufficient_evidence": sum(1 for r in rows_own if r.get("not_enough_kind") == "insufficient_evidence"), "never_researched": sum(1 for r in rows_own if not r.get("researched_at")),
                "last_research_at": max(researched) if researched else None,
                "universe_rule": f"Stocks only (funds and ETFs excluded): your watchlists, every stock you hold or have a recorded transaction in, and the whole Market watch master list. {len(rows_own)} stocks today."
                                 + (f" Every other NSE and BSE listed company ({listed.get('listed_companies', 0)} in the Dhan list, one listing each) is researched too and shown here only with a buy signal: {wider_rows} today." if listed else ""),
                "wider_market": {"listed_companies": listed.get("listed_companies"), "nse": listed.get("nse"), "bse_only": listed.get("bse_only"), "shown": wider_rows} if listed else None,
                "schedule": "Researched automatically after 16:30 IST on trading days (your own stocks first, then the rest of NSE and BSE; an unfinished pass continues overnight and over weekends, never 09:00-16:30 on a trading day), at app start-up, and within minutes of a stock being added."}
    buckets_all = BUCKETS_V2 if (settings.levels_v2_active or settings.stock_verdict_enabled or any(r["bucket"] not in BUCKETS for r in rows)) else BUCKETS
    order = {b: i for i, b in enumerate(buckets_all)}
    rows.sort(key=lambda r: (order[r["bucket"]], -((r.get("confidence") or {}).get("score") or ((r.get("horizons") or {}).get("positional") or {}).get("score") or 0), r["symbol"]))
    return {"as_of": now.isoformat(), "buckets": {b: sorted((r for r in rows if r["bucket"] == b), key=lambda r: not r.get("holding_review")) for b in buckets_all},
            "counts": {b: sum(r["bucket"] == b for r in rows) for b in buckets_all}, "coverage": coverage, "tracked_calls": tracked,
            "scope": "Swing, positional and long-term only. Intraday scanning is separate.",
            "disclaimer": "Decision support, not investment advice. Levels are computed from completed daily bars and are not orders."}
