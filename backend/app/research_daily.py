"""Daily backend research for each user's universe: watchlists, held stocks, the whole Market watch master list, then every other stock listed on NSE and BSE.

Runs after the NSE close on trading days (and once at startup to catch up), one instrument at a time, using the same pipeline as the Research page, so every figure still
comes from Python over stored data. A stock already researched today (IST) is skipped. Nothing here places an order or implies one.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.models import (Instrument, InstrumentResearchRun, Portfolio, PortfolioTransaction, User, Watchlist, WatchlistInstrument)
from app.services import research_pipeline
from app.services.trading_calendar import is_session_day

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
RUN_AFTER = dtime(16, 30)   # after the NSE close, once the day's final candle is published
MARKET_WINDOW_START = dtime(9, 0)   # the whole-market pass pauses from here until RUN_AFTER on a trading day, so it never competes with live market data


def due_today(now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.time() >= RUN_AFTER and is_session_day(local.date())


def may_catch_up(now: datetime) -> bool:
    """A pass that has not finished (the whole NSE + BSE list takes many hours) carries on overnight, before the next open and through weekends and holidays,
    but not during a trading day's 09:00-16:30 IST window."""
    local = now.astimezone(IST)
    return not is_session_day(local.date()) or not (MARKET_WINDOW_START <= local.time() < RUN_AFTER)


def priority_universe(db: Session, user_id: UUID) -> list[Instrument]:
    """Watchlists plus every stock with a recorded portfolio transaction (researched first, and immediately when newly added)."""
    watched = select(WatchlistInstrument.instrument_id).join(Watchlist, Watchlist.id == WatchlistInstrument.watchlist_id).where(Watchlist.user_id == user_id)
    held = select(PortfolioTransaction.instrument_id).join(Portfolio, Portfolio.id == PortfolioTransaction.portfolio_id).where(
        Portfolio.user_id == user_id, PortfolioTransaction.instrument_id.is_not(None))
    return list(db.scalars(select(Instrument).where(
        Instrument.id.in_(watched) | Instrument.id.in_(held), Instrument.country == "IN", Instrument.asset_class == "equity",
        Instrument.is_synthetic.is_(False)).order_by(Instrument.symbol)))


def user_universe(db: Session, user_id: UUID, *, include_master: bool = True) -> list[Instrument]:
    """Priority stocks first, then the whole Market watch master list (the owner's scan universe). De-duplicated, NSE equity only."""
    from app.services import instrument_kind
    out = [i for i in priority_universe(db, user_id) if not instrument_kind.is_fund(i)]      # ETFs / index / liquid / gilt funds are not stocks: no stock research for them
    if include_master:
        seen = {i.id for i in out}
        try:
            from app.services import lab
            for inst in lab.master_instruments(db, user_id):
                if inst.id not in seen and inst.country == "IN" and inst.asset_class == "equity" and not inst.is_synthetic and not instrument_kind.is_fund(inst):
                    seen.add(inst.id)
                    out.append(inst)
        except Exception as exc:  # noqa: BLE001 - a master-list problem must not stop research of the priority stocks
            logger.warning("research_master_universe_failed error_class=%s", type(exc).__name__)
    return out


def research_universe(db: Session, user_id: UUID) -> list[Instrument]:
    """The nightly research and multibagger universe: ``user_universe`` first (unchanged order), then every other company listed on NSE or BSE
    (``listed_universe``: one listing per company, NSE preferred). Without a loaded Dhan master, or with ``research_all_listed_enabled`` off, it is ``user_universe``."""
    out = user_universe(db, user_id)
    if not settings.research_all_listed_enabled:
        return out
    try:
        from app.services import listed_universe
        seen = {i.id for i in out}
        out.extend(i for i in listed_universe.listed_instruments(db) if i.id not in seen and i.country == "IN" and i.asset_class == "equity")
    except Exception as exc:  # noqa: BLE001 - the listed-company list must never stop research of the owner's own universe
        db.rollback()
        logger.warning("research_listed_universe_failed error_class=%s", type(exc).__name__)
    return out


def researched_since(db: Session, user_id: UUID, start: datetime) -> set[UUID]:
    """Instrument ids with a run started at or after ``start`` (one query for the whole universe instead of one per stock)."""
    return set(db.scalars(select(InstrumentResearchRun.instrument_id).where(
        InstrumentResearchRun.user_id == user_id, InstrumentResearchRun.status.in_(("complete", "partial", "running")),
        InstrumentResearchRun.started_at >= start).distinct()))


