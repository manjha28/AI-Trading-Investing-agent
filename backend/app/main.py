import asyncio
import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.auth import router as auth_router
from app.api.alerts import router as alerts_router
from app.api.brokers import router as brokers_router
from app.api.corporate_actions import router as corporate_actions_router
from app.api.news import router as news_router
from app.api.delta_depth import router as delta_depth_router
from app.api.delta_scanner import router as delta_scanner_router
from app.api.zone_board import router as zone_board_router
from app.api.market_watch_stats import router as market_watch_stats_router
from app.api.multibagger_ml import router as multibagger_ml_router
from app.api.ipo import router as ipo_router
from app.api.crypto_zone_board import router as crypto_zone_board_router
from app.api.delta_research import router as delta_research_router
from app.api.execution import router as execution_router
from app.api.forward_tests import live_router as dhan_live_router, router as forward_tests_router
from app.dhan_master_warm import dhan_master_warm_loop
from app.master_bar_refresh import master_bar_refresh_loop
from app.forward_test_scheduler import breakout_paper_loop, crypto_paper_loop, forward_test_loop
from app.api.crypto_delta import router as crypto_delta_router
from app.api.crypto_delta_live import router as crypto_delta_live_router
from app.api.dhan_reconciliation import router as dhan_reconciliation_router
from app.delta_research.collector import delta_research_manager
from app.api.position_theses import router as position_theses_router
from app.api.strategies import router as strategies_router
from app.api.signals_lab import router as signals_lab_router
from app.api.var_strategy import router as var_strategy_router
from app.api.costs import router as costs_router
from app.api.derivatives import router as derivatives_router
from app.db import engine as _db_engine
from app.leader_lock import LeaderElection, run_as_leader
from app.services import fundamentals_feed
from app.api.market_stream import router as market_stream_router
from app.api.research import router as research_router
from app.api.health import router as health_router
from app.api.status import router as status_router
from app.api.market_data import (
    dhan_live_feed_hub,
    indicators_router,
    router as market_data_router,
)
from app.api.portfolios import router as portfolios_router
from app.api.portfolio_transactions import router as portfolio_transactions_router
from app.api.trades import router as trades_router
from app.config import settings
from app.db import engine
from app.services.news_sentiment import analyze_news_items
from sqlalchemy.orm import Session
from app.market_data_scheduler import (
    alert_evaluation_loop,
    dhan_backend_capture_loop,
    corporate_action_sync_loop,
    universe_close_refresh_loop,
    market_data_refresh_loop,
    portfolio_snapshot_loop,
)


class BrokerCallbackAccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        arguments = record.args
        if isinstance(arguments, tuple) and len(arguments) >= 5:
            request_path = arguments[2]
            if isinstance(request_path, str) and "/api/v1/brokers/" in request_path and "/callback" in request_path:
                record.args = (*arguments[:2], request_path.split("?", 1)[0] + "?<redacted>", *arguments[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(BrokerCallbackAccessLogFilter())


def _delta_live_off_at_start() -> None:
    from app.delta_execution import service as delta_live
    try:
        with Session(engine) as db:
            delta_live.reset_all_off(db)
    except Exception:  # noqa: BLE001 - never stops the app starting; the live loop refuses to send unless armed
        logging.getLogger("delta_execution").exception("delta_live_reset_failed")


def _process_sentiment_batch() -> None:
    with Session(engine) as db:
        analyze_news_items(db, limit=500, period_days=3650)
        try:
            from app.services import news_sentiment
            if news_sentiment.stored_is_stale(db):
                news_sentiment.precompute_aggregates(db)           # the pages read these rows; the job builds them
        except Exception:  # noqa: BLE001 - a precompute failure must not stop the analysis batch; pages then compute on demand
            logging.getLogger(__name__).warning("sentiment aggregate precompute failed")


async def news_sentiment_processing_loop() -> None:
    """Drain persisted news in bounded batches; pending rows survive restarts."""
    while True:
        try:
            await asyncio.to_thread(_process_sentiment_batch)
        except Exception as error:
            logging.getLogger(__name__).warning(
                "Scheduled news sentiment batch failed error_class=%s", type(error).__name__
            )
        await asyncio.sleep(30)


from app import process_role as _role

scheduler_election = LeaderElection(_db_engine, _role.lock_key())   # the web process and the worker each hold their own lock (app/process_role.py)


async def _not_here() -> None:
    return None


def _leader(loop_factory, name: str) -> "asyncio.Task":
    """Start a periodic loop that only runs on the elected scheduler leader (see app/leader_lock.py), and only in the process whose role runs it
    (app/process_role.py); elsewhere a finished no-op task stands in, so the shutdown code needs no change."""
    if not _role.runs_here(name):
        return asyncio.create_task(_not_here())
    if not settings.scheduler_leader_election_enabled:
        task = asyncio.create_task(_supervised(loop_factory, name))
    else:
        task = asyncio.create_task(run_as_leader(scheduler_election, loop_factory, name))
    _BACKGROUND_TASKS.add(task)                     # asyncio keeps only weak references: an unreferenced loop task can be collected and its error never logged
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


_BACKGROUND_TASKS: set = set()


async def _supervised(loop_factory, name: str, restart_seconds: float = 30.0) -> None:
    """Without leader election: run the loop, and restart it after a pause if it crashes (a clean return ends it)."""
    while True:
        try:
            await loop_factory()
            return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a crashed data loop must come back, not stay dead until the next deploy
            logging.getLogger(__name__).exception("Background loop %s crashed; restarting in %ss", name, restart_seconds)
            await asyncio.sleep(restart_seconds)


import logging as _logging
_logging.getLogger("yfinance").setLevel(_logging.CRITICAL)   # Yahoo's own 401 spam; the shared circuit breaker (app/yahoo_guard.py) reports the pause once


def background_loops_enabled() -> bool:
    """False under tests, and when SCHEDULER_DISABLED is set: then no periodic loop, job worker, recorder or paper test starts."""
    return "pytest" not in sys.modules and not settings.scheduler_disabled


@asynccontextmanager
async def lifespan(_app: FastAPI):
    web = _role.serves_web()
    if web:
        await dhan_live_feed_hub.start()                              # the live feed sockets belong to the web process only: a second copy would knock the first off
    run_background = background_loops_enabled()
    scheduler_task = None
    snapshot_task = None
    alert_task = None
    delta_task = None
    dhan_capture_task = None
    sentiment_task = None
    fundamentals_task = None
    corporate_task = None
    news_ingest_task = None
    research_daily_task = None
    keepalive_task = None
    valuation_task = None
    universe_task = None
    forward_task = None
    master_warm_task = None
    master_bars_task = None
    derivatives_tasks: list = []
    jobs_task = None
    watchdog_task = None
    if run_background and web:
        _delta_live_off_at_start()                                    # owner, 30 Nov: Delta live is OFF after every deploy or restart
    if run_background:
        from app.loop_watchdog import watch_event_loop
        watchdog_task = asyncio.create_task(watch_event_loop())       # logs what blocked the event loop (a blocked loop drops the broker feeds)
    if run_background:
        # Every asyncio.to_thread in this process (feed writes, tick handling, leader heartbeats, passes) shares the default executor, which is only
        # min(32, cpus + 4) threads: on a small VM a few long passes queue the feed's own writes behind them. A larger pool keeps short work moving.
        from concurrent.futures import ThreadPoolExecutor
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=settings.default_executor_threads, thread_name_prefix="nexus-bg"))
    if settings.job_worker_enabled and run_background and _role.runs_here("jobs"):
        from app.jobs_worker import job_worker_loop
        jobs_task = asyncio.create_task(_supervised(job_worker_loop, "jobs"))
    if run_background:
        snapshot_task = _leader(portfolio_snapshot_loop, 'portfolio_snapshot')
        dhan_capture_task = _leader(dhan_backend_capture_loop, 'dhan_capture')
        alert_task = _leader(alert_evaluation_loop, 'alert_evaluation')
        sentiment_task = _leader(news_sentiment_processing_loop, 'news_sentiment')
    if settings.market_data_scheduler_enabled and run_background:
        scheduler_task = _leader(market_data_refresh_loop, 'market_data_refresh')
    if settings.corporate_action_sync_enabled and run_background:
        corporate_task = _leader(corporate_action_sync_loop, 'corporate_actions')
    if settings.news_ingest_enabled and run_background:
        from app.news_ingestion import news_ingest_loop
        news_ingest_task = _leader(news_ingest_loop, 'news_ingest')
    if run_background:
        from app.dhan_token_keepalive import dhan_token_keepalive_loop
        keepalive_task = _leader(dhan_token_keepalive_loop, 'dhan_token_keepalive')
    if settings.valuation_refresh_enabled and run_background:
        from app.valuation_refresh import valuation_refresh_loop
        valuation_task = _leader(valuation_refresh_loop, 'valuation_refresh')
    if settings.research_daily_enabled and run_background:
        from app.research_daily import research_daily_loop
        research_daily_task = _leader(research_daily_loop, 'research_daily')
        from app.services.report_store import report_refresh_loop
        if _role.role() == "worker":
            _leader(report_refresh_loop, 'daily_report')              # split deployment only: with one process, a page visit still rebuilds in the background as before
    if settings.universe_close_refresh_enabled and run_background:
        universe_task = _leader(universe_close_refresh_loop, 'universe_closes')
    if run_background:
        master_warm_task = asyncio.create_task(dhan_master_warm_loop())      # every process warms its own in-memory copy
    if settings.master_bar_refresh_enabled and run_background:
        master_bars_task = _leader(master_bar_refresh_loop, 'master_bars')
    if settings.dhan_snapshot_refresh_enabled and run_background:
        from app.dhan_snapshot_refresh import dhan_snapshot_refresh_loop
        _leader(dhan_snapshot_refresh_loop, 'dhan_snapshot')
    if settings.daily_close_refresh_enabled and run_background:
        from app.daily_close_refresh import daily_close_refresh_loop
        _leader(daily_close_refresh_loop, 'daily_closes')
    if settings.ipo_watch_enabled and run_background:
        from app.research.ipo.watch import ipo_watch_loop
        _leader(ipo_watch_loop, 'ipo_watch')                     # IPO analyser: 30-minute bid readings while an issue is open, and the evening refresh (needs IPO_NSE_ENABLED too)
    if settings.delta_book_recorder_enabled and run_background:
        from pathlib import Path as _P

        from app.delta_lab.recorder import Recorder

        async def delta_book_recorder_loop() -> None:
            await Recorder(["BTCUSD", "ETHUSD"], _P(settings.delta_book_dir)).run()
        _leader(delta_book_recorder_loop, 'delta_book')
    if settings.delta_paper_enabled and run_background:
        async def delta_paper_loop() -> None:
            import time as _time

            from app.delta_lab import paper, round3_status
            start, last_status = paper.start_timestamp(), 0.0
            while True:
                try:
                    await asyncio.to_thread(paper.run_cycle, start)
                    if _time.time() - last_status > 3600:
                        await asyncio.to_thread(round3_status.write_all)
                        last_status = _time.time()
                except Exception as error:  # noqa: BLE001 - the paper test must never disturb the app; the heartbeat shows a stall
                    logging.getLogger(__name__).warning("delta paper cycle failed error_class=%s", type(error).__name__)
                await asyncio.sleep(60)
        _leader(delta_paper_loop, 'delta_paper')
    if run_background:
        from app.universe_quote_refresh import universe_quote_refresh_loop
        _leader(universe_quote_refresh_loop, 'universe_quotes')       # today's price for every Market watch stock, one bulk request a minute in market hours
    if settings.buy_band_alerts_enabled and run_background:
        from app.buy_band_alerts import buy_band_alert_loop
        _leader(buy_band_alert_loop, 'buy_band_alerts')              # Telegram: Buy now / Buy on trigger stocks trading in their buy band (15-minute checks) and the 3:15 PM table
    if run_background:
        from app.zone_live_refresh import zone_live_refresh_loop
        _leader(zone_live_refresh_loop, 'zone_live')                 # session hours: newest completed 1-minute candles for the zone board's stocks every 2 minutes (zoned stocks each pass, the rest in turn)
        if settings.zone_feed_enabled:
            from app.zone_feed import zone_feed_loop
            _leader(zone_feed_loop, 'zone_feed')                     # session hours: the board's stocks in Full mode on Market watch's shared Dhan feed socket (no second connection, no Data API requests)
            from app.zone_live_refresh import zone_board_minute_loop
            _leader(zone_board_minute_loop, 'zone_minute_board')     # session hours: the board rebuilt a few seconds after every minute from the feed's finished minutes (worker)
        import threading as _threading
        from app.services.zone_board import warm as _warm_zone_board
        if web:
            _threading.Thread(target=_warm_zone_board, name="zone-board-warm", daemon=True).start()   # every worker: the stored board in memory before the first visitor
    if settings.master_bar_refresh_enabled and run_background:
        from app.minute_bar_completion import minute_bar_completion_loop
        _leader(minute_bar_completion_loop, 'minute_completion')      # after the close: every stock's full 1-minute candles for the last few days
        from app.history_tier_backfill import history_tier_backfill_loop
        _leader(history_tier_backfill_loop, 'history_tiers')          # market closed only: 2 years for Nifty 50 and holdings, 6 months for the rest
    if run_background:
        from app.mcx_open_check import mcx_open_check_loop
        _leader(mcx_open_check_loop, 'mcx_open_check')
    if run_background and web:
        from app.api.signals_lab import warm_minute_stats
        asyncio.get_running_loop().run_in_executor(None, warm_minute_stats, _db_engine)   # so the first Signals visit after a restart does not wait for the count
    if settings.forward_test_enabled and run_background:
        forward_task = _leader(forward_test_loop, 'forward_tests')
        _leader(crypto_paper_loop, 'crypto_paper')                    # Delta paper tests and scanner, never behind the Dhan pass
        _leader(breakout_paper_loop, 'breakout_paper')                # frozen failed-breakout short, paper only
        from app.delta_execution.live_loop import delta_live_loop
        _leader(delta_live_loop, 'delta_live')                        # Live crypto tests and scanners act seconds after the candle close
    if fundamentals_feed.feed_configured() and run_background:
        fundamentals_task = _leader(fundamentals_feed.fundamentals_collection_loop, 'fundamentals')
    if run_background:
        from app import derivatives_scheduler
        if settings.derivatives_scheduler_enabled:
            derivatives_tasks.append(_leader(derivatives_scheduler.master_refresh_loop, 'derivatives_master'))
        if settings.derivatives_chain_poll_enabled:
            derivatives_tasks.append(_leader(derivatives_scheduler.chain_polling_loop, 'derivatives_chain'))
        if settings.derivatives_futures_oi_poll_enabled:
            derivatives_tasks.append(_leader(derivatives_scheduler.futures_oi_polling_loop, 'derivatives_futures_oi'))
    if settings.delta_research_enabled and run_background:
        delta_task = _leader(delta_research_manager.start, 'delta_research')
    try:
        yield
    finally:
        # Correlates upstream socket closes in the logs: a close right after this line is our own
        # shutdown (including uvicorn --reload), not an upstream failure.
        logging.getLogger(__name__).info("Application shutdown: closing upstream market-data WebSockets (not an upstream failure)")
        if watchdog_task is not None:
            watchdog_task.cancel()
        if dhan_capture_task is not None:
            dhan_capture_task.cancel()
            try:
                await dhan_capture_task
            except asyncio.CancelledError:
                pass
        if web:
            await dhan_live_feed_hub.stop()
        for task in derivatives_tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if delta_task is not None:
            await delta_research_manager.stop()
        if jobs_task is not None:
            jobs_task.cancel()
            try:
                await jobs_task
            except asyncio.CancelledError:
                pass
        if scheduler_task is not None:
            scheduler_task.cancel()
            try:
                await scheduler_task
            except asyncio.CancelledError:
                pass
        if snapshot_task is not None:
            snapshot_task.cancel()
            try:
                await snapshot_task
            except asyncio.CancelledError:
                pass
        if alert_task is not None:
            alert_task.cancel()
            try:
                await alert_task
            except asyncio.CancelledError:
                pass
        if master_bars_task is not None:
            master_bars_task.cancel()
            try:
                await master_bars_task
            except asyncio.CancelledError:
                pass
        if master_warm_task is not None:
            master_warm_task.cancel()
            try:
                await master_warm_task
            except asyncio.CancelledError:
                pass
        if forward_task is not None:
            forward_task.cancel()
            try:
                await forward_task
            except asyncio.CancelledError:
                pass
        if universe_task is not None:
            universe_task.cancel()
            try:
                await universe_task
            except asyncio.CancelledError:
                pass
        if corporate_task is not None:
            corporate_task.cancel()
            try:
                await corporate_task
            except asyncio.CancelledError:
                pass
        if keepalive_task is not None:
            keepalive_task.cancel()
            try:
                await keepalive_task
            except asyncio.CancelledError:
                pass
        if valuation_task is not None:
            valuation_task.cancel()
            try:
                await valuation_task
            except asyncio.CancelledError:
                pass
        if research_daily_task is not None:
            research_daily_task.cancel()
            try:
                await research_daily_task
            except asyncio.CancelledError:
                pass
        if news_ingest_task is not None:
            news_ingest_task.cancel()
            try:
                await news_ingest_task
            except asyncio.CancelledError:
                pass
        if fundamentals_task is not None:
            fundamentals_task.cancel()
            try:
                await fundamentals_task
            except asyncio.CancelledError:
                pass
        if sentiment_task is not None:
            sentiment_task.cancel()
            try:
                await sentiment_task
            except asyncio.CancelledError:
                pass
        scheduler_election.release()

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Backend foundation for a personal trading and investing copilot.",
    lifespan=lifespan,
)