CLOSE_RETRY_MINUTES = 60     # a run that missed the session's close is tried again after this long (sooner once the close is stored)
CLOSE_RETRY_ATTEMPTS = 4     # at most this many runs per session for a stock whose close never arrives (suspended, no trade that day)
RUNNING_STALE_AFTER = timedelta(minutes=15)   # a run still "running" after this long was cut off (the same recovery window research_pipeline uses)


def _bar_day(value: object) -> date | None:
    """IST session date of a stored ISO bar timestamp (``technicals.latest_bar``), or None."""
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(IST).date()


def done_with_close(db: Session, user_id: UUID, now: datetime) -> set[UUID]:
    """Stocks whose research for the last completed session is finished: the newest run since the session's close used that session's candle, or is still running.
    A run that used an older close is done only once it has been retried CLOSE_RETRY_ATTEMPTS times, or tried within CLOSE_RETRY_MINUTES while the close is still not stored."""
    from app.models import InstrumentResearchBrief, MarketBar
    from app.services.research_report import last_completed_session, session_cutoff
    cutoff, completed = session_cutoff(now).astimezone(timezone.utc), last_completed_session(now)
    used = InstrumentResearchBrief.sections["technicals"]["latest_bar"].as_string()
    rows = db.execute(select(InstrumentResearchRun.instrument_id, InstrumentResearchRun.started_at, InstrumentResearchRun.status, used)
                      .outerjoin(InstrumentResearchBrief, InstrumentResearchBrief.run_id == InstrumentResearchRun.id)
                      .where(InstrumentResearchRun.user_id == user_id, InstrumentResearchRun.status.in_(("complete", "partial", "running")),
                             InstrumentResearchRun.started_at >= cutoff)).all()
    runs: dict[UUID, list[tuple[datetime, str, date | None]]] = {}
    for iid, started, status, bar in rows:
        runs.setdefault(iid, []).append(((started if started.tzinfo else started.replace(tzinfo=timezone.utc)), status, _bar_day(bar)))
    waiting: dict[UUID, tuple[datetime, int]] = {}
    done: set[UUID] = set()
    for iid, items in runs.items():
        items.sort(key=lambda r: r[0])
        last_start, status, bar_day = items[-1]
        if status == "running" and now - last_start >= RUNNING_STALE_AFTER:
            continue                     # left running by a restart or crash: not done; the next run marks it failed and researches the stock again
        if status == "running" or (bar_day is not None and bar_day >= completed) or len(items) >= CLOSE_RETRY_ATTEMPTS:
            done.add(iid)
        else:
            waiting[iid] = (last_start, len(items))
    if waiting:
        ids = list(waiting)
        stored: dict[UUID, date] = {}
        for offset in range(0, len(ids), 1000):
            for iid, ts in db.execute(select(MarketBar.instrument_id, func.max(MarketBar.timestamp)).where(
                    MarketBar.instrument_id.in_(ids[offset:offset + 1000]), MarketBar.interval == "1d", MarketBar.is_synthetic.is_(False)).group_by(MarketBar.instrument_id)):
                stored[iid] = (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).astimezone(IST).date()
        for iid, (last_start, _count) in waiting.items():
            close_now_stored = (stored.get(iid) or date.min) >= completed
            if not close_now_stored and now - last_start < timedelta(minutes=CLOSE_RETRY_MINUTES):
                done.add(iid)
    return done


def researched_on(db: Session, user_id: UUID, instrument_id: UUID, now: datetime, hours: float | None = None) -> bool:
    """With ``hours``, a run started within that many hours counts. Without, a run started after the newest completed session's close counts (so a weekend or holiday
    restart does not redo Friday's research, and each trading evening redoes every stock once)."""
    if hours is None:
        from app.services.research_report import session_cutoff
        start = session_cutoff(now)
    else:
        start = now - timedelta(hours=hours)
    return db.scalar(select(InstrumentResearchRun.id).where(
        InstrumentResearchRun.user_id == user_id, InstrumentResearchRun.instrument_id == instrument_id,
        InstrumentResearchRun.status.in_(("complete", "partial", "running")), InstrumentResearchRun.started_at >= start).limit(1)) is not None


_IN_FLIGHT: set[tuple[UUID, UUID]] = set()
_IN_FLIGHT_LOCK = threading.Lock()


def pending_new(db: Session, user_id: UUID) -> list[Instrument]:
    """Stocks in the user's universe with no research run at all yet (newly added)."""
    universe = user_universe(db, user_id, include_master=False)
    if not universe:
        return []
    researched = set(db.scalars(select(InstrumentResearchRun.instrument_id).where(        # one query, not one per stock (this runs on every Daily report visit)
        InstrumentResearchRun.user_id == user_id, InstrumentResearchRun.instrument_id.in_([i.id for i in universe])).distinct()))
    return [i for i in universe if i.id not in researched]


def kick_missing(user_id: UUID) -> list[str]:
    """Start research in a background thread for newly added stocks; returns their symbols (so the page can show 'researching')."""
    with Session(engine) as db:
        todo = [(i.id, i.symbol) for i in pending_new(db, user_id)]
    started = [sym for iid, sym in todo if (user_id, iid) in _IN_FLIGHT]
    fresh = [(iid, sym) for iid, sym in todo if (user_id, iid) not in _IN_FLIGHT]
    if fresh:
        with _IN_FLIGHT_LOCK:
            for iid, _ in fresh:
                _IN_FLIGHT.add((user_id, iid))

        def work() -> None:
            for iid, sym in fresh:
                try:
                    with Session(engine) as db:
                        instrument = db.get(Instrument, iid)
                        if instrument is not None:
                            research_pipeline.run_instrument_research(db, user_id, instrument)
                            from app.services import report_store
                            report_store.refresh_in_background(user_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("research_new_stock_failed symbol=%s error_class=%s", sym, type(exc).__name__)
                finally:
                    with _IN_FLIGHT_LOCK:
                        _IN_FLIGHT.discard((user_id, iid))
        threading.Thread(target=work, name="research-new-stocks", daemon=True).start()
    return started + [sym for _, sym in fresh]


def run_new_stocks_all_users() -> int:
    with Session(engine) as db:
        user_ids = list(db.scalars(select(User.id).where(User.email_verified.is_(True))))
    return sum(len(kick_missing(u)) for u in user_ids)


_last_blue_sky_review: str | None = None


def _start_nse_nightly(user_id: UUID) -> None:
    from app.config import settings
    if not (settings.nse_results_enabled or settings.nse_shareholding_enabled):
        return

    if not _nse_nightly_running.acquire(blocking=False):
        logger.warning("nse_nightly_skipped reason=previous_run_still_going")   # two polite NSE clients at once double the request rate and trip NSE's block
        return

    def run() -> None:
        try:
            from app.services import nse_data
            with Session(engine) as db:
                out = nse_data.nightly(db, user_id)
                logger.info("nse_nightly stopped=%s stocks=%d", out.get("stopped"), len(out.get("results") or out.get("shareholding") or {}))
        except Exception as exc:  # noqa: BLE001
            logger.warning("nse_nightly_thread_failed error_class=%s", type(exc).__name__)
        finally:
            _nse_nightly_running.release()
    threading.Thread(target=run, name="nse-nightly", daemon=True).start()


_nse_nightly_running = threading.Lock()


def _blue_sky_review_once_a_day(now: datetime) -> None:
    """Nexus v2: follow the shadow ladders forward and log the provisional blue-sky review (a WARNING only when the owner must be told). At most once per day; never raises.

    Each step runs on its own: one failing step (an NSE file, a Dhan request) used to skip every later one (call book, verdicts, ML screener) for the
    whole session. Before 16:30 IST on the session day itself nothing runs, so a deploy just after the close never uses up the day on a candle that is
    not published yet."""
    global _last_blue_sky_review
    from app.services.research_report import last_completed_session
    session = last_completed_session(now)
    local = now.astimezone(IST)
    if session == local.date() and local.time() < RUN_AFTER:
        return
    today = session.isoformat()     # once per completed session (not per calendar day): an overnight catch-up cycle after midnight must not use up the next evening's run
    if _last_blue_sky_review == today:
        return
    _last_blue_sky_review = today

    def step(name: str, fn) -> None:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - logged; the remaining steps still run
            logger.warning("nightly_step_failed step=%s error_class=%s", name, type(exc).__name__)

    try:
        from app.services import multibagger_loader, price_crosscheck, shadow_outcomes
        with Session(engine) as db:
            def fresh(fn):
                def run() -> None:
                    try:
                        fn()
                    except Exception:
                        db.rollback()      # a failed step must not leave the shared session unusable for the next one
                        raise
                return run
            step("price_crosscheck", fresh(lambda: price_crosscheck.log_nightly(db)))          # Dhan vs NSE bhavcopy closes: flags stocks off by more than 1% (excluded from backtests)
            from app.services import delivery_ingest
            step("delivery", fresh(lambda: delivery_ingest.log_nightly(db)))                  # Phase 7b: delivery % from the NSE full bhavcopy (last 5 sessions, tracked symbols)
            from app.services import futures_oi_topup
            step("futures_oi", futures_oi_topup.start_thread)                                 # zone board: daily futures open interest for F&O stocks (Dhan data requests only), in its own thread
            from app.services import benchmark_index
            step("nifty_index", fresh(lambda: logger.info("nifty_index_refresh %s", benchmark_index.refresh_from_dhan(db))))   # the verdict's relative strength needs a current index
            from app.services import call_book, forward_record, stock_verdict
            from app.research.ml_screener import daily_scan as ml_screener_daily_scan
            for user_id in db.scalars(select(User.id).where(User.email_verified.is_(True))).all():
                step("nse_nightly", lambda: _start_nse_nightly(user_id))                    # NSE shareholding + filed results (flags off in code, on in the owner's .env); its own slow, polite thread
                step("shadow_outcomes", fresh(lambda: shadow_outcomes.log_review(db, user_id)))
                step("multibagger", fresh(lambda: multibagger_loader.log_nightly(db, user_id)))      # Phase 6: the engine always runs in shadow mode; the flag only decides whether results are shown or used
                step("stock_verdict", fresh(lambda: stock_verdict.log_nightly(db, user_id)))         # Phase 7: the stock verdict, shadow mode whatever the flag says
                step("call_book", fresh(lambda: call_book.nightly(db, user_id, now)))                # locked buy calls: today's candle for each, status on the daily bars, a dated note when the view changes
                step("ml_screener", fresh(lambda: ml_screener_daily_scan.log_nightly(db, user_id)))  # ML screener: same-day filtration ranking, visible by default (not shadow)
                step("forward_record", fresh(lambda: forward_record.run_if_due(db, user_id)))        # Phase 7b: weekly forward record of the shadow verdicts and classes (stores at most one report per 6 days)
    except Exception as exc:  # noqa: BLE001
        logger.warning("blue_sky_review_hook_failed error_class=%s", type(exc).__name__)


REPORT_REBUILD_EVERY_SECONDS = 1800
_last_report_rebuild = 0.0


def _rebuild_reports(summary: dict[str, int], key: str) -> None:
    """After research ran, rebuild each owner's stored daily report once (in the background): the endpoint serves the stored copy, never a per-request rebuild.
    While the whole-market pass is still running (``capped``), at most once every 30 minutes; always when a pass finishes."""
    global _last_report_rebuild
    if not summary.get(key):
        return
    if summary.get("capped") and time.monotonic() - _last_report_rebuild < REPORT_REBUILD_EVERY_SECONDS:
        return
    _last_report_rebuild = time.monotonic()
    from app.services import report_store
    with Session(engine) as db:
        for user_id in db.scalars(select(User.id).where(User.email_verified.is_(True))).all():
            report_store.refresh_in_background(user_id)


def run_cycle(now: datetime | None = None) -> dict[str, int]:
    summary = _run_cycle(now)
    _rebuild_reports(summary, "researched")
    return summary


def _run_cycle(now: datetime | None = None) -> dict[str, int]:
    """Research every not-yet-done stock of every verified user, up to the per-cycle cap. Failures are counted, never hidden. ``capped`` = stocks are still waiting."""
    now = now or datetime.now(timezone.utc)
    _blue_sky_review_once_a_day(now)
    summary = {"researched": 0, "skipped": 0, "failed": 0, "capped": 0}
    with Session(engine) as db:
        user_ids = list(db.scalars(select(User.id).where(User.email_verified.is_(True))))
    for user_id in user_ids:
        with Session(engine) as db:
            try:   # the benchmark (NIFTY 50 or a tracking ETF) needs history too, or relative strength stays "not scored"
                for sym in research_pipeline.BENCHMARK_SYMBOLS:
                    bench = db.scalar(select(Instrument).where(func.upper(Instrument.symbol) == sym, Instrument.is_synthetic.is_(False)).limit(1))
                    if bench is not None:
                        research_pipeline.ensure_daily_history(db, bench, user_id)
                        break
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                logger.warning("research_benchmark_history_failed error_class=%s", type(exc).__name__)
            done = done_with_close(db, user_id, now)     # a run that used an older close is retried once the session's close is stored (or after an hour)
            from app.services import call_book
            done |= call_book.skip_research(db, user_id, now)    # a stock with a locked call is re-researched every few days, not nightly (its candle is kept current by the call book)
            for instrument in research_universe(db, user_id):
                if instrument.id in done:
                    summary["skipped"] += 1
                    continue
                if summary["researched"] + summary["failed"] >= settings.research_daily_max_per_cycle:
                    summary["capped"] = 1
                    return summary
                try:
                    research_pipeline.run_instrument_research(db, user_id, instrument)
                    summary["researched"] += 1
                except Exception as exc:  # noqa: BLE001 - one stock must not stop the batch
                    db.rollback()
                    summary["failed"] += 1
                    logger.warning("research_daily_failed symbol=%s error_class=%s", instrument.symbol, type(exc).__name__)
                time.sleep(settings.research_daily_pause_seconds)
    return summary


RADAR_WINDOW = (dtime(9, 0), dtime(20, 0))     # IST: rechecked through the trading day and after the evening candle, not overnight
_last_radar_pass = 0.0


def radar_pass(now: datetime | None = None) -> dict[str, int]:
    summary = _radar_pass(now)
    _rebuild_reports(summary, "checked")
    return summary


def _radar_pass(now: datetime | None = None) -> dict[str, int]:
    """Re-research stocks on the radar (a buy signal but no entry range yet) far more often than the nightly cycle.

    Technicals use COMPLETED daily candles, so the benefit is catching a fresh candle, a finished history backfill, a reconnected Dhan session, or
    new news/fundamentals quickly. Bounded per pass; the same pipeline, so every number still comes from Python over stored data."""
    from app.services import research_report
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(IST)
    summary = {"checked": 0, "failed": 0}
    if not is_session_day(local.date()) or not (RADAR_WINDOW[0] <= local.time() <= RADAR_WINDOW[1]):
        return summary
    with Session(engine) as db:
        user_ids = list(db.scalars(select(User.id).where(User.email_verified.is_(True))))
    for user_id in user_ids:
        with Session(engine) as db:
            for instrument in user_universe(db, user_id):
                if summary["checked"] + summary["failed"] >= settings.research_radar_max_per_pass:
                    return summary
                latest = research_pipeline.latest_brief(db, user_id, instrument.id)
                if latest is None or not research_report.is_radar(latest[1].sections or {}):
                    continue
                if researched_on(db, user_id, instrument.id, now, settings.research_radar_recheck_hours):
                    continue
                try:
                    research_pipeline.run_instrument_research(db, user_id, instrument)
                    summary["checked"] += 1
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    summary["failed"] += 1
                    logger.warning("research_radar_failed symbol=%s error_class=%s", instrument.symbol, type(exc).__name__)
                time.sleep(settings.research_daily_pause_seconds)
    return summary


async def research_daily_loop() -> None:
    await asyncio.sleep(120)
    first = True    # on startup always catch up anything not researched since the last completed session, even outside the nightly window
    more = False    # the last cycle stopped at its cap: stocks are still waiting
    while True:
        try:
            now = datetime.now(timezone.utc)
            if first or due_today(now) or (more and may_catch_up(now)):
                first = False
                summary = await asyncio.to_thread(run_cycle)
                more = bool(summary.get("capped"))
                logger.info("research_daily_cycle %s", summary)
        except Exception as exc:  # noqa: BLE001 - the loop must survive any single failure
            logger.warning("research_daily_cycle_failed error_class=%s", type(exc).__name__)
        global _last_radar_pass
        if time.monotonic() - _last_radar_pass >= 1800:       # radar stocks are rechecked every 30 minutes (when their last run is old enough)
            _last_radar_pass = time.monotonic()
            try:
                logger.info("research_radar_pass %s", await asyncio.to_thread(radar_pass))
            except Exception as exc:  # noqa: BLE001
                logger.warning("research_radar_pass_failed error_class=%s", type(exc).__name__)
        try:
            await asyncio.to_thread(run_new_stocks_all_users)    # newly added stocks are researched within minutes, not at the next nightly run
        except Exception as exc:  # noqa: BLE001
            logger.warning("research_new_stocks_failed error_class=%s", type(exc).__name__)
        await asyncio.sleep(settings.research_daily_busy_sleep_seconds if more and may_catch_up(datetime.now(timezone.utc)) else 300)   # no 5-minute gap between batches while stocks wait