from fastapi.middleware.gzip import GZipMiddleware  # noqa: E402

from app.request_timeout import RequestTimeoutMiddleware  # noqa: E402

app.add_middleware(GZipMiddleware, minimum_size=2048)

app.add_middleware(RequestTimeoutMiddleware, seconds=settings.request_timeout_seconds)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-CSRF-Token"],
)

app.include_router(health_router, prefix="/api/v1")
app.include_router(status_router, prefix="/api/v1")          # public data-health status: times, states and counts only
app.include_router(auth_router, prefix="/api/v1")
app.include_router(alerts_router, prefix="/api/v1")
app.include_router(portfolios_router, prefix="/api/v1")
app.include_router(portfolio_transactions_router, prefix="/api/v1")
app.include_router(trades_router, prefix="/api/v1")
app.include_router(market_data_router, prefix="/api/v1")
app.include_router(indicators_router, prefix="/api/v1")
# Registered BEFORE brokers_router: the generic /{slug}/reconciliation there (portfolio_id required) would otherwise shadow it and 422.
app.include_router(dhan_reconciliation_router, prefix="/api/v1")
app.include_router(brokers_router, prefix="/api/v1")
app.include_router(corporate_actions_router, prefix="/api/v1")
app.include_router(news_router, prefix="/api/v1")
app.include_router(research_router, prefix="/api/v1")
app.include_router(position_theses_router, prefix="/api/v1")
app.include_router(delta_research_router, prefix="/api/v1")
app.include_router(delta_depth_router, prefix="/api/v1")
app.include_router(delta_scanner_router, prefix="/api/v1")
app.include_router(zone_board_router, prefix="/api/v1")
app.include_router(market_watch_stats_router, prefix="/api/v1")
app.include_router(multibagger_ml_router, prefix="/api/v1")
app.include_router(ipo_router, prefix="/api/v1")
app.include_router(crypto_zone_board_router, prefix="/api/v1")
app.include_router(execution_router, prefix="/api/v1")
app.include_router(forward_tests_router, prefix="/api/v1")
app.include_router(dhan_live_router, prefix="/api/v1")
app.include_router(crypto_delta_router, prefix="/api/v1")
app.include_router(crypto_delta_live_router, prefix="/api/v1")
app.include_router(strategies_router, prefix="/api/v1")
app.include_router(signals_lab_router, prefix="/api/v1")
app.include_router(var_strategy_router, prefix="/api/v1")
app.include_router(costs_router, prefix="/api/v1")
app.include_router(derivatives_router, prefix="/api/v1")
app.include_router(market_stream_router, prefix="/api/v1")


@app.get("/")
def root() -> dict[str, str]:
    return {"message": "FinByte Nexus API is running", "docs": "/docs"}
