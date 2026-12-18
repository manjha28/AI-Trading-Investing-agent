import base64
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
import json
from types import SimpleNamespace
from email.utils import parsedate_to_datetime
import logging
import math
import random
import asyncio
import re
import threading
import sys
import time
from collections import OrderedDict
from functools import lru_cache
from datetime import time as datetime_time
from enum import Enum
from collections.abc import Awaitable, Callable
from typing import Any, Iterable, Literal, Mapping, TypedDict
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from starlette.responses import Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on, insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session, selectinload
from websockets.exceptions import InvalidStatus, WebSocketException

from app.broker_adapters import (
    _dhan_backoff_seconds,
    BrokerAdapterError,
    BrokerRateLimited,
    BrokerReconnectRequired,
    DhanAdapter,
    get_broker_adapter,
    _wait_for_dhan_history,
)
from app.api.auth import get_active_session, get_current_user, require_csrf
from app.config import NSE_CALENDAR_YEARS, NSE_NON_TRADING_DATES, is_allowed_origin, settings
from app.db import engine, get_db
from app.market_data import (
    HistoricalBar,
    InstrumentCandidate,
    MarketDataProvider,
    MarketDataProviderError,
    ProviderHealth,
)
from app.models import (
    CorporateAction,
    Instrument,
    InstrumentFundamental,
    InstrumentProviderIdentifier,
    InstrumentSnapshot,
    ValuationProviderInput,
    MarketBar,
    MarketQuote,
    DhanMarketTick,
    MarketDataGap,
    MarketDataSync,
    MarketDataSyncAttempt,
    PortfolioTransaction,
    Portfolio,
    ResearchNote,
    ResearchSource,
    InstrumentResearchBrief,
    InstrumentResearchRun,
    InstrumentSourceLink,
    BrokerCredential,
    BrokerMirror,
    UserMarketDataSettings,
    User,
    UserSession,
    Watchlist,
    WatchlistInstrument,
)
from app.models.market_watch import MarketWatchExtra
from app.services.indicators import IndicatorValue, atr, compute_indicators, ema, rsi, sma
from app.services.options_signal_engine import (
    ActiveOptionPosition,
    OHLCVBar as SignalOHLCVBar,
    OptionQuote as SignalOptionQuote,
    OptionsSignalInput,
    evaluate_options_signal,
)
from app.services import dhan_company_info
from app.research.pm_selector import nse_disclosures
from app.services import fundamentals as fundamentals_service
from app.strategies.universes import NIFTY_500
from app.services.price_freshness import (
    QUOTE_SOURCE_BAR_SOURCE,
    USABLE_FRESHNESS_STATUSES,
    classify_closed_session_price,
    classify_quote,
    is_official_session_close,
    official_session_close_at,
    resolve_market_price,
    select_usable_quote,
    venue_last_completed_session,
    venue_session,
)
from app.services.price_states import FRESHNESS_PRIOR_CLOSE
from app.provider_adapters import (
    FinnhubProvider,
    AngelOneProvider,
    DhanV2Adapter,
    UpstoxProvider,
    YahooFinanceProvider,
    candidate_for_instrument,
    canonical_provider_symbol,
    dhan_provider_id_variants,
    dhan_provider_instrument_id,
)
from app.twelve_data import TwelveDataProvider
from app.security import hash_token

router = APIRouter(prefix="/market-data", tags=["market data"])
indicators_router = APIRouter(tags=["market data indicators"])
BarInterval = str
MAX_BARS = 500
MAX_DHAN_1M_CHUNK_BARS = 30_000
MAX_DHAN_1M_BACKFILL_BARS = 250_000
MAX_BACKFILL_CHUNKS = 20
MAX_BACKFILL_REQUESTS = 24
BACKFILL_CHUNK_DAYS = 450
RETRY_AFTER_CAP_SECONDS = 8
MARKET_DATA_FALLBACK_PRIORITY = ("dhan", "angel_one", "yfinance")
SELECTED_SOURCE_EXCLUSIVE_PROVIDERS = ("dhan", "angel_one")
INSTRUMENT_SEARCH_PRIORITY = ("angel_one", "dhan", "yfinance")
logger = logging.getLogger(__name__)
@dataclass(frozen=True)
class PriorCloseValue:
    close: Decimal
    session_date: date
    source: str


def _prior_close_value(bar: MarketBar | None, timezone_name: str) -> PriorCloseValue | None:
    if bar is None:
        return None
    return PriorCloseValue(
        close=Decimal(bar.close),
        session_date=_utc(bar.timestamp).astimezone(ZoneInfo(timezone_name)).date(),
        source=str(bar.source),
    )


_PRIOR_CLOSE_CACHE: dict[tuple[UUID, str, date], PriorCloseValue | None] = {}
_provider_rate_lock = threading.Lock()
_provider_next_request: dict[str, float] = {}
_history_sync_jobs_lock = threading.Lock()
_history_sync_jobs: dict[str, dict[str, Any]] = {}
_history_sync_jobs_in_flight: dict[tuple[UUID, str], str] = {}
_history_sync_job_context = threading.local()
_intraday_aggregation_cache_lock = threading.Lock()
_intraday_aggregation_cache: OrderedDict[
    tuple[Any, ...], tuple[tuple[tuple[Any, ...], ...], dict[str, Any]]
] = OrderedDict()
_INTRADAY_AGGREGATION_CACHE_SIZE = 8


def _update_history_sync_job(job_id: str, **updates: Any) -> None:
    with _history_sync_jobs_lock:
        job = _history_sync_jobs.get(job_id)
        if job is not None:
            job.update(updates)


def _run_history_sync_job(
    job_id: str,
    instrument_id: UUID,
    user_id: UUID,
    start: datetime,
    end: datetime,
    interval: str,
    limit: int,
) -> None:
    from app.db import Session

    _history_sync_job_context.job_id = None
    try:
        with Session(engine) as db:
            user = db.get(User, user_id)
            instrument = db.get(Instrument, instrument_id)
            if user is None or instrument is None:
                raise RuntimeError("sync_owner_or_instrument_unavailable")
            provider = market_data_provider_for_user(db, user_id)
            chunks: list[tuple[datetime, datetime]] = []
            if interval != "1d":
                chunk_end = end
                while chunk_end > start:
                    chunk_start = max(start, chunk_end - timedelta(days=89))
                    chunks.append((chunk_start, chunk_end))
                    chunk_end = chunk_start
            else:
                chunks.append((start, end))
            total_bars_fetched = 0
            _update_history_sync_job(
                job_id, status="running", chunks_total=len(chunks)
            )
            for index, (chunk_start, chunk_end) in enumerate(chunks, 1):
                _update_history_sync_job(job_id, current_window={
                    "start": chunk_start.isoformat(),
                    "end": chunk_end.isoformat(),
                })
                result = sync_history(
                    instrument_id=instrument_id,
                    start=chunk_start,
                    end=chunk_end,
                    interval=interval,
                    limit=(
                        min(limit, MAX_DHAN_1M_CHUNK_BARS)
                        if interval != "1d"
                        else limit
                    ),
                    provider=provider,
                    _user=user,
                    db=db,
                    background_tasks=None,
                )
                total_bars_fetched += sum(
                    attempt.bars
                    for attempt in result.provider_attempts
                    if attempt.provider == "dhan"
                )
                _update_history_sync_job(
                    job_id,
                    chunks_completed=index,
                    bars_fetched=total_bars_fetched,
                )
                if result.sync_status == "unavailable":
                    failed_attempt = next(
                        (
                            attempt for attempt in reversed(result.provider_attempts)
                            if attempt.provider == "dhan" and attempt.outcome == "unavailable"
                        ),
                        None,
                    )
                    failure_parts = ["provider_history_unavailable"]
                    if failed_attempt is not None:
                        if failed_attempt.provider_error_code:
                            failure_parts.append(f"Dhan {failed_attempt.provider_error_code}")
                        if failed_attempt.http_status:
                            failure_parts.append(f"HTTP {failed_attempt.http_status}")
                        if failed_attempt.provider_message:
                            failure_parts.append(failed_attempt.provider_message[:180])
                    _update_history_sync_job(
                        job_id,
                        status="failed",
                        error=": ".join(failure_parts),
                        provider_error_code=(
                            failed_attempt.provider_error_code
                            if failed_attempt is not None else None
                        ),
                        http_status=(
                            failed_attempt.http_status
                            if failed_attempt is not None else None
                        ),
                        current_window=None,
                    )
                    break
        with _history_sync_jobs_lock:
            failed = _history_sync_jobs.get(job_id, {}).get("status") == "failed"
        if not failed:
            _update_history_sync_job(job_id, status="completed", current_window=None)
    except Exception as error:
        _update_history_sync_job(
            job_id,
            status="failed",
            error=(error.detail if isinstance(error, HTTPException) else "history_sync_failed"),
            current_window=None,
        )
        logger.exception("background_market_history_sync_failed", extra={"job_id": job_id})
    finally:
        _history_sync_job_context.job_id = None
        with _history_sync_jobs_lock:
            key = (instrument_id, interval)
            if _history_sync_jobs_in_flight.get(key) == job_id:
                _history_sync_jobs_in_flight.pop(key, None)


def _dhan_feed_close_code(status_code: int | None, site: str) -> int:
    if status_code == 401:
        return 4401
    if status_code == 403:
        logger.warning(
            "ws_close_mapping code=4403 site=%s reason=Dhan upstream returned HTTP 403",
            site,
        )
        return 4403
    if status_code is not None and 4000 <= status_code <= 4999:
        return status_code
    return 1011


def _websocket_origin_allowed(route: str, websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    allowed_origins = settings.allowed_origins
    allowed = is_allowed_origin(origin, allowed_origins)
    logger.info(
        "ws_origin_check route=%s origin=%r configured_allowlist=%r allowed=%s",
        route,
        origin,
        allowed_origins,
        allowed,
    )
    return allowed


def classify_stream_state(
    connection_state: str, last_packet_at: datetime | None, stale_after_seconds: float, now: datetime
) -> str:
    """Explicit stream health: connected | reconnecting | unavailable | stale.

    Only "connected" means live data is flowing. An active socket whose last packet is
    older than the stale threshold is "stale", never "connected"."""
    if connection_state == "active":
        if last_packet_at is None:
            return "reconnecting"
        age = (now - last_packet_at).total_seconds()
        return "stale" if age > stale_after_seconds else "connected"
    if connection_state in {"connecting", "reconnecting", "subscribed"}:
        return "reconnecting"  # not live: no packet has been received on this connection
    return "unavailable"


def _depth_failure_is_retryable(error: BrokerAdapterError) -> bool:
    """Transient socket closures (no code, RFC 6455 1000-1015, HTTP 429/5xx) are retried;
    authentication/authorisation rejections and Dhan 4xxx codes are terminal."""
    code = error.status_code
    return code is None or 1000 <= code <= 1015 or code == 429 or 500 <= code <= 599


MAX_GAP_BACKFILLS_PER_RUN = 5


class DhanLiveFeedHub:
    def __init__(self) -> None:
        self._adapter = DhanAdapter()
        self._lock = asyncio.Lock()
        self._groups: dict[str, dict[str, tuple[dict[str, tuple[str, str]], asyncio.Queue[dict[str, Any]]]]] = {
            "ticker": {},
            "depth": {},
        }
        self._updates: dict[str, asyncio.Queue[dict[str, tuple[str, str]]] | None] = {
            "ticker": None,
            "depth": None,
        }
        self._tasks: dict[str, asyncio.Task[None] | None] = {
            "ticker": None,
            "depth": None,
        }
        self._credentials: dict[str, tuple[str, str] | None] = {
            "ticker": None,
            "depth": None,
        }
        self._connection_counts = {"ticker": 0, "depth": 0}
        self._feed_health: dict[str, dict[str, Any]] = {
            feed: {
                "connection_state": "idle",
                "last_successful_packet_at": None,
                "consecutive_failure_count": 0,
                "last_failure_reason": None,
                "last_failure_at": None,
                "current_backoff_seconds": None,
                "next_attempt_at": None,
                "stale_after_seconds": settings.watchlist_feed_stale_after_seconds,
                "unknown_response_count": 0,
                "last_market_status_at": None,
                "last_market_status_packet_hex": None,
                "last_instrument_error": None,
            }
            for feed in ("ticker", "depth")
        }
        self._depth_snapshot_times: dict[str, datetime] = {}
        self._tick_counters = {"upstream_received": 0, "clients_fanned_out": 0}
        self._counter_task: asyncio.Task[None] | None = None
        self._owner_ids: dict[str, UUID | None] = {"ticker": None, "depth": None}
        self._gap_started: dict[str, dict[str, datetime]] = {"ticker": {}, "depth": {}}
        # Background groups (the zone board) ask for Full mode on the shared ticker socket and give way to a browser that brings another Dhan login.
        self._full_groups: set[str] = set()
        self._yielding_groups: set[str] = set()

    def health(self, feed: str) -> dict[str, Any]:
        state = self._feed_health[feed]
        last_packet_at = state["last_successful_packet_at"]
        stream_state = classify_stream_state(
            state["connection_state"], last_packet_at,
            state["stale_after_seconds"], datetime.now(timezone.utc),
        )
        return {
            **state,
            "stream_state": stream_state,
            "is_live": stream_state == "connected",
            "last_successful_packet_at": (
                last_packet_at.isoformat() if last_packet_at is not None else None
            ),
            "last_failure_at": (
                state["last_failure_at"].isoformat()
                if state["last_failure_at"] is not None else None
            ),
        }

    async def start(self) -> None:
        current_loop = asyncio.get_running_loop()
        async with self._lock:
            for feed, task in self._tasks.items():
                if task is None:
                    continue
                if task.done():
                    self._tasks[feed] = None
                    self._updates[feed] = None
                    self._credentials[feed] = None
                    self._connection_counts[feed] = 0
                    self._groups[feed].clear()
                    continue
                if task.get_loop() is current_loop:
                    continue
                previous_loop = task.get_loop()
                logger.warning(
                    "Dhan shared feed discarded stale task reference feed=%s",
                    feed,
                )
                if not previous_loop.is_closed():
                    if previous_loop.is_running():
                        previous_loop.call_soon_threadsafe(task.cancel)
                    else:
                        task.cancel()
                self._tasks[feed] = None
                self._updates[feed] = None
                self._credentials[feed] = None
                self._connection_counts[feed] = 0
                self._groups[feed].clear()
            if self._counter_task is not None:
                previous_loop = self._counter_task.get_loop()
                if previous_loop is not current_loop:
                    if not previous_loop.is_closed() and not self._counter_task.done():
                        if previous_loop.is_running():
                            previous_loop.call_soon_threadsafe(
                                self._counter_task.cancel
                            )
                        else:
                            self._counter_task.cancel()
                    self._counter_task = None
        logger.info(
            "Dhan shared feed manager ready at application startup "
            "ticker_upstream_connections=0 depth_upstream_connections=0; "
            "authorized subscriptions open a single shared upstream per feed"
        )
        if self._counter_task is not None and self._counter_task.done():
            self._counter_task = None
        if self._counter_task is None:
            self._counter_task = asyncio.create_task(self._log_tick_counters())

    async def _log_tick_counters(self) -> None:
        while True:
            await asyncio.sleep(10)
            upstream_ticks = self._tick_counters["upstream_received"]
            fanned_out = self._tick_counters["clients_fanned_out"]
            logger.info(
                "Dhan ticker delivery counters A_upstream_ticks_received=%d "
                "B_ticks_fanned_out=%d",
                upstream_ticks,
                fanned_out,
            )
            self._tick_counters = {"upstream_received": 0, "clients_fanned_out": 0}

    def last_depth_snapshot_at(self, instrument_id: UUID) -> datetime | None:
        return self._depth_snapshot_times.get(str(instrument_id))

    async def stop(self) -> None:
        current_loop = asyncio.get_running_loop()
        async with self._lock:
            feed_tasks = self._tasks.copy()
            tasks = [
                task for task in feed_tasks.values()
                if task is not None and task.get_loop() is current_loop
            ]
            counter_task = self._counter_task
            if counter_task is not None and counter_task.get_loop() is current_loop:
                tasks.append(counter_task)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if (
                counter_task is None
                or counter_task.get_loop() is current_loop
                or counter_task.done()
            ):
                self._counter_task = None
            for feed, task in feed_tasks.items():
                if task is not None and task.get_loop() is not current_loop and not task.done():
                    continue
                self._tasks[feed] = None
                self._updates[feed] = None
                self._credentials[feed] = None
                self._connection_counts[feed] = 0
                self._groups[feed].clear()

    async def join(
        self,
        feed: str,
        group_id: str,
        subscriptions: dict[str, tuple[str, str]],
        access_token: str,
        tokens: Mapping[str, str],
        *,
        full: bool = False,
        yielding: bool = False,
        queue_size: int = 128,
    ) -> asyncio.Queue[dict[str, Any]]:
        """``full``: this group's instruments are subscribed in Full mode (quote plus five-level book, published as "depth" messages to Full groups only).
        ``yielding``: a background group; when a client arrives with another Dhan login and only yielding groups hold the socket, they are dropped (sent an
        error message) instead of the client being refused."""
        if feed not in self._groups:
            raise ValueError("Unsupported Dhan feed")
        credential_identity = (access_token, tokens["client_id"])
        async with self._lock:
            current_identity = self._credentials[feed]
            if current_identity is not None and current_identity != credential_identity:
                holders = set(self._groups[feed])
                if yielding or not holders or not holders <= self._yielding_groups:
                    raise BrokerAdapterError(
                        "A different Dhan account already owns the shared upstream feed."
                    )
                for gid in holders:
                    _subs, old_queue = self._groups[feed].pop(gid)
                    self._full_groups.discard(gid)
                    self._yielding_groups.discard(gid)
                    if old_queue.full():
                        old_queue.get_nowait()
                    old_queue.put_nowait({"type": "error", "message": "The shared Dhan feed moved to another login.", "status_code": None})
                task = self._tasks[feed]
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                self._tasks[feed] = None
                self._updates[feed] = None
                self._credentials[feed] = None
            queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=queue_size)
            self._credentials[feed] = credential_identity
            self._groups[feed][group_id] = (subscriptions, queue)
            if full:
                self._full_groups.add(group_id)
            if yielding:
                self._yielding_groups.add(group_id)
            if self._tasks[feed] is None:
                update_queue: asyncio.Queue[dict[str, tuple[str, str]]] = asyncio.Queue(maxsize=1)
                self._updates[feed] = update_queue
                initial = self._all_subscriptions(feed)
                self._tasks[feed] = asyncio.create_task(
                    self._run_feed(feed, access_token, tokens, initial, update_queue)
                )
            else:
                self._publish_updates(feed)
            self._log_counts(feed)
            return queue

    async def update(
        self,
        feed: str,
        group_id: str,
        subscriptions: dict[str, tuple[str, str]],
    ) -> None:
        async with self._lock:
            current = self._groups[feed].get(group_id)
            if current is None:
                return
            self._groups[feed][group_id] = (subscriptions, current[1])
            self._publish_updates(feed)
            self._log_counts(feed)

    async def leave(
        self,
        feed: str,
        group_id: str,
        exit_reason: str = "unspecified",
    ) -> None:
        async with self._lock:
            if group_id not in self._groups[feed]:
                return                      # already gone (e.g. a background group dropped for another login)
            clients_before = len(self._groups[feed])
            if clients_before == 1:
                await asyncio.to_thread(
                    self._open_feed_gaps,
                    feed,
                    f"feed stopped: {exit_reason}",
                )
            self._groups[feed].pop(group_id, None)
            self._full_groups.discard(group_id)
            self._yielding_groups.discard(group_id)
            clients_after = len(self._groups[feed])
            if clients_before == 1 and clients_after == 0:
                logger.info(
                    "Dhan shared feed last client left feed=%s reason=%s",
                    feed,
                    exit_reason,
                )
            if self._groups[feed]:
                self._publish_updates(feed)
                self._log_counts(feed)
                return
            task = self._tasks[feed]
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self._tasks[feed] = None
            self._updates[feed] = None
            self._credentials[feed] = None
            self._log_counts(feed)

    def _all_subscriptions(self, feed: str) -> dict[str, tuple[str, str]]:
        subscriptions: dict[str, tuple[str, str]] = {}
        for group_subscriptions, _queue in self._groups[feed].values():
            subscriptions.update(group_subscriptions)
        return subscriptions

    def _full_ids(self, feed: str) -> set[str]:
        """Instrument ids that a Full-mode group wants (subscribed in Full mode on the shared socket)."""
        out: set[str] = set()
        for group_id, (group_subscriptions, _queue) in self._groups[feed].items():
            if group_id in self._full_groups:
                out.update(group_subscriptions)
        return out

    def _publish_updates(self, feed: str) -> None:
        updates = self._updates[feed]
        if updates is None:
            return
        if updates.full():
            updates.get_nowait()
        updates.put_nowait(self._all_subscriptions(feed))

    def _publish(
        self,
        feed: str,
        message: dict[str, Any],
        instrument_id: str | None = None,
        full_only: bool = False,
    ) -> int:
        delivered = 0
        message = {**message, "feed_health": self.health(feed)}
        for group_id, (subscriptions, queue) in self._groups[feed].items():
            if instrument_id is not None and instrument_id not in subscriptions:
                continue
            if full_only and group_id not in self._full_groups:
                continue
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(message)
            delivered += 1
        return delivered

    def _log_counts(self, feed: str, connection_count: int | None = None) -> None:
        counts = [len(subscriptions) for subscriptions, _queue in self._groups[feed].values()]
        unique_count = len(self._all_subscriptions(feed))
        logger.info(
            "Dhan shared feed state feed=%s upstream_connections=%s "
            "subscriptions=%d references=%d clients=%d",
            feed,
            connection_count if connection_count is not None else self._connection_counts[feed],
            unique_count,
            sum(counts),
            len(counts),
        )

    async def _run_feed(
        self,
        feed: str,
        access_token: str,
        tokens: Mapping[str, str],
        initial: dict[str, tuple[str, str]],
        updates: asyncio.Queue[dict[str, tuple[str, str]]],
    ) -> None:
        has_packet_since_connect = False
        async def status_callback(
            status: str,
            reason: str | None = None,
            backoff_seconds: float | None = None,
            next_attempt_at: str | None = None,
        ) -> None:
            nonlocal has_packet_since_connect
            health = self._feed_health[feed]
            if status == "market_status_received":
                health["last_market_status_at"] = datetime.now(timezone.utc)
                health["connection_state"] = "active"
                self._publish(
                    feed,
                    {
                        "type": "status",
                        "status": "active",
                        "message": "Dhan market-status packet received.",
                    },
                )
                return
            if status == "packet_received":
                now = datetime.now(timezone.utc)
                health["last_successful_packet_at"] = now
                health["consecutive_failure_count"] = 0
                # The adapter reports this on every frame. Closing gaps (a DB query over every subscribed
                # instrument) and publishing "active" on each one stalled the socket read loop and filled the
                # client queues with status messages, which pushed price ticks out. Only the first packet of a
                # connection does that; the tick loop's 5 s background check closes any later gaps.
                became_active = not has_packet_since_connect or health["connection_state"] != "active"
                health["connection_state"] = "active"
                has_packet_since_connect = True
                self._connection_counts[feed] = 1
                if became_active:
                    await asyncio.to_thread(self._close_feed_gaps, feed)
                    self._publish(feed, {"type": "status", "status": "active"})
                return
            if status == "connection_failure":
                health["consecutive_failure_count"] += 1
                health["last_failure_reason"] = reason or "Dhan feed disconnected"
                health["last_failure_at"] = datetime.now(timezone.utc)
                await asyncio.to_thread(self._open_feed_gaps, feed, reason or "connection failure")
                return
            if status == "subscribed":
                # Upstream subscription request sent; not live until a packet arrives.
                health["connection_state"] = "subscribed"
                self._publish(feed, {"type": "status", "status": "subscribed"})
                return
            if status == "unknown_response":
                health["unknown_response_count"] += 1
                return
            if status in {"connecting", "reconnecting"}:
                has_packet_since_connect = False
                await asyncio.to_thread(
                    self._open_feed_gaps,
                    feed,
                    reason or ("reconnect window" if status == "reconnecting" else "feed connecting"),
                )
            health["current_backoff_seconds"] = backoff_seconds
            health["next_attempt_at"] = next_attempt_at
            if status == "active" and not has_packet_since_connect:
                status = "connecting"
            health["connection_state"] = status
            self._connection_counts[feed] = 1 if status == "active" else 0
            self._publish(
                feed,
                {
                    "type": "status",
                    "status": "market_closed" if status == "idle" else status,
                },
            )
            self._log_counts(feed)

        tick_buffer: list[tuple[str, HistoricalBar]] = []
        gap_task: asyncio.Task[None] | None = None
        persist_task: asyncio.Task[None] | None = None

        async def persist(batch: list[tuple[str, HistoricalBar]]) -> None:
            try:
                await asyncio.to_thread(_persist_dhan_packets, batch)
            except Exception as error:
                logger.error(
                    "Dhan packet persistence failed ticks=%d error_class=%s",
                    len(batch),
                    type(error).__name__,
                )
        last_flush = last_gap_check = time.monotonic()
        try:
            if feed == "ticker":
                async for feed_event in self._adapter.stream_watchlist_market_quotes(
                    access_token, tokens, initial, updates, status_callback,
                    full_mode=lambda: self._full_ids(feed),
                ):
                    if isinstance(feed_event[1], str):
                        instrument_id, event_type, value = feed_event
                        if event_type == "previous_close":
                            self._publish(
                                feed,
                                {
                                    "type": "previous_close",
                                    "instrument_id": instrument_id,
                                    "previous_close": value,
                                    "source": "Dhan previous-close packet",
                                },
                                instrument_id,
                            )
                        elif event_type == "depth":
                            self._publish(feed, {"type": "depth", "instrument_id": instrument_id, "depth": value}, instrument_id, full_only=True)
                        elif event_type == "market_status":
                            if isinstance(value, bytes):
                                self._feed_health[feed][
                                    "last_market_status_packet_hex"
                                ] = value.hex()
                            await status_callback("market_status_received")
                        continue
                    instrument_id, bar = feed_event
                    self._tick_counters["upstream_received"] += 1
                    # One DB transaction per tick cannot keep up with a full-market feed and starves
                    # the socket read loop (unanswered pings -> keepalive timeout). Buffer ticks and
                    # write them in batches; close gaps at most every few seconds.
                    tick_buffer.append((instrument_id, bar))
                    now_mono = time.monotonic()
                    # Background, single-flight: while one batch is being written the read loop keeps
                    # reading and buffering, so a slow database never delays prices to the clients.
                    if (
                        (len(tick_buffer) >= 200 or now_mono - last_flush >= 1.0)
                        and (persist_task is None or persist_task.done())
                    ):
                        batch, tick_buffer = tick_buffer, []
                        last_flush = now_mono
                        persist_task = asyncio.create_task(persist(batch))
                    if now_mono - last_gap_check >= 5.0 and (gap_task is None or gap_task.done()):
                        last_gap_check = now_mono
                        # Background, single-flight: gap bookkeeping must never stall the tick loop.
                        gap_task = asyncio.create_task(asyncio.to_thread(self._close_feed_gaps, feed))
                    self._tick_counters["clients_fanned_out"] += self._publish(
                        feed,
                        {"type": "tick", "instrument_id": instrument_id, "bar": bar},
                        instrument_id,
                    )
            else:
                await self._run_depth_with_reconnect(feed, access_token, tokens, updates, status_callback)
        except asyncio.CancelledError:
            logger.info("Dhan shared feed cancelled feed=%s (application shutdown or last client left; not an upstream failure)", feed)
            raise
        except BrokerReconnectRequired as error:
            self._publish(
                feed,
                {"type": "error", "message": str(error), "status_code": error.status_code},
            )
        except Exception as error:
            if not (isinstance(error, BrokerAdapterError) and error.status_code == 4403):
                logger.warning(
                    "Dhan shared feed stopped feed=%s error_class=%s reason=%s",
                    feed,
                    type(error).__name__,
                    str(error),
                )
            self._publish(
                feed,
                {
                    "type": "error",
                    "message": str(error) if isinstance(error, BrokerAdapterError)
                    else f"Dhan {feed} feed stopped ({type(error).__name__}).",
                    "status_code": error.status_code if isinstance(error, BrokerAdapterError) else None,
                },
            )
        finally:
            if tick_buffer:
                # Ticks still buffered when the feed ends are written too (the write runs in its own task).
                _BACKGROUND_WRITES.add(leftover := asyncio.create_task(persist(tick_buffer)))
                leftover.add_done_callback(_BACKGROUND_WRITES.discard)
            self._connection_counts[feed] = 0
            if self._feed_health[feed]["connection_state"] not in {"failed", "unavailable"}:
                self._feed_health[feed]["connection_state"] = "idle"
            self._log_counts(feed)
            if self._tasks[feed] is asyncio.current_task():
                self._tasks[feed] = None
                self._updates[feed] = None
                self._credentials[feed] = None

    async def _run_depth_with_reconnect(
        self,
        feed: str,
        access_token: str,
        tokens: Mapping[str, str],
        updates: asyncio.Queue[dict[str, tuple[str, str]]],
        status_callback: Callable[..., Awaitable[None]],
    ) -> None:
        """Depth has no internal retry loop: restore subscriptions after transient closures
        with bounded, jittered exponential backoff on the single shared upstream."""
        attempt = 0
        while True:
            initial = self._all_subscriptions(feed)
            if not initial:
                return
            while not updates.empty():  # queued updates are superseded by `initial`
                updates.get_nowait()
            try:
                async for instrument_id, depth in self._adapter.stream_watchlist_market_depth(
                    access_token, tokens, initial, updates, status_callback
                ):
                    attempt = 0
                    await status_callback("packet_received")
                    self._depth_snapshot_times[instrument_id] = depth["timestamp"]
                    self._publish(
                        feed,
                        {"type": "depth", "instrument_id": instrument_id, "depth": depth},
                        instrument_id,
                    )
                return  # adapter ended because no subscriptions remain
            except asyncio.CancelledError:
                raise
            except BrokerReconnectRequired:
                raise
            except BrokerAdapterError as error:
                if not _depth_failure_is_retryable(error):
                    raise
                reason = str(error)
            attempt += 1
            if attempt > DEPTH_MAX_RECONNECT_ATTEMPTS:
                raise BrokerAdapterError(
                    f"Dhan depth feed stayed unavailable after {DEPTH_MAX_RECONNECT_ATTEMPTS} reconnect "
                    f"attempts: {reason}"
                )
            delay = _dhan_backoff_seconds(min(2 ** attempt, 60))
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
            await status_callback("connection_failure", reason)
            await status_callback("reconnecting", reason, delay, retry_at.isoformat())
            logger.info("Dhan depth feed reconnect scheduled attempt=%d backoff_seconds=%.2f", attempt, delay)
            await asyncio.sleep(delay)

    def _open_feed_gaps(self, feed: str, reason: str) -> None:
        now = datetime.now(timezone.utc)
        subscriptions = self._all_subscriptions(feed)
        with Session(engine) as db:
            for instrument_id in subscriptions:
                if instrument_id in self._gap_started[feed]:
                    continue
                existing = db.scalar(select(MarketDataGap.id).where(
                    MarketDataGap.instrument_id == UUID(instrument_id),
                    MarketDataGap.ended_at.is_(None),
                ))
                if existing is not None:
                    self._gap_started[feed][instrument_id] = now
                    continue
                gap = MarketDataGap(
                    instrument_id=UUID(instrument_id), started_at=now, reason=reason[:200]
                )
                db.add(gap)
                self._gap_started[feed][instrument_id] = now
            db.commit()

    def _close_feed_gaps(self, feed: str) -> None:
        now = datetime.now(timezone.utc)
        closed: list[MarketDataGap] = []
        with Session(engine) as db:
            instrument_ids = [UUID(value) for value in self._all_subscriptions(feed)]
            if not instrument_ids:
                return
            open_gaps = db.scalars(select(MarketDataGap).where(
                MarketDataGap.instrument_id.in_(instrument_ids),
                MarketDataGap.ended_at.is_(None),
            )).all()
            for gap in open_gaps:
                gap.ended_at = now
                closed.append(gap)
            self._gap_started[feed].clear()
            db.commit()
            owner_id = self._owner_ids.get(feed)
            if owner_id is not None:
                user = db.get(User, owner_id)
                # Backfilling every gap over Dhan's REST history is one request per instrument: with a few
                # hundred subscribed (Market watch) that is rate limited (DH-904) and takes minutes. Gaps are
                # always closed and recorded; only the first few are backfilled here, the rest stay un-backfilled.
                for gap in closed[:MAX_GAP_BACKFILLS_PER_RUN]:
                    instrument = db.get(Instrument, gap.instrument_id)
                    if user is None or instrument is None:
                        continue
                    try:
                        completed = _sync_dhan_history(
                            db, instrument, user, "1m", gap.started_at, now,
                            MAX_DHAN_1M_CHUNK_BARS, [],
                        )
                        if completed:
                            gap.backfilled_at = datetime.now(timezone.utc)
                            db.commit()
                    except Exception as error:
                        db.rollback()
                        logger.warning(
                            "Dhan gap backfill failed instrument_id=%s error_class=%s",
                            gap.instrument_id,
                            type(error).__name__,
                        )


dhan_live_feed_hub = DhanLiveFeedHub()


class ReasonCategory(str, Enum):
    CIRCUIT_BREAKER_OPEN = "circuit_breaker_open"
    CIRCUIT_BREAKER_PROBE_IN_PROGRESS = "circuit_breaker_probe_in_progress"
    CLOSED_SESSION_NO_NEW_BARS = "closed_session_no_new_bars"
    INSTRUMENT_NOT_FOUND = "instrument_not_found"
    INSTRUMENT_MAPPING_FAILED = "instrument_mapping_failed"
    INVALID_INSTRUMENT_MAPPING = "invalid_instrument_mapping"
    INVALID_PROVIDER_INSTRUMENT = "invalid_provider_instrument"
    INVALID_PROVIDER_RESPONSE = "invalid_provider_response"
    INTERNAL_ERROR = "internal_error"
    INVALID_TIME_RANGE = "invalid_time_range"
    MARKET_TIMESTAMP_UNAVAILABLE = "market_timestamp_unavailable"
    NO_MARKET_DATA_PROVIDER_CONFIGURED = "no_market_data_provider_configured"
    PROVIDER_AUTHENTICATION_FAILED = "provider_authentication_failed"
    PROVIDER_DATA_ALREADY_STORED = "provider_data_already_stored"
    PROVIDER_EXCEEDED_BAR_LIMIT = "provider_exceeded_bar_limit"
    PROVIDER_EXCEEDED_SEARCH_LIMIT = "provider_exceeded_search_limit"
    PROVIDER_IDENTITY_MISMATCH = "provider_identity_mismatch"
    PROVIDER_INSTRUMENT_MASTER_UNAVAILABLE = "provider_instrument_master_unavailable"
    PROVIDER_MAPPING_CONFLICT = "provider_mapping_conflict"
    PROVIDER_NETWORK_ERROR = "provider_network_error"
    PROVIDER_NO_HISTORY_FOR_RANGE = "provider_no_history_for_range"
    PROVIDER_INVALID_RESPONSE = "provider_invalid_response"
    PROVIDER_QUOTE_TIMESTAMP_UNAVAILABLE = "provider_quote_timestamp_unavailable"
    PROVIDER_QUOTE_UNAVAILABLE = "provider_quote_unavailable"
    PROVIDER_RATE_LIMIT_EXCEEDED = "provider_rate_limit_exceeded"
    PROVIDER_RATE_LIMITED = "rate_limited"
    PROVIDER_REQUEST_CAP_REACHED = "provider_request_cap_reached"
    PROVIDER_REQUEST_FAILED = "provider_request_failed"
    PROVIDER_RESPONSE_TOO_LARGE = "provider_response_too_large"
    PROVIDER_RETURNED_DUPLICATE_OR_UNSORTED_BARS = "provider_returned_duplicate_or_unsorted_bars"
    PROVIDER_RETURNED_OUT_OF_RANGE_BAR = "provider_returned_out_of_range_bar"
    PROVIDER_SERVER_ERROR = "provider_server_error"
    PROVIDER_SUBSCRIPTION_REQUIRED = "provider_subscription_required"
    PROVIDER_SYMBOL_UNAVAILABLE = "provider_symbol_unavailable"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_UNAVAILABLE_OR_INVALID_RESPONSE = "provider_unavailable_or_invalid_response"
    PROVIDER_UNEXPECTED_ERROR = "provider_unexpected_error"
    SEARCH_QUERY_REQUIRED = "search_query_required"
    STALE = "stale"
    SYNTHETIC_MARKET_DATA_DISABLED = "synthetic_market_data_disabled"
    UNVERIFIED_INSTRUMENT_MAPPING = "unverified_instrument_mapping"
    UNSUPPORTED_INTERVAL = "unsupported_interval"
    UNSUPPORTED_INTERVAL_OR_LOOKBACK = "unsupported_interval_or_lookback"
    UNSUPPORTED_PROVIDER_ASSET_CLASS = "unsupported_provider_asset_class"
    UNAVAILABLE = "unavailable"
    YFINANCE_COOLDOWN_ACTIVE = "yfinance_cooldown_active"


def _reason_category(value: str | None) -> ReasonCategory | None:
    if value is None:
        return None
    if value.startswith("internal_error:"):
        return ReasonCategory.INTERNAL_ERROR
    try:
        return ReasonCategory(value)
    except ValueError:
        return ReasonCategory.PROVIDER_REQUEST_FAILED


def _log_market_data_failure(
    message: str, error: Exception, safe_reason: str, *context: object
) -> None:
    sanitized_error = RuntimeError(f"{type(error).__name__}: {safe_reason}")
    logger.error(
        message,
        *context,
        exc_info=(
            type(sanitized_error),
            sanitized_error,
            error.__traceback__,
        ),
    )


# Provider errors that reflect the requested symbol/range, not provider health (e.g. Dhan DH-907
# "no data" for an ETF, a suspended stock, or a range with no trading sessions). These must not trip
# the circuit breaker, and logging them at ERROR just buries real provider outages in noise.
_BENIGN_PROVIDER_ERROR_CATEGORIES = frozenset({
    "instrument_not_found",
    "provider_symbol_unavailable",
    "invalid_instrument_mapping",
    "unsupported_interval",
    "provider_no_history_for_range",
})


def _safe_provider_error_code(code: str) -> str:
    if (
        not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", code)
        or any(
            marker in code
            for marker in ("secret", "token", "jwt", "password", "pin", "feed")
        )
    ):
        return "provider_request_failed"
    return code


def _user_market_data_settings(db: Session, user_id: UUID) -> UserMarketDataSettings | None:
    try:
        return db.get(UserMarketDataSettings, user_id)
    except ProgrammingError as error:
        if getattr(error.orig, "sqlstate", None) != "42P01":
            raise
        logger.error("Market-data settings table is missing; database migrations are pending.")
        raise HTTPException(
            status_code=503,
            detail={
                "code": "database_migration_required",
                "message": "Database migrations are pending. Run `alembic upgrade head` from the backend directory.",
            },
        ) from None


class MarketDataProviderChain:
    def __init__(self, providers: list[MarketDataProvider]):
        self.providers = providers
        self.name = providers[0].name if providers else "unavailable"
        self.is_mock = False
        self.unavailable_providers: list[dict[str, str]] = []

    def search_instruments(self, query: str, limit: int) -> list[InstrumentCandidate]:
        if not self.providers:
            raise MarketDataProviderError("no_market_data_provider_configured")
        last_error: MarketDataProviderError | None = None
        for provider in self.providers:
            try:
                results = provider.search_instruments(query, limit)
            except (MarketDataProviderError, TimeoutError, ValueError) as error:
                last_error = error if isinstance(error, MarketDataProviderError) else None
                continue
            if results:
                return results
        if last_error is not None and len(self.providers) == 1:
            raise last_error
        return []

    def health(self) -> ProviderHealth:
        if not self.providers:
            return ProviderHealth(
                name="unavailable",
                healthy=False,
                is_mock=False,
                capabilities=(),
                status="no_real_provider_configured",
            )
        primary = self.providers[0].health()
        return ProviderHealth(
            name=",".join(provider.name for provider in self.providers),
            healthy=primary.healthy,
            is_mock=False,
            capabilities=primary.capabilities,
            status=f"provider_chain:{primary.status}",
        )


class MarketDataSourceOption(BaseModel):
    name: str
    label: str
    available: bool
    status: str
    enabled: bool = True
    expires_at: datetime | None = None


class DhanMarketDataProvider:
    name = "dhan"
    is_mock = False
    _base_url = "https://api.dhan.co/v2"

    def __init__(self, adapter: DhanAdapter, tokens: dict[str, str]):
        self.adapter = adapter
        self.tokens = tokens
        self.market_data_adapter = DhanV2Adapter(tokens)

    @property
    def last_response_status(self) -> int | None:
        return self.market_data_adapter.last_response_status

    @property
    def last_http_diagnostics(self) -> list[dict[str, Any]]:
        return self.market_data_adapter.last_http_diagnostics

    def _candidate(self, row: dict[str, str]) -> InstrumentCandidate:
        exchange = row["EXCH_ID"].upper()
        if exchange not in {"NSE", "BSE"}:
            raise MarketDataProviderError("provider_symbol_unavailable")
        segment = "NSE_EQ" if exchange == "NSE" else "BSE_EQ"
        symbol = (
            row.get("UNDERLYING_SYMBOL", "").strip()
            or row.get("SYMBOL_NAME", "").strip().removesuffix("-EQ")
        )
        return candidate_for_instrument(
            self.name,
            f"{row['SECURITY_ID']}|{segment}",
            symbol,
            symbol=symbol,
            display_name=row.get("DISPLAY_NAME") or symbol,
            asset_class="equity",
            venue=exchange,
            currency="INR",
            country="IN",
            timezone_name="Asia/Kolkata",
        ).model_copy(update={"is_verified": True})

    def search_instruments(self, query: str, limit: int) -> list[InstrumentCandidate]:
        needle = query.strip().casefold()
        if not needle:
            raise MarketDataProviderError("search_query_required")
        rows = list({
            id(row): row
            for (exchange, symbol), row in self.adapter._equity_index().items()
            if needle in symbol.casefold()
            and row.get("EXCH_ID", "").upper() == exchange
        }.values())
        return [self._candidate(row) for row in rows[:limit]]

    def get_instrument(self, provider_instrument_id: str) -> InstrumentCandidate:
        security_id, separator, segment = provider_instrument_id.partition("|")
        if not separator or segment not in {"NSE_EQ", "BSE_EQ"} or not security_id.isdigit():
            raise MarketDataProviderError("invalid_instrument_mapping")
        row = next(
            (
                item for item in self.adapter._equity_index().values()
                if item.get("SECURITY_ID") == security_id
                and item.get("EXCH_ID", "").upper()
                == ("NSE" if segment == "NSE_EQ" else "BSE")
            ),
            None,
        )
        if row is None:
            raise MarketDataProviderError("instrument_not_found")
        return self._candidate(row)

    def _mapping(self, instrument: InstrumentCandidate) -> tuple[str, str]:
        expected_segment = {
            "NSE": "NSE_EQ",
            "XNSE": "NSE_EQ",
            "NSI": "NSE_EQ",
            "NSE_EQ": "NSE_EQ",
            "BSE": "BSE_EQ",
            "XBOM": "BSE_EQ",
            "BOM": "BSE_EQ",
            "BSE_EQ": "BSE_EQ",
        }.get(instrument.venue.upper())
        if expected_segment is None:
            raise MarketDataProviderError("provider_symbol_unavailable")
        security_id, separator, mapped_segment = instrument.provider_instrument_id.partition("|")
        if not security_id.isdigit() or (
            separator and mapped_segment != expected_segment
        ):
            raise MarketDataProviderError("invalid_instrument_mapping")
        if not separator:
            indexed = self.adapter.find_verified_equity_mapping(
                instrument.symbol, instrument.venue
            )
            if indexed is None or indexed != (security_id, expected_segment):
                raise MarketDataProviderError("invalid_instrument_mapping")
        return security_id, expected_segment

    def get_latest_quote(self, instrument: InstrumentCandidate) -> HistoricalBar:
        security_id, segment = self._mapping(instrument)
        try:
            return self.adapter.get_market_quote(
                self.tokens["access_token"], self.tokens, segment, security_id
            )
        except BrokerAdapterError as error:
            raise MarketDataProviderError(
                error.category, status_code=error.status_code
            ) from None

    def get_historical_bars(
        self,
        instrument: InstrumentCandidate,
        interval: str,
        start: datetime,
        end: datetime,
        limit: int,
    ) -> list[HistoricalBar]:
        if interval not in {"1d", "1m"}:
            raise MarketDataProviderError("unsupported_interval")
        if start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise MarketDataProviderError("invalid_time_range")
        security_id, segment = self._mapping(instrument)
        bars: dict[datetime, HistoricalBar] = {}
        chunk_end = end
        chunk_days = 365 if interval == "1d" else 89
        for _ in range(24):
            if chunk_end <= start or len(bars) >= limit:
                break
            chunk_start = max(start, chunk_end - timedelta(days=chunk_days))
            if interval != "1d":
                _wait_for_dhan_history()
            try:
                returned = self.market_data_adapter.get_historical_bars(
                    segment,
                    security_id,
                    interval,
                    chunk_start,
                    chunk_end,
                )
            except MarketDataProviderError:
                raise
            except BrokerAdapterError as error:
                raise MarketDataProviderError(
                    error.category, status_code=error.status_code
                ) from None
            for bar in returned:
                bars[bar.timestamp] = bar
            chunk_end = chunk_start
        if chunk_end > start and len(bars) < limit:
            raise MarketDataProviderError("provider_request_cap_reached")
        return sorted(bars.values(), key=lambda bar: bar.timestamp)[-limit:]

    def health(self) -> ProviderHealth:
        return ProviderHealth(
            name=self.name,
            healthy=True,
            is_mock=False,
            capabilities=("instrument_search", "instrument_lookup", "historical_ohlcv", "latest_quote", "stream"),
            status="authenticated_session",
        )


class FundamentalSnapshotResponse(BaseModel):
    market_cap: Decimal | None
    pe: Decimal | None
    pb: Decimal | None
    dividend_yield: Decimal | None
    sector: str | None
    industry: str | None
    source: str
    fetched_at: datetime
    stale: bool


class FundamentalPeriodResponse(BaseModel):
    id: UUID
    period_type: str
    period_end: date
    currency: str
    revenue: Decimal | None
    net_income: Decimal | None
    eps: Decimal | None
    operating_margin: Decimal | None
    total_assets: Decimal | None
    total_liabilities: Decimal | None
    total_equity: Decimal | None
    operating_cash_flow: Decimal | None
    free_cash_flow: Decimal | None
    total_debt: Decimal | None
    return_on_equity_pct: Decimal | None
    debt_to_equity: Decimal | None
    shares_outstanding: Decimal | None
    source: str
    fetched_at: datetime
    stale: bool
    revenue_yoy_growth_pct: Decimal | None = None
    net_income_yoy_growth_pct: Decimal | None = None
    eps_yoy_growth_pct: Decimal | None = None
    free_cash_flow_yoy_growth_pct: Decimal | None = None


class FundamentalsResponse(BaseModel):
    instrument_id: UUID
    symbol: str
    currency: str
    snapshot: FundamentalSnapshotResponse | None
    fundamentals: list[FundamentalPeriodResponse]
    unavailable: bool
    message: str
    disclaimer: str = "Fundamentals are provider-reported decision support, not investment advice. No FX conversion is applied."


class InstrumentMasterInfo(BaseModel):
    isin: str | None
    exchange: str | None
    segment: str | None
    instrument_type: str | None
    lot_size: str | None
    tick_size: str | None
    listing_date: str | None
    expiry: str | None
    source: str


class CompanyProfileResponse(BaseModel):
    instrument_id: UUID
    symbol: str
    status: Literal["available", "unavailable"]
    name: str | None
    sector: str | None
    industry: str | None
    description: str | None
    market_cap: Decimal | None
    currency: str | None
    source: str
    fetched_at: datetime | None
    message: str
    instrument_master: InstrumentMasterInfo
    company_info: dict[str, Any] | None = None
    shareholding_history: dict[str, Any] | None = None
    disclaimer: str = "Company information is provider-reported decision support, not investment advice. No FX conversion is applied."


class OptionExpiryResponse(BaseModel):
    instrument_id: UUID
    symbol: str
    expiries: list[date]
    source: str = "Dhan"
    fetched_at: datetime


class OptionGreeksResponse(BaseModel):
    delta: Decimal | None = None
    theta: Decimal | None = None
    gamma: Decimal | None = None
    vega: Decimal | None = None


class OptionContractResponse(BaseModel):
    security_id: str | None = None
    average_price: Decimal | None = None
    implied_volatility: Decimal | None = None
    last_price: Decimal | None = None
    oi: int | None = None
    previous_close_price: Decimal | None = None
    previous_oi: int | None = None
    previous_volume: int | None = None
    top_ask_price: Decimal | None = None
    top_ask_quantity: int | None = None
    top_bid_price: Decimal | None = None
    top_bid_quantity: int | None = None
    volume: int | None = None
    greeks: OptionGreeksResponse


class OptionStrikeResponse(BaseModel):
    strike: Decimal
    ce: OptionContractResponse | None
    pe: OptionContractResponse | None


class OptionChainResponse(BaseModel):
    instrument_id: UUID
    symbol: str
    expiry: date
    underlying_price: Decimal | None
    strikes: list[OptionStrikeResponse]
    source: str = "Dhan"
    fetched_at: datetime


class OptionsSignalAPIResponse(BaseModel):
    action: Literal["BUY_CALL", "BUY_PUT", "EXIT_CALL", "EXIT_PUT", "NO_TRADE"]
    underlying_symbol: str
    as_of: datetime
    direction_score: int
    opposing_score: int
    selected_option_type: Literal["call", "put"] | None = None
    strike: Decimal | None = None
    reference_entry_premium: Decimal | None = None
    estimated_premium_risk_per_lot: Decimal | None = None
    suggested_lots_by_risk_budget: int | None = None
    option_return_pct_at_bid: Decimal | None = None
    reasons: list[str]
    blockers: list[str]
    evidence: dict[str, str | int | None]
    underlying_source: str | None
    chain_source: str | None
    bar_source: str
    chain_retrieved_at: datetime
    last_bar_timestamp: datetime | None
    disclaimer: str = "Decision support, not investment advice. No order was placed."


class FundamentalsSyncResponse(BaseModel):
    instrument_id: UUID
    status: Literal["available", "unavailable"]
    source: str | None
    fetched_at: datetime | None
    fundamentals_count: int
    message: str


def create_market_data_provider_chain(
    names: tuple[str, ...] | None = None,
    *,
    upstox_access_token: str | None = None,
    angel_one_provider: AngelOneProvider | None = None,
    dhan_provider: DhanMarketDataProvider | None = None,
) -> MarketDataProviderChain:
    providers: list[MarketDataProvider] = []
    selected_names = names or settings.market_data_provider_names
    for name in selected_names:
        if name == "angel_one" and angel_one_provider is not None:
            providers.append(angel_one_provider)
        elif name == "dhan" and dhan_provider is not None:
            providers.append(dhan_provider)
        elif name == "twelve_data":
            key = settings.twelve_data_api_key.get_secret_value() if settings.twelve_data_api_key else ""
            if key.strip():
                providers.append(TwelveDataProvider(key))
        elif name == "finnhub":
            key = settings.finnhub_api_key.get_secret_value() if settings.finnhub_api_key else ""
            if key.strip():
                providers.append(FinnhubProvider(key))
        elif name == "yfinance":
            providers.append(YahooFinanceProvider())
        # "delta_exchange" and "binance" are intentionally NOT built here: crypto has its own system (/crypto-delta).
        elif name == "upstox":
            if upstox_access_token and upstox_access_token.strip():
                providers.append(UpstoxProvider(upstox_access_token))
    providers = [provider for provider in providers if not provider.is_mock]
    return MarketDataProviderChain(providers)


def _market_data_credentials(
    db: Session,
    user_id: UUID,
    provider_name: str,
) -> tuple[AngelOneProvider | None, DhanMarketDataProvider | None, str | None]:
    from app.api.brokers import _fresh_tokens, decrypt_tokens

    angel_provider = None
    dhan_provider = None
    upstox_token = None
    if provider_name == "angel_one":
        row = _user_market_data_settings(db, user_id)
        api_key = (
            settings.angel_one_api_key.get_secret_value()
            if settings.angel_one_api_key
            else ""
        )
        if (
            row is None
            or not row.encrypted_angel_tokens
            or not api_key.strip()
            or not settings.angel_one_client_public_ip.strip()
        ):
            raise HTTPException(
                status_code=409,
                detail="Angel One market-data authentication is required.",
            )
        tokens = decrypt_tokens(row.encrypted_angel_tokens)
        expiry = row.angel_expires_at
        if expiry is not None and expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry is None or expiry <= datetime.now(timezone.utc) + timedelta(minutes=1):
            try:
                tokens, expiry = AngelOneProvider.refresh_session(api_key, tokens)
            except MarketDataProviderError:
                row.angel_expires_at = datetime.now(timezone.utc)
                db.commit()
                raise HTTPException(
                    status_code=401,
                    detail="Angel One session expired. Reconnect to restore market data.",
                ) from None
            row.encrypted_angel_tokens = _encrypt_market_tokens(tokens)
            row.angel_expires_at = expiry
            row.updated_at = datetime.now(timezone.utc)
            db.commit()
        angel_provider = AngelOneProvider(api_key, tokens)
    elif provider_name == "dhan":
        credential = db.scalar(
            select(BrokerCredential).where(
                BrokerCredential.user_id == user_id,
                BrokerCredential.broker == "dhan",
            )
        )
        if credential is None:
            raise HTTPException(
                status_code=409,
                detail={"code": "not_configured", "message": "Connect Dhan before requesting Dhan market data."},
            )
        tokens, blocker = _validated_dhan_tokens(credential)
        if blocker is not None:
            raise HTTPException(status_code=409, detail={
                "code": "config_blocker",
                "message": blocker,
            })
        dhan_provider = DhanMarketDataProvider(DhanAdapter(), tokens)
    elif provider_name == "upstox":
        credential = db.scalar(
            select(BrokerCredential).where(
                BrokerCredential.user_id == user_id,
                BrokerCredential.broker == "upstox",
            )
        )
        if credential is None:
            raise HTTPException(
                status_code=409,
                detail="upstox broker authentication is required.",
            )
        adapter = get_broker_adapter("upstox")
        tokens = _fresh_tokens(db, adapter, credential)
        upstox_token = tokens["access_token"]
    return angel_provider, dhan_provider, upstox_token


def _validated_dhan_tokens(
    credential: BrokerCredential,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, str], str | None]:
    from app.api.brokers import decrypt_tokens

    try:
        tokens = decrypt_tokens(credential.encrypted_tokens)
    except HTTPException:
        return {}, "Dhan credentials cannot be decrypted; reconnect Dhan."
    access_token = tokens.get("access_token", "")
    client_id = tokens.get("client_id", "")
    if not access_token or not client_id:
        return {}, "Dhan access token or client ID is missing; reconnect Dhan."
    try:
        encoded = access_token.split(".")[1]
        payload = base64.urlsafe_b64decode(
            encoded + "=" * (-len(encoded) % 4)
        )
        claims = json.loads(payload)
        expiry_value = claims.get("exp") if isinstance(claims, dict) else None
        if not isinstance(expiry_value, (int, float)) or isinstance(expiry_value, bool):
            raise ValueError
        jwt_expiry = datetime.fromtimestamp(expiry_value, timezone.utc)
    except (IndexError, ValueError, TypeError, OverflowError, json.JSONDecodeError):
        return {}, "Dhan access token expiry could not be verified; reconnect Dhan."
    current = now or datetime.now(timezone.utc)
    persisted_expiry = credential.expires_at
    if persisted_expiry.tzinfo is None:
        persisted_expiry = persisted_expiry.replace(tzinfo=timezone.utc)
    if min(jwt_expiry, persisted_expiry) <= current:
        return {}, "Dhan access token has expired; reconnect Dhan before retrying."
    return tokens, None


def _encrypt_market_tokens(tokens: dict[str, str]) -> str:
    from app.api.brokers import encrypt_tokens

    return encrypt_tokens(tokens)


def _available_market_data_sources(
    db: Session, user_id: UUID
) -> list[MarketDataSourceOption]:
    labels = {
        "angel_one": "Angel One SmartAPI",
        "dhan": "Dhan",
        "yfinance": "Yahoo Finance",
        "twelve_data": "Twelve Data",
        "finnhub": "Finnhub",
        "delta_exchange": "Delta Exchange",
        "binance": "Binance",
        "upstox": "Upstox",
    }
    configured = set(settings.market_data_provider_names)
    market_settings = _user_market_data_settings(db, user_id)
    angel_api_key = (
        settings.angel_one_api_key.get_secret_value()
        if settings.angel_one_api_key
        else ""
    )
    angel_configured = bool(
        angel_api_key.strip() and settings.angel_one_client_public_ip.strip()
    )
    angel_connected = bool(
        market_settings
        and market_settings.encrypted_angel_tokens
        and angel_configured
    )
    broker_credentials = {
        credential.broker: credential
        for credential in db.scalars(
            select(BrokerCredential).where(
                BrokerCredential.user_id == user_id,
                BrokerCredential.broker.in_(("dhan", "upstox")),
            )
        )
    }
    result: list[MarketDataSourceOption] = []
    disabled_providers = set(
        market_settings.disabled_providers if market_settings else []
    )
    for name in MARKET_DATA_FALLBACK_PRIORITY:
        if name not in labels:
            continue
        if name not in configured:
            result.append(MarketDataSourceOption(
                name=name,
                label=labels[name],
                available=False,
                status="provider_disabled_by_configuration",
            ))
            continue
        if name == "angel_one":
            angel_expiry = (
                market_settings.angel_expires_at
                if market_settings is not None
                else None
            )
            if angel_expiry is not None and angel_expiry.tzinfo is None:
                angel_expiry = angel_expiry.replace(tzinfo=timezone.utc)
            angel_session_valid = bool(
                angel_connected
                and angel_expiry is not None
                and angel_expiry > datetime.now(timezone.utc)
            )
            result.append(MarketDataSourceOption(
                name=name,
                label=labels[name],
                available=angel_connected,
                status=(
                    "connected"
                    if angel_session_valid
                    else "session_expired"
                    if angel_connected
                    else "needs_connection"
                    if angel_configured
                    else "provider_configuration_required"
                ),
                expires_at=angel_expiry,
            ))
        elif name in {"dhan", "upstox"}:
            credential = broker_credentials.get(name)
            enabled = (
                settings.broker_dhan_enabled
                and bool(
                    settings.dhan_api_key
                    and settings.dhan_api_key.get_secret_value().strip()
                    and settings.dhan_api_secret
                    and settings.dhan_api_secret.get_secret_value().strip()
                )
                if name == "dhan"
                else settings.broker_upstox_enabled
                and bool(
                    settings.upstox_client_id
                    and settings.upstox_client_id.get_secret_value().strip()
                    and settings.upstox_client_secret
                    and settings.upstox_client_secret.get_secret_value().strip()
                )
            )
            dhan_blocker = None
            if name == "dhan" and credential is not None and enabled:
                _, dhan_blocker = _validated_dhan_tokens(credential)
            connected = bool(credential and enabled and dhan_blocker is None)
            result.append(MarketDataSourceOption(
                name=name,
                label=labels[name],
                available=connected,
                status=(
                    "connected"
                    if connected
                    else "config_blocker"
                    if dhan_blocker
                    else "needs_connection"
                ),
            ))
        elif name == "twelve_data":
            available = bool(settings.twelve_data_api_key)
            result.append(MarketDataSourceOption(
                name=name,
                label=labels[name],
                available=available,
                status="configured" if available else "provider_configuration_required",
            ))
        elif name == "finnhub":
            available = bool(settings.finnhub_api_key)
            result.append(MarketDataSourceOption(
                name=name,
                label=labels[name],
                available=available,
                status="configured" if available else "provider_configuration_required",
            ))
        elif name == "yfinance":
            result.append(MarketDataSourceOption(
                name=name,
                label=labels[name],
                available=True,
                status="configured_connectivity_unverified",
            ))
    for source in result:
        source.enabled = source.name not in disabled_providers
    return result


def _default_market_data_source(
    db: Session, user_id: UUID
) -> str | None:
    sources = {
        option.name: option
        for option in _available_market_data_sources(db, user_id)
    }
    return next(
        (
            name for name in MARKET_DATA_FALLBACK_PRIORITY
            if (
                sources.get(name) is not None
                and sources[name].available
                and sources[name].enabled
            )
        ),
        None,
    )


def _selected_market_data_source(
    db: Session, user_id: UUID, sources: list[MarketDataSourceOption]
) -> str | None:
    preference = _user_market_data_settings(db, user_id)
    selected = preference.selected_provider if preference is not None else None
    indexed = {source.name: source for source in sources}
    if (
        selected is not None
        and selected in indexed
        and indexed[selected].available
        and indexed[selected].enabled
    ):
        return selected
    return _default_market_data_source(db, user_id)


def _exclusive_selected_source(db: Session, user_id: UUID) -> str | None:
    selected = _selected_market_data_source(
        db, user_id, _available_market_data_sources(db, user_id)
    )
    return selected if selected in SELECTED_SOURCE_EXCLUSIVE_PROVIDERS else None


def _stored_source_names(provider_name: str) -> tuple[str, str]:
    return (provider_name, f"{provider_name}_ws")


def get_market_data_provider(
    active_session: UserSession = Depends(get_active_session),
    db: Session = Depends(get_db),
) -> MarketDataProvider:
    if not active_session.user.email_verified:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "email_verification_required",
                "message": "Verify your email address before accessing market data.",
            },
        )
    return market_data_provider_for_user(db, active_session.user_id)


def market_data_provider_for_user(db: Session, user_id: UUID) -> MarketDataProvider:
    configured = set(settings.market_data_provider_names)
    source_options = {
        option.name: option
        for option in _available_market_data_sources(db, user_id)
    }
    providers: list[MarketDataProvider] = []
    unavailable: list[dict[str, str]] = []
    for name in (INSTRUMENT_SEARCH_PRIORITY if not settings.market_data_dhan_only else ("dhan",)):   # owner setting: Dhan is the only price-data source
        option = source_options.get(name)
        if option is not None and not option.enabled:
            unavailable.append({
                "provider": name,
                "reason": "provider_disabled_by_user",
            })
            continue
        if name not in configured or option is None or not option.available:
            unavailable.append({
                "provider": name,
                "reason": (
                    "provider_not_enabled_by_configuration"
                    if name not in configured or option is None
                    else "config_blocker"
                    if option.status == "config_blocker"
                    else "not_configured_or_authenticated"
                ),
            })
            continue
        try:
            angel_provider, dhan_provider, upstox_token = (
                _market_data_credentials(db, user_id, name)
                if name in {"angel_one", "dhan", "upstox"}
                else (None, None, None)
            )
        except HTTPException as error:
            logger.info("Skipping unavailable market-data provider %s for user %s.", name, user_id)
            detail = error.detail
            unavailable.append({
                "provider": name,
                "reason": (
                    "config_blocker"
                    if isinstance(detail, dict)
                    and detail.get("code") == "config_blocker"
                    else "authentication_expired"
                    if error.status_code == 401
                    else "authentication_required"
                    if error.status_code == 409
                    else "provider_unavailable"
                ),
            })
            continue
        providers.extend(create_market_data_provider_chain(
            (name,),
            upstox_access_token=upstox_token,
            angel_one_provider=angel_provider,
            dhan_provider=dhan_provider,
        ).providers)
    chain = MarketDataProviderChain(providers)
    chain.unavailable_providers = unavailable
    return chain


def _providers(provider: MarketDataProvider) -> list[MarketDataProvider]:
    providers = list(getattr(provider, "providers", [provider]))
    if not any(item.name in MARKET_DATA_FALLBACK_PRIORITY for item in providers):
        return providers
    indexed = {item.name: item for item in providers}
    ordered = [
        indexed[name]
        for name in MARKET_DATA_FALLBACK_PRIORITY
        if name in indexed
    ]
    ordered.extend(
        item for item in providers
        if item.name not in MARKET_DATA_FALLBACK_PRIORITY
    )
    return ordered


class ProviderCircuitBreaker:
    def __init__(
        self,
        *,
        threshold: int = 3,
        cooldown_seconds: float = 30,
        clock=time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self.clock = clock
        self._lock = threading.Lock()
        self._failures: dict[tuple[str | None, str], int] = {}
        self._blocked_until: dict[tuple[str | None, str], float] = {}
        self._half_open: set[tuple[str | None, str]] = set()

    def before_attempt(self, provider: str, owner: str | None = None) -> str | None:
        key = (owner, provider)
        with self._lock:
            now = self.clock()
            blocked_until = self._blocked_until.get(key)
            if blocked_until is None:
                return None
            if now < blocked_until:
                return "circuit_breaker_open"
            if key in self._half_open:
                return "circuit_breaker_probe_in_progress"
            self._half_open.add(key)
            return None

    def record_success(self, provider: str, owner: str | None = None) -> None:
        key = (owner, provider)
        with self._lock:
            self._failures.pop(key, None)
            self._blocked_until.pop(key, None)
            self._half_open.discard(key)

    def reset(self, provider: str) -> None:
        with self._lock:
            for key in [k for k in self._failures if k[1] == provider]:
                self._failures.pop(key, None)
            for key in [k for k in self._blocked_until if k[1] == provider]:
                self._blocked_until.pop(key, None)
            self._half_open = {k for k in self._half_open if k[1] != provider}

    def record_failure(
        self,
        provider: str,
        *,
        cooldown_seconds: float | None = None,
        owner: str | None = None,
    ) -> None:
        key = (owner, provider)
        with self._lock:
            failures = self._failures.get(key, 0) + 1
            self._failures[key] = failures
            self._half_open.discard(key)
            if failures >= self.threshold or cooldown_seconds is not None:
                cooldown = self.cooldown_seconds
                if cooldown_seconds is not None:
                    cooldown = max(0.0, min(cooldown_seconds, 300.0))
                self._blocked_until[key] = self.clock() + cooldown


_provider_circuit_breaker = ProviderCircuitBreaker()


def reset_provider_circuit_breaker(provider: str) -> None:
    _provider_circuit_breaker.reset(provider)


def _market_session_state(
    instrument: Instrument | InstrumentCandidate | None,
    now: datetime | None = None,
    *,
    raw_ltt: int | None = None,
    parsed_ltt_utc: datetime | None = None,
) -> Literal["open", "closed", "no_continuous_trading", "unknown"]:
    if instrument is None:
        return "unknown"
    country = instrument.country.upper()
    if country == "IN":
        zone = ZoneInfo("Asia/Kolkata")
        opening, closing = datetime_time(9, 15), datetime_time(15, 30)
    elif country == "US":
        zone = ZoneInfo("America/New_York")
        opening, closing = datetime_time(9, 30), datetime_time(16, 0)
    else:
        return "unknown"
    current_utc = now or datetime.now(timezone.utc)
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=timezone.utc)
    local = current_utc.astimezone(zone)
    session_open = local.replace(
        hour=opening.hour,
        minute=opening.minute,
        second=0,
        microsecond=0,
    )
    session_close = local.replace(
        hour=closing.hour,
        minute=closing.minute,
        second=0,
        microsecond=0,
    )
    is_open = (
        local.weekday() < 5
        and (country != "IN" or local.date() not in NSE_NON_TRADING_DATES)
        and session_open <= local < session_close
    )
    if country == "IN" and not is_open and raw_ltt is not None:
        logger.info(
            "NSE session check raw_ltt=%s parsed_utc=%s session_time_utc=%s "
            "current_utc=%s "
            "now_ist=%s session_open_ist=%s session_close_ist=%s is_open=%s",
            raw_ltt,
            (parsed_ltt_utc or current_utc).isoformat(),
            current_utc.isoformat(),
            datetime.now(timezone.utc).isoformat(),
            local.isoformat(),
            session_open.isoformat(),
            session_close.isoformat(),
            is_open,
        )
    return "open" if is_open else "closed"


def _expected_market_session_date(
    instrument: Instrument | InstrumentCandidate,
    now: datetime,
) -> date:
    country = instrument.country.upper()
    zone = ZoneInfo(instrument.timezone)
    local_now = _utc(now).astimezone(zone)
    opening = (
        datetime_time(9, 15)
        if country == "IN"
        else datetime_time(9, 30)
        if country == "US"
        else None
    )

    def is_trading_day(value: date) -> bool:
        return value.weekday() < 5 and not (
            country == "IN" and value in NSE_NON_TRADING_DATES
        )

    candidate = local_now.date()
    if not is_trading_day(candidate) or (
        opening is not None and local_now.time() < opening
    ):
        candidate -= timedelta(days=1)
        while not is_trading_day(candidate):
            candidate -= timedelta(days=1)
    return candidate


def _is_current_market_session(
    instrument: Instrument | InstrumentCandidate,
    market_timestamp: datetime,
    now: datetime,
) -> bool:
    observed_date = _utc(market_timestamp).astimezone(
        ZoneInfo(instrument.timezone)
    ).date()
    return observed_date == _expected_market_session_date(instrument, now)


def _venue_matches(instrument: Instrument, candidate: InstrumentCandidate) -> bool:
    aliases = {
        "NSE": {"NSE", "XNSE", "NSI", "NSE_EQ"},
        "BSE": {"BSE", "XBOM", "BOM", "BSE_EQ"},
    }
    expected = aliases.get(instrument.venue.upper(), {instrument.venue.upper()})
    actual = aliases.get(candidate.venue.upper(), {candidate.venue.upper()})
    return bool(expected & actual)


def _resolve_provider_candidate(
    db: Session, instrument: Instrument, provider: MarketDataProvider
) -> tuple[InstrumentCandidate, InstrumentProviderIdentifier]:
    mapping = next(
        (item for item in instrument.provider_identifiers if item.provider == provider.name),
        None,
    )
    if mapping is None:
        mapping = db.scalar(
            select(InstrumentProviderIdentifier).where(
                InstrumentProviderIdentifier.instrument_id == instrument.id,
                InstrumentProviderIdentifier.provider == provider.name,
            )
        )
    if mapping is not None:
        candidate = candidate_for_instrument(
            provider.name,
            mapping.provider_instrument_id,
            mapping.provider_symbol,
            symbol=instrument.symbol,
            display_name=instrument.display_name,
            asset_class=instrument.asset_class,
            venue=instrument.venue,
            currency=instrument.currency,
            country=instrument.country,
            timezone_name=instrument.timezone,
            is_synthetic=provider.is_mock,
            multiplier=instrument.multiplier,
            expiry=instrument.expiry,
            strike=instrument.strike,
            option_type=instrument.option_type,
        )
        candidate = candidate.model_copy(update={"is_verified": mapping.is_verified})
        return _validated_candidate(provider, candidate), mapping

    candidate: InstrumentCandidate | None = None
    if provider.name == "dhan" and isinstance(provider, DhanMarketDataProvider):
        # Exact ticker lookup first: the substring search below returns at most 50 rows, and a common ticker (RELIANCE: every Reliance group and
        # Nippon "Reliance" fund name) can sit past that cut, which failed the stock as provider_symbol_unavailable.
        exact = provider.adapter.find_verified_equity_mapping(instrument.symbol, instrument.venue)
        if exact is not None:
            try:
                found = provider.get_instrument(f"{exact[0]}|{exact[1]}")
            except MarketDataProviderError:
                found = None
            if (found is not None and found.symbol.casefold() == instrument.symbol.casefold() and found.currency == instrument.currency
                    and _venue_matches(instrument, found)):
                candidate = found
    if candidate is None and provider.name in {"twelve_data", "angel_one", "dhan"}:
        matches = (
            provider.search_instruments_for_exchange(
                instrument.symbol, instrument.venue, 50
            )
            if isinstance(provider, AngelOneProvider)
            else provider.search_instruments(instrument.symbol, 50)
        )
        candidate = next(
            (
                item for item in matches
                if item.symbol.casefold() == instrument.symbol.casefold()
                and item.currency == instrument.currency
                and _venue_matches(instrument, item)
            ),
            None,
        )
    elif provider.name in {"finnhub", "yfinance", "delta_exchange", "binance"}:
        if provider.name == "finnhub" and instrument.country == "IN":
            exchange = (
                "BSE"
                if instrument.venue.upper() in {"BSE", "XBOM", "BOM", "BSE_EQ"}
                else "NSE"
            )
            provider_symbol = f"{exchange}:{instrument.symbol.upper()}"
        elif provider.name == "yfinance":
            provider_symbol = canonical_provider_symbol(
                instrument.symbol, instrument.venue, instrument.country
            )
        else:
            provider_symbol = instrument.symbol.upper()
        provider_id = f"{provider_symbol}|{instrument.venue.upper()}"
        candidate = candidate_for_instrument(
            provider.name,
            provider_id,
            provider_symbol,
            symbol=instrument.symbol,
            display_name=instrument.display_name,
            asset_class=instrument.asset_class,
            venue=instrument.venue,
            currency=instrument.currency,
            country=instrument.country,
            timezone_name=instrument.timezone,
            multiplier=instrument.multiplier,
            expiry=instrument.expiry,
            strike=instrument.strike,
            option_type=instrument.option_type,
        )

    if candidate is None:
        raise MarketDataProviderError("provider_symbol_unavailable")
    existing_mapping = db.scalar(
        select(InstrumentProviderIdentifier).where(
            InstrumentProviderIdentifier.provider == provider.name,
            InstrumentProviderIdentifier.provider_instrument_id
            == candidate.provider_instrument_id,
        )
    )
    if existing_mapping is not None:
        if existing_mapping.instrument_id != instrument.id:
            raise MarketDataProviderError("provider_mapping_conflict")
        mapping = existing_mapping
        if mapping not in instrument.provider_identifiers:
            instrument.provider_identifiers.append(mapping)
        return _validated_candidate(provider, candidate), mapping

    mapping = InstrumentProviderIdentifier(
        instrument_id=instrument.id,
        provider=provider.name,
        provider_instrument_id=candidate.provider_instrument_id,
        provider_symbol=candidate.provider_symbol,
        is_verified=candidate.is_verified,
        last_seen_at=datetime.now(timezone.utc),
    )
    try:
        with db.begin_nested():
            db.add(mapping)
            db.flush()
    except IntegrityError:
        mapping = db.scalar(
            select(InstrumentProviderIdentifier).where(
                InstrumentProviderIdentifier.provider == provider.name,
                InstrumentProviderIdentifier.provider_instrument_id
                == candidate.provider_instrument_id,
            )
        )
        if mapping is None or mapping.instrument_id != instrument.id:
            raise MarketDataProviderError("provider_mapping_conflict")
    if mapping not in instrument.provider_identifiers:
        instrument.provider_identifiers.append(mapping)
    return _validated_candidate(provider, candidate), mapping


def _provider_history_limitation(
    provider_name: str, interval: str, start: datetime
) -> str | None:
    supported = {
        "angel_one": {"1d", "1h", "15m", "5m", "1m"},
        "dhan": {"1d", "1m", "5m", "15m", "25m", "1h"},
        "twelve_data": {"1d", "1h", "15m"},
        "finnhub": {"1d", "1h", "15m"},
        "yfinance": {"1d", "1h", "15m", "1m"},
        "delta_exchange": {"1d", "1h", "15m", "5m", "1m"},
        "binance": {"1d", "1h", "15m", "5m", "1m"},
        "upstox": {"1d", "1h", "15m", "1m"},
    }
    intervals = supported.get(provider_name)
    if intervals is not None and interval not in intervals:
        return "unsupported_interval"
    if provider_name == "yfinance":
        lookback_days = {"1m": 7, "15m": 60, "1h": 730}.get(interval)
        if lookback_days is not None and start < datetime.now(timezone.utc) - timedelta(days=lookback_days):
            return f"yfinance_{interval}_lookback_exceeded_{lookback_days}_days"
    return None


class ProviderHealthResponse(BaseModel):
    name: str
    healthy: bool
    is_mock: bool
    capabilities: list[str]
    status: str


class ProviderResponse(BaseModel):
    provider: ProviderHealthResponse
    configuration: str


class MarketDataSettingsResponse(BaseModel):
    selected_provider: str | None
    sources: list[MarketDataSourceOption]


class MarketDataSourceRequest(BaseModel):
    provider: Literal[
        "angel_one", "dhan", "yfinance", "twelve_data", "finnhub",
        "delta_exchange", "binance", "upstox",
    ]


class MarketDataProviderEnableRequest(BaseModel):
    enabled: bool


class ProviderBreakerResetResponse(BaseModel):
    provider: str
    state: Literal["closed"]
    consecutive_failures: int


class AngelOneConnectRequest(BaseModel):
    client_code: str = Field(min_length=1, max_length=64)
    pin: str = Field(min_length=4, max_length=32)
    totp: str = Field(pattern=r"^[0-9]{6}$")


class AngelOneConnectResponse(BaseModel):
    connected: bool
    expires_at: datetime
    message: str


class ProviderIdentifierResponse(BaseModel):
    provider: str
    provider_instrument_id: str
    provider_symbol: str
    is_verified: bool


class InstrumentResponse(BaseModel):
    id: UUID
    symbol: str
    display_name: str
    asset_class: str
    venue: str
    currency: str
    country: str
    timezone: str
    multiplier: Decimal | None
    tick_size: str | None
    expiry: date | None
    strike: Decimal | None
    option_type: str | None
    is_synthetic: bool
    relink_required: bool
    provider_identifiers: list[ProviderIdentifierResponse]


class MarketBarResponse(BaseModel):
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    source: str
    retrieved_at: datetime
    is_synthetic: bool
    provenance: Literal["provider", "derived_1m", "provider_fallback"] = "provider"
    session_date: date | None = None
    is_complete: bool = True


class FreshnessResponse(BaseModel):
    status: Literal["fresh", "stale", "unavailable", "never_fetched"]
    source: str | None
    last_successful_update: datetime | None
    latest_bar_timestamp: datetime | None
    is_synthetic: bool
    message: str


class ProviderAttemptResponse(BaseModel):
    provider: str
    outcome: Literal[
        "used", "unavailable", "unsupported", "stale", "skipped",
        "rate_limited", "no_new_bars", "config_blocker",
    ]
    reason: str | None = None
    reason_category: ReasonCategory | None = None
    http_status: int | None = None
    provider_error_code: str | None = None
    provider_message: str | None = None
    latency_ms: float | None = None
    bars: int = 0


class BackfillChunkDetail(TypedDict):
    start: datetime
    end: datetime
    provider: str | None
    response_status: int | None
    rows_returned: int
    rows_written: int
    outcome: str
    reason: str | None


class HistoryResponse(BaseModel):
    instrument_id: UUID
    interval: BarInterval
    freshness: FreshnessResponse
    bars: list[MarketBarResponse]
    offset: int
    limit: int
    provider_attempts: list[ProviderAttemptResponse] = Field(default_factory=list)
    fallback_reason: str | None = None
    provider: str | None = None
    fetched_at: datetime | None = None
    as_of: datetime | None = None
    currency: str | None = None
    session_state: Literal["open", "closed", "no_continuous_trading", "unknown"] = "unknown"
    is_cached: bool = True
    sync_status: Literal["success", "unavailable", "no_new_bars"] = "success"
    provider_intervals_requested: list[str] = Field(default_factory=list)
    coverage: dict[str, Any] | None = None
    interval_disagreements: list[dict[str, Any]] = Field(default_factory=list)
    sync_job: dict[str, Any] | None = None


class IndicatorValueResponse(BaseModel):
    value: Decimal | None
    is_synthetic: bool
    bars_required: int
    bars_used: int
    status: Literal["available", "insufficient_history"]


class IndicatorSeriesPointResponse(BaseModel):
    timestamp: datetime
    value: Decimal


class IndicatorsResponse(BaseModel):
    instrument_id: UUID
    symbol: str
    currency: str
    interval: BarInterval
    freshness: FreshnessResponse
    source: str | None
    latest_bar: datetime | None
    bars_available: int
    indicators: dict[str, IndicatorValueResponse]
    indicator_series: dict[str, list[IndicatorSeriesPointResponse]]
    disclaimer: str = "Decision support, not investment advice."


def _indicator_result(value: IndicatorValue) -> IndicatorValueResponse:
    return IndicatorValueResponse(
        value=value.value,
        is_synthetic=value.is_synthetic,
        bars_required=value.bars_required,
        bars_used=value.bars_used,
        status="available" if value.value is not None else "insufficient_history",
    )


def _ema_values(values: list[Decimal], period: int) -> list[Decimal | None]:
    result: list[Decimal | None] = [None] * len(values)
    if len(values) < period:
        return result
    average = sum(values[:period], Decimal("0")) / Decimal(period)
    result[period - 1] = average
    alpha = Decimal("2") / Decimal(period + 1)
    for index in range(period, len(values)):
        average = values[index] * alpha + average * (Decimal("1") - alpha)
        result[index] = average
    return result


def _indicator_series(
    bars: list[MarketBar], timezone_name: str
) -> dict[str, list[IndicatorSeriesPointResponse]]:
    keys = (
        "sma_20", "sma_50", "sma_200", "ema_20", "ema_50", "ema_200",
        "vwap", "bb_upper", "bb_middle", "bb_lower", "rsi_14",
        "macd", "macd_signal", "macd_histogram", "atr_14",
    )
    values: dict[str, list[IndicatorSeriesPointResponse]] = {
        key: [] for key in keys
    }
    closes = [bar.close for bar in bars]
    with localcontext() as context:
        context.prec = 34
        ema_values = {
            period: _ema_values(closes, period)
            for period in (20, 50, 200, 12, 26)
        }
        macd_values: list[Decimal] = []
        macd_indices: list[int] = []
        for index, (fast, slow) in enumerate(zip(ema_values[12], ema_values[26])):
            if fast is not None and slow is not None:
                macd_values.append(fast - slow)
                macd_indices.append(index)
        macd_index_by_bar = {
            bar_index: macd_index
            for macd_index, bar_index in enumerate(macd_indices)
        }
        signal_values = _ema_values(macd_values, 9)
        cumulative_volume = Decimal("0")
        cumulative_value = Decimal("0")
        current_session = None
        exchange_timezone = ZoneInfo(timezone_name)
        for index, bar in enumerate(bars):
            timestamp = _utc(bar.timestamp)
            if index >= 19:
                window = closes[index - 19:index + 1]
                mean = sum(window, Decimal("0")) / Decimal(20)
                variance = sum(
                    ((close - mean) ** 2 for close in window), Decimal("0")
                ) / Decimal(20)
                deviation = variance.sqrt() * Decimal("2")
                values["bb_upper"].append(IndicatorSeriesPointResponse(
                    timestamp=timestamp, value=mean + deviation
                ))
                values["bb_middle"].append(IndicatorSeriesPointResponse(
                    timestamp=timestamp, value=mean
                ))
                values["bb_lower"].append(IndicatorSeriesPointResponse(
                    timestamp=timestamp, value=mean - deviation
                ))
            for key, period, calculator in (
                ("sma_20", 20, sma),
                ("sma_50", 50, sma),
                ("sma_200", 200, sma),
                ("rsi_14", 14, rsi),
                ("atr_14", 14, atr),
            ):
                calculated = calculator(bars[:index + 1], period).value
                if calculated is not None:
                    values[key].append(IndicatorSeriesPointResponse(
                        timestamp=timestamp, value=calculated
                    ))
            for period in (20, 50, 200):
                calculated = ema_values[period][index]
                if calculated is not None:
                    values[f"ema_{period}"].append(IndicatorSeriesPointResponse(
                        timestamp=timestamp, value=calculated
                    ))

            session_date = timestamp.astimezone(exchange_timezone).date()
            if session_date != current_session:
                cumulative_volume = Decimal("0")
                cumulative_value = Decimal("0")
                current_session = session_date
            typical_price = (bar.high + bar.low + bar.close) / Decimal("3")
            cumulative_volume += bar.volume
            cumulative_value += typical_price * bar.volume
            if cumulative_volume > 0:
                values["vwap"].append(IndicatorSeriesPointResponse(
                    timestamp=timestamp,
                    value=cumulative_value / cumulative_volume,
                ))

            macd_index = macd_index_by_bar.get(index)
            if macd_index is not None:
                macd_value = macd_values[macd_index]
                values["macd"].append(IndicatorSeriesPointResponse(
                    timestamp=timestamp, value=macd_value
                ))
                signal_value = signal_values[macd_index]
                if signal_value is not None:
                    values["macd_signal"].append(IndicatorSeriesPointResponse(
                        timestamp=timestamp, value=signal_value
                    ))
                    values["macd_histogram"].append(IndicatorSeriesPointResponse(
                        timestamp=timestamp, value=macd_value - signal_value
                    ))
    return values


def require_verified_market_session(
    active_session: UserSession = Depends(get_active_session),
) -> UserSession:
    if not active_session.user.email_verified:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "email_verification_required",
                "message": "Verify your email address before viewing indicators.",
            },
        )
    return active_session


class QuoteResponse(BaseModel):
    instrument_id: UUID
    symbol: str
    currency: str
    source: str
    retrieved_at: datetime
    freshness: Literal["fresh", "stale"]
    freshness_status: Literal[
        "fresh", "stale", "historical", "unavailable", "synthetic",
        "unverified", "future_dated", "live", "delayed", "session_close",
        "prior_close", "unknown",
    ]
    is_current_session: bool
    freshness_message: str
    is_cached: bool
    is_synthetic: bool
    is_verified: bool
    provider_configured: bool
    provider_request_status: Literal["succeeded", "not_attempted", "failed"]
    provider_attempts: list[ProviderAttemptResponse] = Field(default_factory=list)
    fallback_reason: str | None = None
    provider_connection_status: Literal[
        "not_applicable_rest", "connected", "reconnecting", "disconnected", "unavailable"
    ] = "not_applicable_rest"
    feed_active: bool = False
    market_timestamp: datetime
    market_age_seconds: float
    absolute_change: Decimal | None = None
    percent_change: Decimal | None = None
    change_basis: str | None = None
    change_reason: str | None = None
    data_type: Literal[
        "provider_quote", "provider_snapshot", "live_tick", "daily_close"
    ]
    delivery_mode: Literal[
        "on_demand_rest", "rest_snapshot", "websocket_tick"
    ] = "on_demand_rest"
    stream_status: Literal[
        "not_configured", "active", "reconnecting", "stale", "unavailable"
    ] = "not_configured"
    provider_delay_seconds: None = None
    provider: str | None = None
    fetched_at: datetime | None = None
    as_of: datetime | None = None
    interval: str = "quote"
    session_state: Literal["open", "closed", "no_continuous_trading", "unknown"] = "unknown"
    price_source: Literal["ltp", "close", "unavailable"] = "unavailable"
    close_pending: bool = False
    bar: HistoricalBar


class WatchlistQuoteResponse(BaseModel):
    source: str
    retrieved_at: datetime
    freshness: Literal["fresh", "stale"]
    freshness_status: Literal[
        "fresh", "stale", "historical", "unavailable", "synthetic",
        "unverified", "future_dated", "live", "delayed", "session_close",
        "prior_close", "unknown",
    ]
    is_current_session: bool
    is_synthetic: bool
    is_verified: bool
    market_timestamp: datetime
    market_age_seconds: float
    data_type: Literal[
        "provider_quote", "provider_snapshot", "live_tick", "daily_close"
    ]
    close: Decimal
    absolute_change: Decimal | None = None
    percent_change: Decimal | None = None
    change_basis: str | None = None
    change_reason: str | None = None
    price_source: Literal["ltp", "close", "unavailable"] = "unavailable"
    as_of: datetime | None = None
    session_state: Literal["open", "closed", "no_continuous_trading", "unknown"] = "unknown"
    close_pending: bool = False


class WatchlistEntryResponse(BaseModel):
    instrument_id: UUID
    symbol: str
    display_name: str
    asset_class: str
    venue: str
    currency: str
    timezone: str
    is_synthetic: bool
    relink_required: bool
    quote: WatchlistQuoteResponse | None


class WatchlistRequest(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class WatchlistResponse(BaseModel):
    id: UUID
    name: str
    instrument_count: int
    created_at: datetime


def _instrument_response(
    instrument: Instrument, *, include_tick_size: bool = False
) -> InstrumentResponse:
    tick_size = None
    if include_tick_size:
        dhan_mapping = next(
            (
                mapping
                for mapping in instrument.provider_identifiers
                if mapping.provider == "dhan" and mapping.is_verified
            ),
            None,
        )
        if dhan_mapping is not None:
            details = DhanAdapter.get_instrument_master_details(
                dhan_mapping.provider_instrument_id,
                instrument.venue,
                instrument.symbol,
            )
            tick_size = details.get("tick_size") if details else None
    return InstrumentResponse(
        id=instrument.id,
        symbol=instrument.symbol,
        display_name=instrument.display_name,
        asset_class=instrument.asset_class,
        venue=instrument.venue,
        currency=instrument.currency,
        country=instrument.country,
        timezone=instrument.timezone,
        multiplier=instrument.multiplier,
        tick_size=tick_size,
        expiry=instrument.expiry,
        strike=instrument.strike,
        option_type=instrument.option_type,
        is_synthetic=instrument.is_synthetic,
        relink_required=instrument.relink_required,
        provider_identifiers=[
            ProviderIdentifierResponse(
                provider=mapping.provider,
                provider_instrument_id=mapping.provider_instrument_id,
                provider_symbol=mapping.provider_symbol,
                is_verified=mapping.is_verified,
            )
            for mapping in instrument.provider_identifiers
        ],
    )


def _validated_candidate(
    provider: MarketDataProvider, candidate: InstrumentCandidate
) -> InstrumentCandidate:
    validated = InstrumentCandidate.model_validate(candidate)
    if validated.provider != provider.name:
        raise MarketDataProviderError("provider_identity_mismatch")
    if validated.is_synthetic or provider.is_mock:
        raise MarketDataProviderError("synthetic_market_data_disabled")
    return validated


def _provider_id_lookup_keys(candidate: InstrumentCandidate) -> list[str]:
    if candidate.provider != "dhan":
        return [candidate.provider_instrument_id]
    bare, _, segment = candidate.provider_instrument_id.partition("|")
    if not segment:
        return [candidate.provider_instrument_id]
    return dhan_provider_id_variants(bare, segment)


def _find_provider_mapping(
    db: Session, candidate: InstrumentCandidate
) -> InstrumentProviderIdentifier | None:
    conditions = [
        InstrumentProviderIdentifier.provider_instrument_id.in_(
            _provider_id_lookup_keys(candidate)
        )
    ]
    if candidate.provider == "dhan" and "|" not in candidate.provider_instrument_id:
        # A bare security_id may be stored under any segment; resolve it only if unambiguous.
        conditions.append(
            InstrumentProviderIdentifier.provider_instrument_id.startswith(
                f"{candidate.provider_instrument_id}|"
            )
        )
    mappings = db.scalars(
        select(InstrumentProviderIdentifier)
        .where(
            InstrumentProviderIdentifier.provider == candidate.provider,
            or_(*conditions),
        )
        .options(selectinload(InstrumentProviderIdentifier.instrument).selectinload(Instrument.provider_identifiers))
    ).all()
    if len({mapping.instrument_id for mapping in mappings}) > 1:
        raise MarketDataProviderError("instrument_identity_ambiguous")
    return mappings[0] if mappings else None


def _identity_filter(candidate: InstrumentCandidate):
    """Canonical identity = the columns of uq_instruments_identity; NULLs compare equal (NULLS NOT DISTINCT)."""
    def same(column, value):
        return column.is_(None) if value is None else column == value

    return and_(
        Instrument.venue == candidate.venue,
        Instrument.symbol == candidate.symbol,
        Instrument.asset_class == candidate.asset_class,
        same(Instrument.expiry, candidate.expiry),
        same(Instrument.option_type, candidate.option_type),
        same(Instrument.strike, candidate.strike),
    )


def _find_instrument_by_identity(db: Session, candidate: InstrumentCandidate) -> Instrument | None:
    return db.scalar(
        select(Instrument)
        .where(_identity_filter(candidate))
        .options(selectinload(Instrument.provider_identifiers))
    )


def _refresh_mapping(
    mapping: InstrumentProviderIdentifier, candidate: InstrumentCandidate, observed_at: datetime
) -> None:
    mapping.provider_symbol = candidate.provider_symbol
    # A provider that merely lists the instrument again must never un-verify an established mapping.
    mapping.is_verified = mapping.is_verified or candidate.is_verified
    mapping.last_seen_at = observed_at


def _adopt_existing_instrument(
    instrument: Instrument, candidate: InstrumentCandidate, observed_at: datetime
) -> Instrument:
    """Attach this provider's identifier to an instrument that already exists under the same canonical identity.

    Existing UUID, other mappings and market data are untouched. Identity and market-semantic columns are never
    rewritten; a missing display name may be filled. A provider that already has a mapping on the instrument
    (verified or not) is left alone rather than given a second, ambiguous identifier.
    """
    keys = set(_provider_id_lookup_keys(candidate))
    same_provider = [m for m in instrument.provider_identifiers if m.provider == candidate.provider]
    exact = next((m for m in same_provider if m.provider_instrument_id in keys), None)
    if exact is not None:
        _refresh_mapping(exact, candidate, observed_at)
    elif not same_provider:
        instrument.provider_identifiers.append(InstrumentProviderIdentifier(
            provider=candidate.provider,
            provider_instrument_id=candidate.provider_instrument_id,
            provider_symbol=candidate.provider_symbol,
            is_verified=candidate.is_verified,
            last_seen_at=observed_at,
        ))
    if not (instrument.display_name or "").strip() and candidate.display_name:
        instrument.display_name = candidate.display_name
    return instrument


def _upsert_provider_instrument(
    db: Session, candidate: InstrumentCandidate, observed_at: datetime
) -> Instrument:
    """Resolve by provider id, then by canonical identity, and only then insert (race-safe via a savepoint)."""
    if candidate.is_synthetic:
        raise MarketDataProviderError("synthetic_market_data_disabled")
    for _attempt in range(2):
        mapping = _find_provider_mapping(db, candidate)
        if mapping is not None:
            _refresh_mapping(mapping, candidate, observed_at)
            return mapping.instrument
        existing = _find_instrument_by_identity(db, candidate)
        if existing is not None:
            return _adopt_existing_instrument(existing, candidate, observed_at)

        instrument = Instrument(
            symbol=candidate.symbol,
            display_name=candidate.display_name,
            asset_class=candidate.asset_class,
            venue=candidate.venue,
            currency=candidate.currency,
            country=candidate.country,
            timezone=candidate.timezone,
            multiplier=candidate.multiplier,
            expiry=candidate.expiry,
            strike=candidate.strike,
            option_type=candidate.option_type,
            is_synthetic=candidate.is_synthetic,
            created_at=observed_at,
        )
        instrument.provider_identifiers.append(
            InstrumentProviderIdentifier(
                provider=candidate.provider,
                provider_instrument_id=candidate.provider_instrument_id,
                provider_symbol=candidate.provider_symbol,
                is_verified=candidate.is_verified,
                last_seen_at=observed_at,
            )
        )
        try:
            # The savepoint confines a conflict to this insert: the request's transaction stays usable.
            with db.begin_nested():
                db.add(instrument)
                db.flush()
            return instrument
        except IntegrityError:
            # A concurrent request inserted the same instrument/provider id first. The loser re-resolves
            # and adopts the winner's row on the next pass instead of failing or duplicating it.
            logger.info("instrument_upsert_conflict symbol=%s venue=%s; adopting existing row", candidate.symbol, candidate.venue)
    raise MarketDataProviderError("instrument_identity_conflict")


def _get_instrument(db: Session, instrument_id: UUID) -> Instrument:
    instrument = db.scalar(
        select(Instrument)
        .where(Instrument.id == instrument_id)
        .options(selectinload(Instrument.provider_identifiers))
    )
    if instrument is None:
        raise HTTPException(status_code=404, detail="Instrument not found")
    return instrument


def _dhan_option_chain_context(
    db: Session,
    user_id: UUID,
    instrument: Instrument,
) -> tuple[DhanAdapter, dict[str, str], int, str]:
    if instrument.is_synthetic or instrument.country.upper() != "IN":
        raise HTTPException(
            status_code=422,
            detail="Dhan option chain requires a verified Indian underlying instrument.",
        )
    if instrument.asset_class not in {"equity", "index"}:
        raise HTTPException(
            status_code=422,
            detail="Dhan option chain is available only for equity and index underlyings.",
        )

    _, provider, _ = _market_data_credentials(db, user_id, "dhan")
    if provider is None:
        raise HTTPException(status_code=409, detail="Connect Dhan to request its option chain.")

    adapter = provider.adapter
    mapping = next(
        (
            item
            for item in instrument.provider_identifiers
            if item.provider == "dhan" and item.is_verified
        ),
        None,
    )
    if mapping is not None:
        parts = mapping.provider_instrument_id.split("|", 1)
        security_id = parts[0]
        segment = parts[1] if len(parts) == 2 else {
            "equity": {"NSE": "NSE_EQ", "BSE": "BSE_EQ"}.get(instrument.venue.upper()),
            "index": "IDX_I",
        }[instrument.asset_class]
    elif instrument.asset_class == "equity":
        resolved = adapter.find_verified_equity_mapping(
            instrument.symbol, instrument.venue
        )
        if resolved is None:
            raise HTTPException(
                status_code=422,
                detail="Dhan has no verified underlying mapping for this instrument.",
            )
        security_id, segment = resolved
    else:
        raise HTTPException(
            status_code=422,
            detail="Dhan has no verified underlying mapping for this instrument.",
        )

    if segment not in {"NSE_EQ", "BSE_EQ", "IDX_I", "MCX_COMM"}:
        raise HTTPException(
            status_code=422,
            detail="Dhan option chain does not support this underlying segment.",
        )
    try:
        underlying_scrip = int(security_id)
    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail="Dhan underlying security ID is invalid.",
        ) from error
    if underlying_scrip <= 0:
        raise HTTPException(
            status_code=422,
            detail="Dhan underlying security ID is invalid.",
        )
    return adapter, provider.tokens, underlying_scrip, segment


def _option_decimal(value: Any, field: str) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as error:
        raise HTTPException(
            status_code=502,
            detail=f"Dhan option-chain response has invalid {field}.",
        ) from error
    if not result.is_finite():
        raise HTTPException(
            status_code=502,
            detail=f"Dhan option-chain response has invalid {field}.",
        )
    return result


def _option_integer(value: Any, field: str) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError) as error:
        raise HTTPException(
            status_code=502,
            detail=f"Dhan option-chain response has invalid {field}.",
        ) from error


def _option_contract(raw: dict[str, Any]) -> OptionContractResponse:
    greeks = raw.get("greeks")
    if not isinstance(greeks, dict):
        greeks = {}
    return OptionContractResponse(
        security_id=str(raw["security_id"]) if raw.get("security_id") is not None else None,
        average_price=_option_decimal(raw.get("average_price"), "average price"),
        implied_volatility=_option_decimal(
            raw.get("implied_volatility"), "implied volatility"
        ),
        last_price=_option_decimal(raw.get("last_price"), "last price"),
        oi=_option_integer(raw.get("oi"), "open interest"),
        previous_close_price=_option_decimal(
            raw.get("previous_close_price"), "previous close"
        ),
        previous_oi=_option_integer(raw.get("previous_oi"), "previous open interest"),
        previous_volume=_option_integer(raw.get("previous_volume"), "previous volume"),
        top_ask_price=_option_decimal(raw.get("top_ask_price"), "ask price"),
        top_ask_quantity=_option_integer(
            raw.get("top_ask_quantity"), "ask quantity"
        ),
        top_bid_price=_option_decimal(raw.get("top_bid_price"), "bid price"),
        top_bid_quantity=_option_integer(
            raw.get("top_bid_quantity"), "bid quantity"
        ),
        volume=_option_integer(raw.get("volume"), "volume"),
        greeks=OptionGreeksResponse(
            delta=_option_decimal(greeks.get("delta"), "delta"),
            theta=_option_decimal(greeks.get("theta"), "theta"),
            gamma=_option_decimal(greeks.get("gamma"), "gamma"),
            vega=_option_decimal(greeks.get("vega"), "vega"),
        ),
    )


def _freshness(
    db: Session,
    instrument_id: UUID,
    interval: str,
    *,
    source: str | None = None,
    now: datetime | None = None,
) -> FreshnessResponse:
    instrument = db.get(Instrument, instrument_id)
    is_synthetic_instrument = instrument.is_synthetic if instrument else False
    sync_query = select(MarketDataSync).where(
            MarketDataSync.instrument_id == instrument_id,
            MarketDataSync.interval == interval,
        )
    if source is not None:
        sync_query = sync_query.where(MarketDataSync.source == source)
    sync = db.scalar(sync_query.order_by(
            MarketDataSync.attempted_at.desc(),
            MarketDataSync.succeeded_at.is_not(None).desc(),
        ))
    latest_bar_query = (
        select(MarketBar)
        .where(MarketBar.instrument_id == instrument_id, MarketBar.interval == interval)
        .where(MarketBar.is_synthetic.is_(True) if is_synthetic_instrument else MarketBar.is_synthetic.is_(False))
    )
    if source is not None:
        latest_bar_query = latest_bar_query.where(MarketBar.source == source)
    latest_bar = db.scalar(
        latest_bar_query.order_by(MarketBar.timestamp.desc()).limit(1)
    )
    if sync is None:
        return FreshnessResponse(
            status="never_fetched",
            source=None,
            last_successful_update=None,
            latest_bar_timestamp=_utc(latest_bar.timestamp) if latest_bar else None,
            is_synthetic=latest_bar.is_synthetic if latest_bar else False,
            message="No successful market-data request has been recorded.",
        )
    if sync.status != "success" or latest_bar is None or sync.succeeded_at is None:
        return FreshnessResponse(
            status="unavailable",
            source=sync.source,
            last_successful_update=_utc(sync.succeeded_at) if sync.succeeded_at else None,
            latest_bar_timestamp=_utc(latest_bar.timestamp) if latest_bar else None,
            is_synthetic=latest_bar.is_synthetic if latest_bar else False,
            message="Market data is unavailable for this instrument and interval.",
        )
    reference_time = now or datetime.now(timezone.utc)
    succeeded_at = _utc(sync.succeeded_at)
    if interval == "1d" and instrument is not None:
        is_current_session = _is_current_market_session(
            instrument,
            latest_bar.timestamp,
            reference_time,
        )
    else:
        freshness_seconds = settings.market_data_intraday_freshness_seconds
        is_current_session = (
            reference_time - succeeded_at
        ).total_seconds() <= freshness_seconds
    status: Literal["fresh", "stale", "unavailable", "never_fetched"] = (
        "fresh" if is_current_session else "stale"
    )
    return FreshnessResponse(
        status=status,
        source=sync.source,
        last_successful_update=_utc(sync.succeeded_at),
        latest_bar_timestamp=_utc(latest_bar.timestamp),
        is_synthetic=latest_bar.is_synthetic,
        message=(
            "Synthetic fixture data; freshness describes the last successful fetch, "
            "not a live exchange feed."
            if latest_bar.is_synthetic
            else "Freshness is based on the last successful provider fetch."
        ),
    )


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _validate_range(interval: str, start: datetime, end: datetime) -> tuple[datetime, datetime]:
    if start.utcoffset() is None or end.utcoffset() is None:
        raise HTTPException(status_code=422, detail="start and end must include a timezone")
    start_utc, end_utc = _utc(start), _utc(end)
    if start_utc >= end_utc:
        raise HTTPException(status_code=422, detail="start must be before end")
    if interval == "1d":
        start_utc = start_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        end_day_start = end_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        end_utc = end_day_start + (
            timedelta(days=1) if end_utc > end_day_start else timedelta()
        )
    return start_utc, end_utc


def _canonical_interval(interval: BarInterval) -> BarInterval:
    value = str(interval).strip().lower()
    if value == "60m":
        return "1h"
    if value == "1d":
        return value
    match = re.fullmatch(r"([1-9][0-9]*)(m|h)", value)
    if match is None or _interval_minutes(value) > 24 * 60:
        raise HTTPException(status_code=422, detail="interval must be 1d or a positive intraday minute/hour interval")
    return value


def _interval_minutes(interval: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]*)(m|h)", interval)
    if match is None:
        raise HTTPException(status_code=422, detail="Unsupported interval")
    amount = int(match.group(1))
    return amount * (60 if match.group(2) == "h" else 1)


def _session_alignment(instrument: Instrument) -> tuple[datetime_time, int, str, str] | None:
    """Return exchange open, session length in minutes, and alignment provenance."""
    country = instrument.country.upper()
    if country == "IN":
        return datetime_time(9, 15), 375, "venue session open 09:15 local", instrument.timezone
    if country == "US":
        return datetime_time(9, 30), 390, "venue session open 09:30 local", instrument.timezone
    if instrument.asset_class.lower() == "crypto":
        return datetime_time(0, 0), 1440, "UTC midnight (continuous venue day boundary)", "UTC"
    return None


def _aggregate_intraday(
    interval: str,
    alignment_time: str,
    session_minutes: int,
    zone_name: str,
    country: str,
    as_of_minute: str,
    base_rows: tuple[tuple[str, str, str, str, str, str, str], ...],
) -> tuple[tuple[tuple[Any, ...], ...], dict[str, Any]]:
    minutes = _interval_minutes(interval)
    zone = ZoneInfo(zone_name)
    open_time = datetime_time.fromisoformat(alignment_time)
    as_of = datetime.fromisoformat(as_of_minute)
    grouped: dict[datetime, list[tuple[datetime, Decimal, Decimal, Decimal, Decimal, Decimal, datetime]]] = {}
    observed_by_day: dict[date, set[datetime]] = {}
    for timestamp_text, open_text, high_text, low_text, close_text, volume_text, retrieved_text in base_rows:
        timestamp = datetime.fromisoformat(timestamp_text).astimezone(timezone.utc)
        local = timestamp.astimezone(zone)
        if local.second or local.microsecond:
            continue
        if session_minutes != 1440 and local.date().weekday() >= 5:
            continue
        if country.upper() == "IN" and local.date().year in NSE_CALENDAR_YEARS and local.date() in NSE_NON_TRADING_DATES:
            continue
        session_open = datetime.combine(local.date(), open_time, tzinfo=zone)
        session_close = session_open + timedelta(minutes=session_minutes)
        local_aware = local.replace(second=0, microsecond=0)
        if not session_open <= local_aware < session_close:
            continue
        observed_by_day.setdefault(local.date(), set()).add(
            local_aware.astimezone(timezone.utc)
        )
        offset = int((local_aware - session_open).total_seconds() // 60)
        bucket_offset = (offset // minutes) * minutes
        bucket_start = (session_open + timedelta(minutes=bucket_offset)).astimezone(timezone.utc)
        grouped.setdefault(bucket_start, []).append((
            timestamp,
            Decimal(open_text), Decimal(high_text), Decimal(low_text),
            Decimal(close_text), Decimal(volume_text),
            datetime.fromisoformat(retrieved_text).astimezone(timezone.utc),
        ))

    output: list[tuple[Any, ...]] = []
    gaps: list[dict[str, Any]] = []
    expected_total = observed_total = complete_buckets = 0
    for bucket_start, rows in sorted(grouped.items()):
        rows.sort(key=lambda item: item[0])
        local_start = bucket_start.astimezone(zone)
        session_open = datetime.combine(local_start.date(), open_time, tzinfo=zone)
        bucket_offset = int((local_start - session_open).total_seconds() // 60)
        expected = min(minutes, session_minutes - bucket_offset)
        expected_timestamps = [(bucket_start + timedelta(minutes=index)) for index in range(expected)]
        observed_timestamps = [row[0] for row in rows]
        missing = [stamp.isoformat() for stamp in expected_timestamps if stamp not in set(observed_timestamps)]
        bucket_end = bucket_start + timedelta(minutes=expected)
        complete = not missing and bucket_end <= as_of
        expected_total += expected
        observed_total += len(rows)
        if not complete and bucket_end <= as_of:
            gaps.append({
                "bucket_start": bucket_start.isoformat(),
                "base_interval": "1m",
                "expected_base_bars": expected,
                "observed_base_bars": len(rows),
                "missing_base_timestamps": missing,
            })
        elif not complete:
            gaps.append({
                "bucket_start": bucket_start.isoformat(),
                "base_interval": "1m",
                "expected_base_bars": expected,
                "observed_base_bars": len(rows),
                "missing_base_timestamps": missing,
                "incomplete": True,
            })
        if not complete and bucket_end <= as_of:
            continue
        complete_buckets += int(complete)
        output.append((
            bucket_start,
            rows[0][1],
            max(row[2] for row in rows),
            min(row[3] for row in rows),
            rows[-1][4],
            sum((row[5] for row in rows), Decimal("0")),
            max(row[6] for row in rows),
            complete,
        ))
    for day, observed in observed_by_day.items():
        if len(observed) < 2:
            continue
        first, last = min(observed), max(observed)
        missing_timestamps: list[str] = []
        cursor = first
        while cursor <= last:
            if cursor not in observed:
                missing_timestamps.append(cursor.isoformat())
            cursor += timedelta(minutes=1)
        if missing_timestamps:
            gaps.append({
                "session_date": day.isoformat(),
                "base_interval": "1m",
                "missing_base_timestamps": missing_timestamps,
                "note": "Missing 1m rows between observed base bars; affected derived buckets are omitted.",
            })
    coverage = {
        "base_interval": "1m",
        "alignment": f"{interval} buckets aligned to {alignment_time}; {session_minutes}-minute venue session",
        "expected_base_bars_in_observed_buckets": expected_total,
        "observed_base_bars": observed_total,
        "complete_buckets": complete_buckets,
        "gaps": gaps,
    }
    return tuple(output), coverage


def _cached_intraday_aggregation(
    cache_key: tuple[Any, ...],
    interval: str,
    alignment_time: str,
    session_minutes: int,
    zone_name: str,
    country: str,
    as_of_minute: str,
    base_rows: list[MarketBar],
) -> tuple[tuple[tuple[Any, ...], ...], dict[str, Any]]:
    with _intraday_aggregation_cache_lock:
        cached = _intraday_aggregation_cache.get(cache_key)
        if cached is not None:
            _intraday_aggregation_cache.move_to_end(cache_key)
            return cached
    immutable_base = tuple((
        _utc(row.timestamp).isoformat(), str(row.open), str(row.high),
        str(row.low), str(row.close), str(row.volume),
        _utc(row.retrieved_at).isoformat(),
    ) for row in base_rows)
    result = _aggregate_intraday(
        interval,
        alignment_time,
        session_minutes,
        zone_name,
        country,
        as_of_minute,
        immutable_base,
    )
    with _intraday_aggregation_cache_lock:
        _intraday_aggregation_cache[cache_key] = result
        _intraday_aggregation_cache.move_to_end(cache_key)
        while len(_intraday_aggregation_cache) > _INTRADAY_AGGREGATION_CACHE_SIZE:
            _intraday_aggregation_cache.popitem(last=False)
    return result


def _intraday_bucket_start(
    timestamp: datetime, instrument: Instrument, interval: str
) -> datetime | None:
    alignment = _session_alignment(instrument)
    if alignment is None:
        return None
    open_time, session_minutes, _description, zone_name = alignment
    zone = ZoneInfo(zone_name)
    local = _utc(timestamp).astimezone(zone).replace(second=0, microsecond=0)
    session_open = datetime.combine(local.date(), open_time, tzinfo=zone)
    session_close = session_open + timedelta(minutes=session_minutes)
    if not session_open <= local < session_close:
        return None
    minutes = _interval_minutes(interval)
    offset = int((local - session_open).total_seconds() // 60)
    bucket_offset = (offset // minutes) * minutes
    return (session_open + timedelta(minutes=bucket_offset)).astimezone(timezone.utc)


def _intraday_bucket_end(
    bucket_start: datetime, instrument: Instrument, interval: str
) -> datetime:
    alignment = _session_alignment(instrument)
    if alignment is None:
        return _utc(bucket_start) + timedelta(minutes=_interval_minutes(interval))
    open_time, session_minutes, _description, zone_name = alignment
    zone = ZoneInfo(zone_name)
    local_start = _utc(bucket_start).astimezone(zone)
    session_open = datetime.combine(local_start.date(), open_time, tzinfo=zone)
    offset = int((local_start - session_open).total_seconds() // 60)
    duration = min(_interval_minutes(interval), max(0, session_minutes - offset))
    return _utc(bucket_start) + timedelta(minutes=duration)


def _sync_record(
    db: Session,
    instrument_id: UUID,
    interval: str,
    *,
    source: str,
    attempted_at: datetime,
    status: str,
    rows_received: int,
    safe_error_code: str | None,
    requested_start: datetime | None = None,
    requested_end: datetime | None = None,
    requested_limit: int | None = None,
    rows_written: int = 0,
    response_status: int | None = None,
    safe_reason: str | None = None,
) -> MarketDataSync:
    sync = db.scalar(
        select(MarketDataSync).where(
            MarketDataSync.instrument_id == instrument_id,
            MarketDataSync.interval == interval,
            MarketDataSync.source == source,
        )
    )
    if sync is None:
        sync = MarketDataSync(
            instrument_id=instrument_id,
            interval=interval,
            source=source,
            attempted_at=attempted_at,
            succeeded_at=attempted_at if status == "success" else None,
            status=status,
            rows_received=rows_received,
            safe_error_code=safe_error_code,
            requested_start=requested_start,
            requested_end=requested_end,
            requested_limit=requested_limit,
            rows_written=rows_written,
            response_status=response_status,
            safe_reason=safe_reason,
        )
        db.add(sync)
    else:
        sync.attempted_at = attempted_at
        sync.succeeded_at = attempted_at if status == "success" else sync.succeeded_at
        sync.status = status
        sync.rows_received = rows_received
        sync.safe_error_code = safe_error_code
        sync.requested_start = requested_start
        sync.requested_end = requested_end
        sync.requested_limit = requested_limit
        sync.rows_written = rows_written
        sync.response_status = response_status
        sync.safe_reason = safe_reason
    return sync


def _record_sync_attempt(
    db: Session,
    *,
    instrument_id: UUID,
    interval: str,
    provider: str,
    start: datetime,
    end: datetime,
    limit: int,
    response_status: int | None,
    rows_returned: int,
    rows_written: int,
    outcome: str,
    reason: str | None,
    reason_category: ReasonCategory | None,
    attempted_at: datetime,
    http_diagnostics: list[dict[str, Any]] | None = None,
) -> None:
    if reason_category is not None and not isinstance(reason_category, ReasonCategory):
        raise ValueError("reason_category must be a ReasonCategory")
    db.add(MarketDataSyncAttempt(
        instrument_id=instrument_id,
        interval=interval,
        provider=provider,
        requested_start=start,
        requested_end=end,
        requested_limit=limit,
        response_status=response_status,
        rows_returned=rows_returned,
        rows_written=rows_written,
        outcome=outcome,
        reason=reason[:200] if reason else None,
        reason_category=reason_category.value if reason_category else None,
        http_diagnostics=http_diagnostics or [],
        attempted_at=attempted_at,
    ))


def _normalize_bar_timestamp(
    bar: HistoricalBar, candidate: InstrumentCandidate, interval: str
) -> HistoricalBar:
    if interval != "1d":
        return bar
    # Daily candles are keyed by their exchange-local session date, stored at UTC midnight.
    session_date = bar.timestamp.astimezone(ZoneInfo(candidate.timezone)).date()
    return bar.model_copy(update={
        "timestamp": datetime.combine(session_date, datetime.min.time(), tzinfo=timezone.utc)
    })


def _daily_session_date(timestamp: datetime) -> date:
    # Stored daily keys are UTC midnight of the exchange-local session date (see
    # _normalize_bar_timestamp), so the UTC calendar date is the session date. Using the
    # exchange zone here would shift US-zone sessions back one day.
    return _utc(timestamp).date()


def _persist_real_bars(
    db: Session,
    instrument: Instrument,
    provider: MarketDataProvider,
    candidate: InstrumentCandidate,
    interval: str,
    bars: list[HistoricalBar],
    retrieved_at: datetime,
) -> int:
    if provider.is_mock or candidate.is_synthetic:
        raise MarketDataProviderError("synthetic_market_data_disabled")
    values: list[dict] = []
    for bar in bars:
        values.append({
            "id": uuid4(),
            "instrument_id": instrument.id,
            "interval": interval,
            "timestamp": bar.timestamp,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
            "source": provider.name,
            "retrieved_at": retrieved_at,
            "is_synthetic": False,
        })
    if not values:
        return 0
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "postgresql":
        written = 0
        for offset in range(0, len(values), 4_000):
            statement = pg_insert(MarketBar).values(values[offset:offset + 4_000]).on_conflict_do_nothing(
                index_elements=["instrument_id", "interval", "timestamp", "source"]
            )
            result = db.execute(statement)
            written += max(0, result.rowcount or 0)
        return written
    if dialect_name == "sqlite":
        written = 0
        for offset in range(0, len(values), 50):
            statement = sqlite_insert(MarketBar).values(values[offset:offset + 50]).on_conflict_do_nothing(
                index_elements=["instrument_id", "interval", "timestamp", "source"]
            )
            result = db.execute(statement)
            written += max(0, result.rowcount or 0)
        return written
    written = 0
    for value in values:
        existing = db.scalar(
            select(MarketBar.id).where(
                MarketBar.instrument_id == instrument.id,
                MarketBar.interval == interval,
                MarketBar.timestamp == value["timestamp"],
                MarketBar.source == provider.name,
            )
        )
        if existing is None:
            db.add(MarketBar(**value))
            written += 1
    return written


def _provider_host(provider: MarketDataProvider) -> str:
    base_url = str(getattr(provider, "_base_url", "https://query1.finance.yahoo.com"))
    return urlsplit(base_url).hostname or provider.name


def _wait_for_provider(host: str) -> None:
    with _provider_rate_lock:
        now = time.monotonic()
        next_allowed = _provider_next_request.get(host, now)
        scheduled = max(now, next_allowed)
        _provider_next_request[host] = scheduled + 1.0
    if scheduled > now:
        time.sleep(scheduled - now)


def _retry_after_seconds(value: str | None, attempt: int) -> float:
    try:
        requested = float(value) if value is not None else 0.0
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            requested = (retry_at - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            requested = 0.0
    backoff = min(RETRY_AFTER_CAP_SECONDS, max(0.5, requested or (2 ** attempt)))
    return min(RETRY_AFTER_CAP_SECONDS, backoff + random.uniform(0, 0.2))


def _fetch_provider_history(
    active_provider: MarketDataProvider,
    candidate: InstrumentCandidate,
    interval: str,
    start: datetime,
    end: datetime,
    limit: int,
    request_budget: list[int] | None = None,
    rows_returned: list[int] | None = None,
    retry_depth: int = 0,
) -> list[HistoricalBar]:
    if active_provider.is_mock or candidate.is_synthetic:
        raise MarketDataProviderError("synthetic_market_data_disabled")
    for attempt in range(3):
        if request_budget is not None:
            if request_budget[0] <= 0:
                raise MarketDataProviderError("provider_request_cap_reached")
            request_budget[0] -= 1
        if getattr(active_provider, "name", "") != "dhan":
            _wait_for_provider(_provider_host(active_provider))      # Dhan is spaced by its adapter across the web and worker processes (dhan_history_min_gap_seconds); this extra one-a-second gate held every zone pass to a third of that
        try:
            returned = active_provider.get_historical_bars(
                candidate, interval, start, end, limit
            )
            if rows_returned is not None:
                rows_returned[0] += len(returned)
            bars = [
                _normalize_bar_timestamp(HistoricalBar.model_validate(bar), candidate, interval)
                for bar in returned
            ]
            if active_provider.name == "dhan" and interval != "1d":
                complete_at = datetime.now(timezone.utc)
                bar_duration = timedelta(minutes=_interval_minutes(interval))
                bars = [
                    bar for bar in bars
                    if _utc(bar.timestamp) + bar_duration <= complete_at
                ]
            if len(bars) > limit:
                if active_provider.name == "dhan" and interval != "1d":
                    bars = bars[-limit:]
                else:
                    raise MarketDataProviderError("provider_exceeded_bar_limit")
            timestamps = [bar.timestamp for bar in bars]
            if timestamps != sorted(set(timestamps)):
                raise MarketDataProviderError("provider_returned_duplicate_or_unsorted_bars")
            if any(not start <= bar.timestamp < end for bar in bars):
                raise MarketDataProviderError("provider_returned_out_of_range_bar")
            return bars
        except MarketDataProviderError as error:
            if error.status_code == 429 and attempt < 2:
                time.sleep(_retry_after_seconds(error.retry_after, attempt))
                continue
            is_transient_gateway_failure = (
                error.status_code == 504
                or (error.provider_error_code or "").strip().upper() == "M3"
            )
            if is_transient_gateway_failure:
                span = end - start
                if retry_depth < 3 and span > timedelta(days=1):
                    midpoint = start + span / 2
                    left = _fetch_provider_history(
                        active_provider, candidate, interval, start, midpoint,
                        limit, request_budget, rows_returned, retry_depth + 1,
                    )
                    if len(left) >= limit:
                        return left[-limit:]
                    right = _fetch_provider_history(
                        active_provider, candidate, interval, midpoint, end,
                        limit - len(left), request_budget, rows_returned, retry_depth + 1,
                    )
                    return sorted(left + right, key=lambda bar: bar.timestamp)
                if attempt < 2:
                    time.sleep(1.0 + attempt)
                    continue
            raise
        except ValidationError:
            raise MarketDataProviderError(
                "provider_unavailable_or_invalid_response"
            ) from None
    raise MarketDataProviderError("provider_rate_limit_exceeded", status_code=429)


def _sync_dhan_history(
    db: Session,
    instrument: Instrument,
    user: User,
    interval: str,
    start: datetime,
    end: datetime,
    limit: int,
    cached_bars: list[MarketBar],
) -> bool:
    if instrument.is_synthetic or instrument.currency.upper() != "INR":
        return False
    credential = db.scalar(
        select(BrokerCredential).where(
            BrokerCredential.user_id == user.id,
            BrokerCredential.broker == "dhan",
        )
    )
    adapter = DhanAdapter()
    if credential is None:
        return False
    if interval != "1d" and start < datetime.now(timezone.utc) - timedelta(days=365 * 5 + 2):
        raise HTTPException(
            status_code=422,
            detail="Dhan intraday history is available for up to five years; choose a later start date.",
        )
    try:
        if instrument.asset_class != "equity":
            return False
        mapping_values = adapter.find_verified_equity_mapping(
            instrument.symbol, instrument.venue
        )
        if mapping_values is None:
            logger.warning(
                "Dhan history unavailable instrument_id=%s reason=instrument_mapping_unverified",
                instrument.id,
            )
            return False
        security_id, exchange_segment = mapping_values
        provider_id_variants = dhan_provider_id_variants(security_id, exchange_segment)
        mapping_owner = db.scalar(
            select(InstrumentProviderIdentifier.instrument_id).where(
                InstrumentProviderIdentifier.provider == adapter.slug,
                InstrumentProviderIdentifier.provider_instrument_id.in_(provider_id_variants),
                InstrumentProviderIdentifier.instrument_id != instrument.id,
            )
        )
        if mapping_owner is not None:
            logger.warning(
                "Dhan history unavailable instrument_id=%s reason=instrument_mapping_conflict",
                instrument.id,
            )
            return False
        mapping = next(
            (
                item for item in instrument.provider_identifiers
                if item.provider == adapter.slug
            ),
            None,
        )
        if mapping is not None and mapping.provider_instrument_id not in provider_id_variants:
            logger.warning(
                "Dhan history unavailable instrument_id=%s reason=instrument_mapping_conflict",
                instrument.id,
            )
            return False
        if mapping is None:
            mapping = InstrumentProviderIdentifier(
                instrument_id=instrument.id,
                provider=adapter.slug,
                provider_instrument_id=dhan_provider_instrument_id(security_id, exchange_segment),
                provider_symbol=instrument.symbol,
                is_verified=True,
                last_seen_at=datetime.now(timezone.utc),
            )
            instrument.provider_identifiers.append(mapping)
            db.add(mapping)
        else:
            mapping.is_verified = True
            mapping.last_seen_at = datetime.now(timezone.utc)

        requested_start = start
        requested_end = end
        if cached_bars:
            oldest = min(_utc(row.timestamp) for row in cached_bars)
            newest = max(_utc(row.timestamp) for row in cached_bars)
            if start < oldest:
                requested_end = min(end, oldest)
            elif end > newest + timedelta(minutes={
                "1m": 1, "5m": 5, "15m": 15, "1h": 60,
                "1d": 1440,
            }[interval]):
                requested_start = max(start, newest + timedelta(minutes={
                    "1m": 1, "5m": 5, "15m": 15, "1h": 60,
                    "1d": 1440,
                }[interval]))
            else:
                return False
        if requested_start >= requested_end:
            return False

        from app.api.brokers import _fresh_tokens

        tokens = _fresh_tokens(db, adapter, credential)
        candidate = candidate_for_instrument(
            adapter.slug,
            dhan_provider_instrument_id(security_id, exchange_segment),
            instrument.symbol,
            symbol=instrument.symbol,
            display_name=instrument.display_name,
            asset_class=instrument.asset_class,
            venue=instrument.venue,
            currency=instrument.currency,
            country=instrument.country,
            timezone_name="Asia/Kolkata",
        )
        bars: list[HistoricalBar] = []
        chunk_end = requested_end
        while chunk_end > requested_start and len(bars) < limit:
            chunk_start = max(requested_start, chunk_end - timedelta(days=89))
            chunk = adapter.get_historical_bars(
                tokens["access_token"],
                tokens,
                exchange_segment,
                security_id,
                interval,
                chunk_start,
                chunk_end,
            )
            bars.extend(chunk)
            chunk_end = chunk_start
        bars = sorted(
            {bar.timestamp: bar for bar in bars}.values(),
            key=lambda bar: bar.timestamp,
        )[-limit:]
        if not bars:
            logger.info(
                "Dhan history returned no candles instrument_id=%s interval=%s",
                instrument.id,
                interval,
            )
            retrieved_at = datetime.now(timezone.utc)
            _sync_record(
                db,
                instrument.id,
                interval,
                source=adapter.slug,
                attempted_at=retrieved_at,
                status="success",
                rows_received=0,
                safe_error_code=None,
                requested_start=requested_start,
                requested_end=requested_end,
                requested_limit=limit,
                safe_reason="provider_no_history_for_range",
            )
            _record_sync_attempt(
                db,
                instrument_id=instrument.id,
                interval=interval,
                provider=adapter.slug,
                start=requested_start,
                end=requested_end,
                limit=limit,
                response_status=200,
                rows_returned=0,
                rows_written=0,
                outcome="success",
                reason="provider_no_history_for_range",
                reason_category=ReasonCategory.PROVIDER_NO_HISTORY_FOR_RANGE,
                attempted_at=retrieved_at,
            )
            db.commit()
            return True
        retrieved_at = datetime.now(timezone.utc)
        rows_written = _persist_real_bars(
            db, instrument, adapter, candidate, interval, bars, retrieved_at
        )
        _sync_record(
            db,
            instrument.id,
            interval,
            source=adapter.slug,
            attempted_at=retrieved_at,
            status="success",
            rows_received=len(bars),
            safe_error_code=None,
            requested_start=requested_start,
            requested_end=requested_end,
            requested_limit=limit,
            rows_written=rows_written,
            safe_reason=None if rows_written else "provider_data_already_stored",
        )
        _record_sync_attempt(
            db,
            instrument_id=instrument.id,
            interval=interval,
            provider=adapter.slug,
            start=requested_start,
            end=requested_end,
            limit=limit,
            response_status=None,
            rows_returned=len(bars),
            rows_written=rows_written,
            outcome="success" if rows_written else "unchanged",
            reason=None if rows_written else "provider_data_already_stored",
            reason_category=(
                None
                if rows_written
                else ReasonCategory.PROVIDER_DATA_ALREADY_STORED
            ),
            attempted_at=retrieved_at,
        )
        db.commit()
        return True
    except HTTPException:
        db.rollback()
        raise
    except BrokerReconnectRequired as error:
        credential.expires_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(
            status_code=401,
            detail="Dhan authentication expired. Reconnect and retry market-data sync.",
        ) from error
    except (BrokerAdapterError, BrokerRateLimited, KeyError, ValueError) as error:
        db.rollback()
        _log_market_data_failure(
            "Dhan historical request failed (instrument_id=%s interval=%s)",
            error,
            "dhan_historical_data_unavailable",
            instrument.id,
            interval,
        )
        return False


@router.get("/settings", response_model=MarketDataSettingsResponse)
def get_market_data_settings(
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> MarketDataSettingsResponse:
    sources = _available_market_data_sources(db, active_session.user_id)
    selected = _selected_market_data_source(
        db, active_session.user_id, sources
    )
    return MarketDataSettingsResponse(selected_provider=selected, sources=sources)


@router.put(
    "/settings/providers/{provider_name}",
    response_model=MarketDataSettingsResponse,
)
def set_market_data_provider_enabled(
    provider_name: str,
    request: MarketDataProviderEnableRequest,
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> MarketDataSettingsResponse:
    if provider_name not in MARKET_DATA_FALLBACK_PRIORITY:
        raise HTTPException(status_code=404, detail="Market-data provider not found")
    preference = _user_market_data_settings(db, active_session.user_id)
    if preference is None:
        preference = UserMarketDataSettings(
            user_id=active_session.user_id,
            disabled_providers=[],
            updated_at=datetime.now(timezone.utc),
        )
        db.add(preference)
    disabled = set(preference.disabled_providers or [])
    if request.enabled:
        disabled.discard(provider_name)
    else:
        disabled.add(provider_name)
    preference.disabled_providers = sorted(disabled)
    if (
        not request.enabled
        and preference.selected_provider == provider_name
    ):
        preference.selected_provider = None
    preference.updated_at = datetime.now(timezone.utc)
    db.commit()
    sources = _available_market_data_sources(db, active_session.user_id)
    return MarketDataSettingsResponse(
        selected_provider=_selected_market_data_source(
            db, active_session.user_id, sources
        ),
        sources=sources,
    )


@router.put("/settings/provider", response_model=MarketDataSettingsResponse)
def select_market_data_provider(
    request: MarketDataSourceRequest,
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> MarketDataSettingsResponse:
    sources = _available_market_data_sources(db, active_session.user_id)
    source = next(
        (
            item for item in sources
            if item.name == request.provider
        ),
        None,
    )
    if source is None or not source.available or not source.enabled:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "provider_not_eligible",
                "message": "Selected provider is not eligible for this account.",
            },
        )
    preference = _user_market_data_settings(db, active_session.user_id)
    now = datetime.now(timezone.utc)
    if preference is None:
        preference = UserMarketDataSettings(
            user_id=active_session.user_id,
            selected_provider=request.provider,
            disabled_providers=[],
            updated_at=now,
        )
        db.add(preference)
    else:
        preference.selected_provider = request.provider
        preference.updated_at = now
    db.commit()
    sources = _available_market_data_sources(db, active_session.user_id)
    return MarketDataSettingsResponse(
        selected_provider=_selected_market_data_source(
            db, active_session.user_id, sources
        ),
        sources=sources,
    )


@router.post(
    "/providers/{provider_name}/breaker/reset",
    response_model=ProviderBreakerResetResponse,
)
def reset_market_data_provider_breaker(
    provider_name: str,
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
) -> ProviderBreakerResetResponse:
    if provider_name not in MARKET_DATA_FALLBACK_PRIORITY:
        raise HTTPException(status_code=404, detail="Market-data provider not found")
    reset_provider_circuit_breaker(provider_name)
    return ProviderBreakerResetResponse(
        provider=provider_name,
        state="closed",
        consecutive_failures=0,
    )


def _require_market_data_two_factor(active_session: UserSession) -> None:
    if not active_session.user.two_factor_enabled or not active_session.two_factor_verified:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "two_factor_required",
                "message": "Verify this session with app-based two-factor authentication before connecting Angel One.",
            },
        )


@router.post("/settings/angel-one/connect", response_model=AngelOneConnectResponse)
def connect_angel_one(
    request: AngelOneConnectRequest,
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> AngelOneConnectResponse:
    _require_market_data_two_factor(active_session)
    reset_provider_circuit_breaker("angel_one")
    api_key = settings.angel_one_api_key.get_secret_value() if settings.angel_one_api_key else ""
    if not api_key.strip() or not settings.angel_one_client_public_ip.strip():
        raise HTTPException(
            status_code=503,
            detail="Angel One API key and registered client public IP must be configured on the backend.",
        )
    try:
        tokens, expires_at = AngelOneProvider.login(
            api_key,
            request.client_code.strip(),
            request.pin,
            request.totp,
        )
    except MarketDataProviderError as error:
        _log_market_data_failure(
            "Angel One login failed (provider=%s code=%s upstream_status=%s)",
            error,
            error.code,
            "angel_one",
            error.code,
            error.status_code,
        )
        if error.status_code == 429:
            raise HTTPException(
                status_code=429,
                detail="Angel One login was rate limited. Wait before retrying.",
            ) from None
        if error.code == "provider_authentication_failed":
            raise HTTPException(
                status_code=401,
                detail="Angel One rejected the client code, PIN, or current authenticator code.",
            ) from None
        if error.code == "provider_timeout":
            raise HTTPException(
                status_code=504,
                detail="Timed out connecting to Angel One SmartAPI. Check provider availability and retry.",
            ) from None
        if error.code == "provider_network_error":
            raise HTTPException(
                status_code=502,
                detail="Could not reach Angel One SmartAPI. Check outbound network access and retry.",
            ) from None
        if error.code == "provider_subscription_required":
            raise HTTPException(
                status_code=403,
                detail="Angel One reports this SmartAPI app or account lacks access. Check its API permissions.",
            ) from None
        if error.code == "invalid_provider_response":
            raise HTTPException(
                status_code=502,
                detail="Angel One SmartAPI returned an invalid login response. Retry or contact provider support.",
            ) from None
        if error.code == "provider_server_error":
            status = (
                f" (HTTP {error.status_code})"
                if error.status_code is not None
                else ""
            )
            raise HTTPException(
                status_code=502,
                detail=f"Angel One SmartAPI returned an upstream server error{status}. Retry later.",
            ) from None
        if error.status_code is not None and 400 <= error.status_code < 500:
            raise HTTPException(
                status_code=502,
                detail=f"Angel One SmartAPI rejected the login request (HTTP {error.status_code}). Check app configuration and retry.",
            ) from None
        raise HTTPException(
            status_code=502,
            detail="Angel One authentication could not be completed because SmartAPI rejected or could not process the login request. Retry after checking provider status.",
        ) from None
    preference = _user_market_data_settings(db, active_session.user_id)
    now = datetime.now(timezone.utc)
    if preference is None:
        preference = UserMarketDataSettings(
            user_id=active_session.user_id,
            selected_provider=None,
            disabled_providers=[],
            updated_at=now,
        )
        db.add(preference)
    preference.encrypted_angel_tokens = _encrypt_market_tokens(tokens)
    preference.angel_expires_at = expires_at
    preference.angel_connected_at = now
    preference.updated_at = now
    db.commit()
    reset_provider_circuit_breaker("angel_one")
    return AngelOneConnectResponse(
        connected=True,
        expires_at=expires_at,
        message="Angel One market-data session connected. Credentials and session tokens remain backend-only.",
    )


@router.post("/settings/angel-one/disconnect", response_model=MarketDataSettingsResponse)
def disconnect_angel_one(
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> MarketDataSettingsResponse:
    preference = _user_market_data_settings(db, active_session.user_id)
    reset_provider_circuit_breaker("angel_one")
    if preference is not None:
        preference.encrypted_angel_tokens = None
        preference.angel_expires_at = None
        preference.angel_connected_at = None
        if preference.selected_provider == "angel_one":
            preference.selected_provider = None
        preference.updated_at = datetime.now(timezone.utc)
        db.commit()
    return MarketDataSettingsResponse(
        selected_provider=(
            preference.selected_provider
            if preference is not None and preference.selected_provider
            else _default_market_data_source(db, active_session.user_id)
        ),
        sources=_available_market_data_sources(db, active_session.user_id),
    )


@router.get("/provider", response_model=ProviderResponse)
def provider_status(
    provider: MarketDataProvider = Depends(get_market_data_provider),
    _user: User = Depends(get_current_user),
):
    try:
        health: ProviderHealth = provider.health()
    except (MarketDataProviderError, TimeoutError):
        raise HTTPException(status_code=503, detail="Market-data provider is unavailable")
    return ProviderResponse(
        provider=ProviderHealthResponse(
            name=health.name,
            healthy=health.healthy,
            is_mock=health.is_mock,
            capabilities=list(health.capabilities),
            status=health.status,
        ),
        configuration=(
            "synthetic fixture provider"
            if health.is_mock
            else "no real market-data provider configured"
            if health.status == "no_real_provider_configured"
            else "public providers; no API credentials required"
            if health.status.startswith("provider_chain:public_provider")
            else "credentials configured; live connectivity is not verified"
        ),
    )


@router.get("/instruments", response_model=list[InstrumentResponse])
def search_instruments(
    query: str = Query(min_length=1, max_length=80),
    limit: int = Query(default=20, ge=1, le=50),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        providers = {item.name: item for item in _providers(provider)}
        candidates = [
            _validated_candidate(providers[candidate.provider], candidate)
            for candidate in provider.search_instruments(query.strip(), limit)
            if candidate.provider in providers
        ]
        if len(candidates) > limit:
            raise MarketDataProviderError("provider_exceeded_search_limit")
        instruments = [
            _upsert_provider_instrument(db, candidate, datetime.now(timezone.utc))
            for candidate in candidates
        ]
        db.commit()
        for instrument in instruments:
            db.refresh(instrument)
        return [_instrument_response(instrument) for instrument in instruments]
    except (MarketDataProviderError, TimeoutError, ValueError, IntegrityError):
        db.rollback()
        raise HTTPException(status_code=503, detail="Instrument search is temporarily unavailable")


@router.get("/instruments/{instrument_id}", response_model=InstrumentResponse)
def get_instrument(
    instrument_id: UUID,
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _instrument_response(
        _get_instrument(db, instrument_id), include_tick_size=True
    )


def _growth(current: Decimal | None, previous: Decimal | None) -> Decimal | None:
    if current is None or previous in (None, Decimal("0")):
        return None
    return (current - previous) / abs(previous) * Decimal("100")


def _ratio(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    if numerator is None or denominator in (None, Decimal("0")):
        return None
    return (numerator / denominator).quantize(Decimal("0.00000001"))


def _fundamental_period_responses(
    rows: list[InstrumentFundamental],
) -> list[FundamentalPeriodResponse]:
    ordered = sorted(rows, key=lambda row: row.period_end)
    values: list[FundamentalPeriodResponse] = []
    for row in ordered:
        previous = [
            candidate for candidate in ordered
            if 360 <= (row.period_end - candidate.period_end).days <= 370
        ]
        prior = min(previous, key=lambda candidate: abs((row.period_end - candidate.period_end).days - 365), default=None)
        equity_ratio = _ratio(row.net_income, row.total_equity)
        values.append(FundamentalPeriodResponse(
            id=row.id,
            period_type=row.period_type,
            period_end=row.period_end,
            currency=row.currency,
            revenue=row.revenue,
            net_income=row.net_income,
            eps=row.eps,
            operating_margin=row.operating_margin,
            total_assets=row.total_assets,
            total_liabilities=row.total_liabilities,
            total_equity=row.total_equity,
            operating_cash_flow=row.operating_cash_flow,
            free_cash_flow=row.free_cash_flow,
            total_debt=row.total_debt,
            return_on_equity_pct=equity_ratio * Decimal("100") if equity_ratio is not None else None,
            debt_to_equity=_ratio(row.total_debt, row.total_equity),
            shares_outstanding=row.shares_outstanding,
            source=row.source,
            fetched_at=_utc(row.fetched_at),
            stale=fundamentals_service.is_stale(row.fetched_at),
            revenue_yoy_growth_pct=_growth(row.revenue, prior.revenue if prior else None),
            net_income_yoy_growth_pct=_growth(row.net_income, prior.net_income if prior else None),
            eps_yoy_growth_pct=_growth(row.eps, prior.eps if prior else None),
            free_cash_flow_yoy_growth_pct=_growth(row.free_cash_flow, prior.free_cash_flow if prior else None),
        ))
    return values


def _dhan_company_details(
    db: Session, user_id: UUID, instrument: Instrument
) -> tuple[dict[str, Any] | None, datetime | None, str]:
    """(raw Dhan CO/RATIOS/SHP payload, actual retrieval time, reason when unavailable). One request per security is shared
    by concurrent callers and cached briefly; a failure is reported, never raised."""
    mapping = next((m for m in instrument.provider_identifiers if m.provider == "dhan" and m.is_verified), None)
    if mapping is None:
        return None, None, "No verified Dhan instrument mapping is available."
    security_id, _, segment = mapping.provider_instrument_id.partition("|")
    if not security_id.isdigit() or segment not in {"NSE_EQ", "BSE_EQ"}:
        return None, None, "Dhan Company Info supports only verified NSE/BSE equity mappings."
    try:
        _, provider, _ = _market_data_credentials(db, user_id, "dhan")
        if provider is None:
            return None, None, "No authenticated Dhan connection is available."

        def request_company_info() -> dict[str, Any] | None:
            return {"retrieved_at": datetime.now(timezone.utc), "data": provider.adapter.get_company_info(
                provider.tokens["access_token"], provider.tokens, security_id, segment, metrics=("CO", "RATIOS", "SHP"))}

        # Dhan returns {"CO": {...}, "RATIOS": {...}, "SHP": {...}} directly under "data". The retrieval time travels with
        # the payload so a cached response never claims to be fresher than it is.
        fetched = dhan_company_info.fetch_once(f"raw:{security_id}", request_company_info)
    except (HTTPException, BrokerAdapterError):
        return None, None, "Dhan Company Info is unavailable for this instrument."
    if not fetched:
        return None, None, "Dhan Company Info returned no usable profile fields."
    return fetched["data"], fetched["retrieved_at"], ""


@router.get(
    "/instruments/{instrument_id}/company-profile",
    response_model=CompanyProfileResponse,
)
def get_instrument_company_profile(
    instrument_id: UUID,
    _session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> CompanyProfileResponse:
    instrument = _get_instrument(db, instrument_id)
    try:
        shareholding_history = nse_disclosures.read_cached(instrument.symbol)
    except Exception:  # noqa: BLE001 - informational only; never break the profile response
        shareholding_history = None
    dhan_mapping = next(
        (
            item
            for item in instrument.provider_identifiers
            if item.provider == "dhan" and item.is_verified
        ),
        None,
    )
    master_details = None
    if dhan_mapping is not None:
        try:
            master_details = DhanAdapter.get_instrument_master_details(
                dhan_mapping.provider_instrument_id,
                instrument.venue,
                instrument.symbol,
            )
        except BrokerAdapterError as error:
            logger.info(
                "Dhan instrument master unavailable instrument_id=%s error=%s",
                instrument.id,
                str(error),
            )
    instrument_master = InstrumentMasterInfo(
        **(
            master_details
            if master_details is not None
            else {
                "isin": None,
                "exchange": instrument.venue,
                "segment": None,
                "instrument_type": instrument.asset_class.upper(),
                "lot_size": None,
                "tick_size": None,
                "listing_date": None,
                "expiry": None,
            }
        ),
        source=(
            "Dhan instrument master"
            if master_details is not None
            else "Instrument record (Dhan master unavailable)"
        ),
    )
    if instrument.is_synthetic:
        return CompanyProfileResponse(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            status="unavailable",
            name=None,
            sector=None,
            industry=None,
            description=None,
            market_cap=None,
            currency=None,
            source="Yahoo Finance",
            fetched_at=None,
            message="Yahoo Finance company profile is unavailable for synthetic instruments.",
            instrument_master=instrument_master,
            shareholding_history=shareholding_history,
        )
    selected_source = _exclusive_selected_source(db, _session.user_id)
    if selected_source in {"dhan", "angel_one"}:
        source_label = "Dhan Company Info" if selected_source == "dhan" else "Angel One"
        if selected_source != "dhan":
            return CompanyProfileResponse(
                instrument_id=instrument.id,
                symbol=instrument.symbol,
                status="unavailable",
                name=None,
                sector=None,
                industry=None,
                description=None,
                market_cap=None,
                currency=instrument.currency,
                source=source_label,
                fetched_at=None,
                message="Company profile is unavailable from the selected Angel One source.",
                instrument_master=instrument_master,
                shareholding_history=shareholding_history,
            )
        company_data, company_retrieved_at, unavailable_reason = _dhan_company_details(db, _session.user_id, instrument)
        overview = company_data.get("CO") if isinstance(company_data, dict) and isinstance(company_data.get("CO"), dict) else {}
        sector = (overview.get("SECTOR") or "").strip() or None if isinstance(overview.get("SECTOR"), str) else None
        industry = (overview.get("INDUSTRY") or "").strip() or None if isinstance(overview.get("INDUSTRY"), str) else None
        raw_market_cap = overview.get("MARKET_CAP")
        try:
            market_cap = Decimal(str(raw_market_cap)) * Decimal("10000000") if raw_market_cap not in (None, "") else None
            if market_cap is not None and not (market_cap.is_finite() and market_cap > 0):
                market_cap = None
        except (InvalidOperation, TypeError, ValueError):
            market_cap = None
        company_info = dhan_company_info.describe_all(company_data, fetched_at=company_retrieved_at) if isinstance(company_data, dict) else None
        available = company_info is not None and any(
            f["presence"] == "populated" for g in company_info["groups"] for f in g["fields"])
        return CompanyProfileResponse(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            status="available" if available else "unavailable",
            name=instrument.display_name if available else None,
            sector=sector,
            industry=industry,
            description=None,
            market_cap=market_cap,
            currency=instrument.currency if market_cap is not None else None,
            source=source_label,
            fetched_at=company_retrieved_at if available else None,
            message=(
                "Dhan Company Info returned. Every field Dhan sent is listed below with its verification status."
                if available else (unavailable_reason or "Dhan Company Info returned no usable profile fields.")
            ),
            instrument_master=instrument_master,
            shareholding_history=shareholding_history,
            company_info=company_info if available else None,
        )
    mapping = next(
        (
            item
            for item in instrument.provider_identifiers
            if item.provider == "yfinance"
        ),
        None,
    )
    provider_symbol = (
        mapping.provider_symbol
        if mapping is not None
        else canonical_provider_symbol(
            instrument.symbol, instrument.venue, instrument.country
        )
    )
    # Dhan's Company Info is shown whenever Dhan is connected and mapped, even when Yahoo supplies the profile text.
    dhan_info: dict[str, Any] | None = None
    try:
        dhan_data, dhan_at, _reason = _dhan_company_details(db, _session.user_id, instrument)
        if isinstance(dhan_data, dict):
            dhan_info = dhan_company_info.describe_all(dhan_data, fetched_at=dhan_at)
    except Exception:  # noqa: BLE001 - informational only; never break the profile response
        dhan_info = None
    try:
        profile = fundamentals_service.fetch_yfinance_company_profile(provider_symbol)
    except MarketDataProviderError as error:
        rate_limited = error.code in {
            "provider_rate_limit_exceeded",
            "rate_limited",
            "yfinance_cooldown_active",
        }
        return CompanyProfileResponse(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            status="unavailable",
            name=None,
            sector=None,
            industry=None,
            description=None,
            market_cap=None,
            currency=None,
            source="Yahoo Finance",
            fetched_at=None,
            message=(
                "Yahoo Finance profile unavailable - rate limited."
                if rate_limited
                else "Yahoo Finance did not provide a company profile for this instrument."
            ),
            instrument_master=instrument_master,
            shareholding_history=shareholding_history,
            company_info=dhan_info,
        )
    except (TimeoutError, ValueError):
        return CompanyProfileResponse(
            instrument_id=instrument.id,
            symbol=instrument.symbol,
            status="unavailable",
            name=None,
            sector=None,
            industry=None,
            description=None,
            market_cap=None,
            currency=None,
            source="Yahoo Finance",
            fetched_at=None,
            message="Yahoo Finance did not provide a company profile for this instrument.",
            instrument_master=instrument_master,
            shareholding_history=shareholding_history,
            company_info=dhan_info,
        )
    has_profile = any(
        profile.get(field) is not None
        for field in ("name", "sector", "industry", "description", "market_cap")
    )
    return CompanyProfileResponse(
        instrument_id=instrument.id,
        symbol=instrument.symbol,
        status="available" if has_profile else "unavailable",
        name=profile["name"],
        sector=profile["sector"],
        industry=profile["industry"],
        description=profile["description"],
        market_cap=profile["market_cap"],
        currency=profile["currency"] or instrument.currency,
        source="Yahoo Finance",
        fetched_at=datetime.now(timezone.utc) if has_profile else None,
        message=(
            "Yahoo Finance company profile returned."
            if has_profile
            else "Yahoo Finance returned no company-profile fields for this instrument."
        ),
        instrument_master=instrument_master,
        shareholding_history=shareholding_history,
        company_info=dhan_info,
    )


@router.get(
    "/instruments/{instrument_id}/option-chain/expiries",
    response_model=OptionExpiryResponse,
)
def get_instrument_option_expiries(
    instrument_id: UUID,
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> OptionExpiryResponse:
    instrument = _get_instrument(db, instrument_id)
    adapter, tokens, underlying_scrip, underlying_segment = (
        _dhan_option_chain_context(db, active_session.user_id, instrument)
    )
    try:
        raw_expiries = adapter.get_option_expiries(
            tokens["access_token"],
            tokens,
            underlying_scrip,
            underlying_segment,
        )
    except BrokerReconnectRequired as error:
        raise HTTPException(
            status_code=401,
            detail="Dhan session expired. Reconnect to restore option-chain access.",
        ) from error
    except BrokerRateLimited as error:
        raise HTTPException(
            status_code=429,
            detail="Dhan option-chain rate limit reached; retry after 3 seconds.",
        ) from error
    except BrokerAdapterError as error:
        raise HTTPException(
            status_code=502,
            detail="Dhan could not provide the option expiry list.",
        ) from error
    try:
        expiries = sorted({date.fromisoformat(value) for value in raw_expiries})
    except ValueError as error:
        raise HTTPException(
            status_code=502,
            detail="Dhan option expiry list contains an invalid date.",
        ) from error
    return OptionExpiryResponse(
        instrument_id=instrument.id,
        symbol=instrument.symbol,
        expiries=expiries,
        fetched_at=datetime.now(timezone.utc),
    )


@router.get(
    "/instruments/{instrument_id}/option-chain",
    response_model=OptionChainResponse,
)
def get_instrument_option_chain(
    instrument_id: UUID,
    expiry: date = Query(...),
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> OptionChainResponse:
    instrument = _get_instrument(db, instrument_id)
    adapter, tokens, underlying_scrip, underlying_segment = (
        _dhan_option_chain_context(db, active_session.user_id, instrument)
    )
    try:
        payload = adapter.get_option_chain(
            tokens["access_token"],
            tokens,
            underlying_scrip,
            underlying_segment,
            expiry.isoformat(),
        )
    except BrokerReconnectRequired as error:
        raise HTTPException(
            status_code=401,
            detail="Dhan session expired. Reconnect to restore option-chain access.",
        ) from error
    except BrokerRateLimited as error:
        raise HTTPException(
            status_code=429,
            detail="Dhan option-chain rate limit reached; retry after 3 seconds.",
        ) from error
    except BrokerAdapterError as error:
        raise HTTPException(
            status_code=502,
            detail="Dhan could not provide the option chain.",
        ) from error

    raw_strikes = payload.get("oc")
    if not isinstance(raw_strikes, dict):
        raise HTTPException(
            status_code=502,
            detail="Dhan option-chain response has no strike data.",
        )
    strikes = []
    for raw_strike, raw_contracts in raw_strikes.items():
        if not isinstance(raw_contracts, dict):
            raise HTTPException(
                status_code=502,
                detail="Dhan option-chain response has an invalid strike.",
            )
        strike = _option_decimal(raw_strike, "strike")
        if strike is None:
            raise HTTPException(
                status_code=502,
                detail="Dhan option-chain response has an invalid strike.",
            )
        call = raw_contracts.get("ce")
        put = raw_contracts.get("pe")
        if call is not None and not isinstance(call, dict):
            raise HTTPException(
                status_code=502,
                detail="Dhan option-chain response has an invalid call contract.",
            )
        if put is not None and not isinstance(put, dict):
            raise HTTPException(
                status_code=502,
                detail="Dhan option-chain response has an invalid put contract.",
            )
        strikes.append(OptionStrikeResponse(
            strike=strike,
            ce=_option_contract(call) if isinstance(call, dict) else None,
            pe=_option_contract(put) if isinstance(put, dict) else None,
        ))
    strikes.sort(key=lambda item: item.strike)
    return OptionChainResponse(
        instrument_id=instrument.id,
        symbol=instrument.symbol,
        expiry=expiry,
        underlying_price=_option_decimal(payload.get("last_price"), "underlying price"),
        strikes=strikes,
        fetched_at=datetime.now(timezone.utc),
    )


@router.get(
    "/instruments/{instrument_id}/option-chain/signal",
    response_model=OptionsSignalAPIResponse,
)
def get_instrument_option_signal(
    instrument_id: UUID,
    expiry: date = Query(...),
    position_option_type: Literal["call", "put"] | None = None,
    position_strike: Decimal | None = Query(default=None, gt=0),
    position_entry_premium: Decimal | None = Query(default=None, gt=0),
    capital: Decimal | None = Query(default=None, gt=0),
    risk_fraction: Decimal = Query(default=Decimal("0.005"), gt=0, le=Decimal("0.02")),
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> OptionsSignalAPIResponse:
    """Evaluate an options setup from Dhan chain data and Dhan 1m-derived 5m bars.

    This endpoint is advisory-only. It never submits or simulates orders. Both
    the option chain and intraday bars are sourced from Dhan to avoid mixing
    candle histories from different providers. Retrieval time is not treated as
    a source market timestamp, so unverifiable quote freshness blocks action.
    """
    provided_position_fields = (
        position_option_type is not None,
        position_strike is not None,
        position_entry_premium is not None,
    )
    if any(provided_position_fields) and not all(provided_position_fields):
        raise HTTPException(
            status_code=422,
            detail="An open position requires option type, strike, and entry premium together.",
        )

    instrument = _get_instrument(db, instrument_id)
    market_zone = ZoneInfo("Asia/Kolkata")
    now = datetime.now(timezone.utc)
    session_date = now.astimezone(market_zone).date()
    expiry_at = datetime.combine(
        expiry,
        datetime_time(hour=15, minute=30),
        tzinfo=market_zone,
    )

    session_open = datetime.combine(
        session_date, datetime_time(9, 15), tzinfo=market_zone
    ).astimezone(timezone.utc)
    history = _get_history_response(
        instrument_id=instrument_id,
        interval="5m",
        start=session_open,
        end=now,
        offset=0,
        limit=MAX_BARS,
        _user=db.get(User, active_session.user_id),
        provider=market_data_provider_for_user(db, active_session.user_id),
        db=db,
        source_override="dhan",
    )
    current_session_rows = [
        bar for bar in history.bars
        if bar.is_complete
        and _utc(bar.timestamp).astimezone(market_zone).date() == session_date
    ]

    bars = [
        SignalOHLCVBar(
            timestamp=_utc(bar.timestamp),
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
            is_synthetic=bar.is_synthetic,
        )
        for bar in current_session_rows
    ]

    chain_response = get_instrument_option_chain(
        instrument_id=instrument_id,
        expiry=expiry,
        active_session=active_session,
        db=db,
    )
    now = datetime.now(timezone.utc)
    market_session_open = _market_session_state(instrument, now) == "open"
    chain_quotes: list[SignalOptionQuote] = []
    for strike_row in chain_response.strikes:
        for option_type, contract in (("call", strike_row.ce), ("put", strike_row.pe)):
            if contract is None:
                continue
            chain_quotes.append(SignalOptionQuote(
                strike=strike_row.strike,
                option_type=option_type,
                expiry_at=expiry_at,
                bid=contract.top_bid_price or Decimal("0"),
                ask=contract.top_ask_price or Decimal("0"),
                bid_qty=Decimal(contract.top_bid_quantity or 0),
                ask_qty=Decimal(contract.top_ask_quantity or 0),
                ltp=contract.last_price or Decimal("0"),
                volume=Decimal(contract.volume or 0),
                open_interest=Decimal(contract.oi or 0),
                delta=contract.greeks.delta,
                gamma=contract.greeks.gamma,
                theta=contract.greeks.theta,
                vega=contract.greeks.vega,
                implied_volatility=contract.implied_volatility,
                lot_size=None,
            ))

    spot = chain_response.underlying_price or Decimal("0")
    active_position = None
    if all(provided_position_fields):
        active_position = ActiveOptionPosition(
            option_type=position_option_type,
            strike=position_strike,
            expiry_at=expiry_at,
            entry_premium=position_entry_premium,
        )

    signal = evaluate_options_signal(OptionsSignalInput(
        underlying_symbol=instrument.symbol,
        chain_underlying_symbol=chain_response.symbol,
        as_of=now,
        spot=spot,
        spot_timestamp=None,
        spot_source="dhan_option_chain_underlying",
        chain_timestamp=None,
        chain_source=chain_response.source,
        chain_spot=spot,
        expiry_at=expiry_at,
        bars=bars,
        chain=chain_quotes,
        exchange_timezone="Asia/Kolkata",
        capital=capital,
        risk_fraction=risk_fraction,
        active_position=active_position,
        market_session_open=market_session_open,
    ))
    return OptionsSignalAPIResponse(
        action=signal.action,
        underlying_symbol=signal.underlying_symbol,
        as_of=signal.as_of,
        direction_score=signal.direction_score,
        opposing_score=signal.opposing_score,
        selected_option_type=signal.selected_option_type,
        strike=signal.strike,
        reference_entry_premium=signal.reference_entry_premium,
        estimated_premium_risk_per_lot=signal.estimated_premium_risk_per_lot,
        suggested_lots_by_risk_budget=signal.suggested_lots_by_risk_budget,
        option_return_pct_at_bid=signal.option_return_pct_at_bid,
        reasons=list(signal.reasons),
        blockers=list(signal.blockers),
        evidence=signal.evidence,
        underlying_source=signal.underlying_source,
        chain_source=signal.chain_source,
        bar_source="dhan",
        chain_retrieved_at=_utc(chain_response.fetched_at),
        last_bar_timestamp=_utc(bars[-1].timestamp) if bars else None,
    )


@router.post(
    "/instruments/{instrument_id}/fundamentals/sync",
    response_model=FundamentalsSyncResponse,
)
def sync_instrument_fundamentals(
    instrument_id: UUID,
    _session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> FundamentalsSyncResponse:
    instrument = _get_instrument(db, instrument_id)
    instrument_id = instrument.id
    if instrument.is_synthetic:
        return FundamentalsSyncResponse(
            instrument_id=instrument.id,
            status="unavailable",
            source=None,
            fetched_at=None,
            fundamentals_count=0,
            message="Fundamentals are unavailable for synthetic demo instruments; no fallback data was used.",
        )
    chain = create_market_data_provider_chain(("yfinance",))
    yfinance_provider = next(
        (active for active in _providers(chain) if active.name == "yfinance"),
        None,
    )
    if yfinance_provider is None:
        return FundamentalsSyncResponse(
            instrument_id=instrument.id,
            status="unavailable",
            source=None,
            fetched_at=None,
            fundamentals_count=0,
            message="Fundamentals are unavailable because the yfinance provider could not be initialized.",
        )
    try:
        candidate, _mapping = _resolve_provider_candidate(db, instrument, yfinance_provider)
        rows, snapshot = fundamentals_service.sync_instrument_fundamentals(
            db, instrument, candidate.provider_symbol
        )
    except (MarketDataProviderError, TimeoutError, ValueError) as error:
        db.rollback()
        message = (
            "No Yahoo Finance symbol mapping is available for this instrument."
            if isinstance(error, MarketDataProviderError)
            and error.code == "provider_symbol_unavailable"
            else "The Yahoo Finance symbol mapping conflicts with another instrument."
            if isinstance(error, MarketDataProviderError)
            and error.code == "provider_mapping_conflict"
            else "The provider could not supply fundamentals for this instrument. "
            "No synthetic fallback is used and no values were estimated."
        )
        return FundamentalsSyncResponse(
            instrument_id=instrument_id,
            status="unavailable",
            source=None,
            fetched_at=None,
            fundamentals_count=0,
            message=message,
        )
    snapshot_fields = ("market_cap", "pe", "pb", "dividend_yield", "sector", "industry")
    has_values = any(getattr(snapshot, field) is not None for field in snapshot_fields) or any(
        getattr(row, field) is not None
        for row in rows
        for field in (
            "revenue", "net_income", "eps", "operating_margin", "total_assets",
            "total_liabilities", "total_equity", "operating_cash_flow",
            "free_cash_flow", "total_debt", "shares_outstanding",
        )
    )
    if not has_values:
        return FundamentalsSyncResponse(
            instrument_id=instrument_id,
            status="unavailable",
            source=snapshot.source,
            fetched_at=_utc(snapshot.fetched_at),
            fundamentals_count=len(rows),
            message="The provider returned no non-null fundamentals. No values were estimated.",
        )
    return FundamentalsSyncResponse(
        instrument_id=instrument_id,
        status="available",
        source=snapshot.source,
        fetched_at=_utc(snapshot.fetched_at),
        fundamentals_count=len(rows),
        message="Provider fundamentals synchronized.",
    )


@router.get(
    "/instruments/{instrument_id}/fundamentals",
    response_model=FundamentalsResponse,
)
def get_instrument_fundamentals(
    instrument_id: UUID,
    period_type: Literal["annual", "quarterly"] | None = Query(default=None),
    _session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> FundamentalsResponse:
    instrument = _get_instrument(db, instrument_id)
    query = select(InstrumentFundamental).where(
        InstrumentFundamental.instrument_id == instrument.id
    )
    if period_type is not None:
        query = query.where(InstrumentFundamental.period_type == period_type)
    fundamentals = list(db.scalars(query))
    snapshot = db.scalar(
        select(InstrumentSnapshot)
        .where(InstrumentSnapshot.instrument_id == instrument.id)
        .limit(1)
    )
    snapshot_response = None if snapshot is None else FundamentalSnapshotResponse(
        market_cap=snapshot.market_cap,
        pe=snapshot.pe,
        pb=snapshot.pb,
        dividend_yield=snapshot.dividend_yield,
        sector=snapshot.sector,
        industry=snapshot.industry,
        source=snapshot.source,
        fetched_at=_utc(snapshot.fetched_at),
        stale=fundamentals_service.is_stale(snapshot.fetched_at),
    )
    rows = _fundamental_period_responses(fundamentals)
    snapshot_has_values = snapshot is not None and any(
        getattr(snapshot, field) is not None
        for field in ("market_cap", "pe", "pb", "dividend_yield", "sector", "industry")
    )
    period_has_values = any(
        getattr(row, field) is not None
        for row in fundamentals
        for field in (
            "revenue", "net_income", "eps", "operating_margin", "total_assets",
            "total_liabilities", "total_equity", "operating_cash_flow",
            "free_cash_flow", "total_debt", "shares_outstanding",
        )
    )
    unavailable = not snapshot_has_values and not period_has_values
    return FundamentalsResponse(
        instrument_id=instrument_id,
        symbol=instrument.symbol,
        currency=instrument.currency,
        snapshot=snapshot_response,
        fundamentals=rows,
        unavailable=unavailable,
        message=(
            "No non-null fundamentals are stored for this instrument; request a provider sync."
            if unavailable
            else "Provider-reported fundamentals are shown with source and freshness."
        ),
    )


@indicators_router.get(
    "/instruments/{instrument_id}/indicators", response_model=IndicatorsResponse
)
def get_instrument_indicators(
    instrument_id: UUID,
    interval: BarInterval = Query(default="1d"),
    source: str | None = Query(default=None, min_length=1, max_length=32),
    _session: UserSession = Depends(require_verified_market_session),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    db: Session = Depends(get_db),
) -> IndicatorsResponse:
    instrument = _get_instrument(db, instrument_id)
    interval = _canonical_interval(interval)
    active_providers = _providers(provider)
    exclusive_source = _exclusive_selected_source(db, _session.user_id)
    if exclusive_source is not None:
        if source is not None and source != exclusive_source:
            raise HTTPException(
                status_code=409,
                detail="Requested source is not the selected market data source.",
            )
        selected_source = exclusive_source
    else:
        selected_source = source or (
            active_providers[0].name if active_providers else None
        )
    now = datetime.now(timezone.utc)
    history = get_history(
        instrument_id=instrument_id,
        interval=interval,
        start=now - timedelta(days=365 * 5),
        end=now,
        offset=0,
        limit=250_000,
        _user=db.get(User, _session.user_id),
        provider=provider,
        db=db,
    )
    bars = history.bars
    calculated = compute_indicators(bars)
    indicators = {
        name: _indicator_result(value)
        for name, value in calculated.__dict__.items()
    }
    indicator_series = _indicator_series(bars, instrument.timezone)
    return IndicatorsResponse(
        instrument_id=instrument.id,
        symbol=instrument.symbol,
        currency=instrument.currency,
        interval=interval,
        freshness=history.freshness,
        source=(
            f"derived:{selected_source}:1m with provider fallback"
            if interval != "1d" and any(
                bar.provenance == "provider_fallback" for bar in bars
            )
            else f"derived:{selected_source}:1m"
            if interval != "1d" and bars
            else history.provider
        ),
        latest_bar=history.as_of,
        bars_available=len(bars),
        indicators=indicators,
        indicator_series=indicator_series,
    )


@router.get("/watchlist", response_model=list[WatchlistEntryResponse])
def get_watchlist(
    watchlist_id: UUID | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    statement = (
        select(WatchlistInstrument)
        .where(WatchlistInstrument.user_id == user.id)
        .options(
            selectinload(WatchlistInstrument.instrument).selectinload(
                Instrument.provider_identifiers
            )
        )
        .order_by(WatchlistInstrument.created_at, WatchlistInstrument.id)
    )
    selected_watchlist = _get_owned_watchlist(
        db, user.id, watchlist_id
    ) if watchlist_id is not None else _get_default_watchlist(db, user.id)
    statement = statement.where(
        WatchlistInstrument.watchlist_id == selected_watchlist.id
    )
    entries = db.scalars(statement).all()
    quotes_by_instrument: dict[UUID, MarketQuote] = {}
    cached_quotes: list[MarketQuote] = []
    exclusive_source = _exclusive_selected_source(db, user.id)
    source_filter = (
        list(_stored_source_names(exclusive_source))
        if exclusive_source is not None
        else None
    )
    if entries:
        quote_query = select(MarketQuote).where(
            MarketQuote.instrument_id.in_(
                [entry.instrument_id for entry in entries]
            )
        )
        if source_filter is not None:
            quote_query = quote_query.where(MarketQuote.source.in_(source_filter))
        cached_quotes = db.scalars(
            quote_query.order_by(MarketQuote.retrieved_at.desc(), MarketQuote.source)
        ).all()
        for quote in cached_quotes:
            quotes_by_instrument.setdefault(quote.instrument_id, quote)

    now = datetime.now(timezone.utc)
    result = []
    for entry in entries:
        instrument = entry.instrument
        candidates = [
            cached for cached in cached_quotes if cached.instrument_id == instrument.id
        ]
        # Same selection path as portfolio valuation, including its labelled delayed pick, so
        # the two never show different prices for one instrument.
        quote, _, _ = select_usable_quote(
            db, instrument, candidates, now, allow_delayed=True
        )
        if quote is None:
            quote = quotes_by_instrument.get(instrument.id)
        bar_query = select(MarketBar).where(
            MarketBar.instrument_id == instrument.id,
            MarketBar.interval == "1d",
            MarketBar.is_synthetic.is_(instrument.is_synthetic),
        )
        if source_filter is not None:
            bar_query = bar_query.where(MarketBar.source.in_(source_filter))
        daily_bars = db.scalars(
            bar_query.order_by(MarketBar.timestamp.desc(), MarketBar.retrieved_at.desc())
            .limit(30)
        ).all()
        distinct_bars: list[MarketBar] = []
        seen_timestamps: set[datetime] = set()
        for bar in daily_bars:
            if bar.timestamp in seen_timestamps:
                continue
            seen_timestamps.add(bar.timestamp)
            distinct_bars.append(bar)
        zone = ZoneInfo(instrument.timezone)

        def bar_for_date(session_date: date) -> MarketBar | None:
            return next(
                (
                    bar for bar in distinct_bars
                    if _utc(bar.timestamp).astimezone(zone).date() == session_date
                    and is_official_session_close(bar, instrument, session_date)
                ),
                None,
            )

        market_state = _market_session_state(instrument, now)
        expected_closed_date = (
            _expected_market_session_date(instrument, now)
            if market_state == "closed" else None
        )
        quote_timestamp = _utc(quote.timestamp) if quote is not None else None
        is_current_session = (
            quote_timestamp is not None
            and market_state == "open"
            and _is_current_market_session(instrument, quote_timestamp, now)
        )
        quote_last_completed = (
            venue_last_completed_session(db, instrument, quote.source)
            if quote is not None
            else None
        )
        quote_usable = False
        quote_reason: str | None = None
        quote_evidence: dict[str, Any] = {}
        if quote is not None:
            quote_usable, quote_reason, quote_evidence = classify_quote(
                quote,
                instrument,
                None,
                now,
                last_completed_session=quote_last_completed,
            )
        quote_status = quote_evidence.get("quote_freshness_status")
        quote_local = quote_timestamp.astimezone(zone) if quote_timestamp is not None else None
        local_now = now.astimezone(zone)
        close_pending = bool(
            market_state == "closed"
            and expected_closed_date == local_now.date()
            and quote_local is not None
            and quote_local.date() == expected_closed_date
            and quote_local.time() < datetime_time(15, 30)
            and quote is not None
            and not quote.is_synthetic
        )
        if close_pending:
            quote_status = "delayed"
        usable_live_quote = bool(
            is_current_session
            and quote_usable
            and quote_status in USABLE_FRESHNESS_STATUSES
        )
        quote_bar_source = (
            QUOTE_SOURCE_BAR_SOURCE.get(quote.source, quote.source)
            if quote is not None
            else None
        )

        def previous_session_bar(bar_source: str, session_date: date) -> PriorCloseValue | None:
            previous_bar = db.scalars(
                select(MarketBar)
                .where(
                    MarketBar.instrument_id == instrument.id,
                    MarketBar.interval == "1d",
                    MarketBar.source == bar_source,
                    MarketBar.is_synthetic.is_(instrument.is_synthetic),
                    MarketBar.timestamp < datetime.combine(
                        session_date, datetime_time.min, tzinfo=zone
                    ).astimezone(timezone.utc),
                )
                .order_by(MarketBar.timestamp.desc(), MarketBar.retrieved_at.desc())
                .limit(1)
            ).first()
            return _prior_close_value(previous_bar, instrument.timezone)

        current_price: Decimal | None = None
        price_date: date | None = None
        close_basis_bar: MarketBar | None = None
        change_basis_source: str | None = None
        if usable_live_quote and quote is not None and quote_timestamp is not None:
            current_price = quote.close
            price_date = quote_timestamp.astimezone(zone).date()
            change_basis_source = quote_bar_source
        elif market_state == "closed":
            expected_date = expected_closed_date or _expected_market_session_date(instrument, now)
            close_basis_bar = bar_for_date(expected_date)
            if close_basis_bar is not None:
                current_price = close_basis_bar.close
                price_date = expected_date
                change_basis_source = close_basis_bar.source
        if (
            current_price is None
            and quote is not None
            and quote_timestamp is not None
            and (quote_status in USABLE_FRESHNESS_STATUSES or close_pending)
        ):
            # Keep the last intraday observation visible while the official close is pending.
            current_price = quote.close
            price_date = quote_timestamp.astimezone(zone).date()
            change_basis_source = quote_bar_source

        absolute_change = percent_change = None
        change_basis = None
        change_reason = None
        if current_price is not None and price_date is not None and change_basis_source is not None:
            previous_close = previous_session_bar(change_basis_source, price_date)
            (
                absolute_change,
                percent_change,
                change_basis,
                change_reason,
            ) = _daily_close_change(
                db,
                user.id,
                instrument,
                current_price,
                price_date,
                previous_close,
                basis=(
                    "live" if usable_live_quote
                    else "intraday (close pending)" if close_pending
                    else "at close"
                ),
            )
        else:
            change_reason = (
                "no usable price for the change "
                f"(quote status: {quote_status or 'unavailable'})"
            )
        quote_response = None
        if usable_live_quote and quote is not None:
            retrieved_at = _utc(quote.retrieved_at)
            quote_timestamp = _utc(quote.timestamp)
            quote_response = WatchlistQuoteResponse(
                source=quote.source,
                retrieved_at=retrieved_at,
                freshness=(
                    "fresh" if quote_reason is None else "stale"
                ),
                freshness_status=quote_status,
                is_current_session=is_current_session,
                is_synthetic=quote.is_synthetic,
                is_verified=any(
                    mapping.provider == (
                        "dhan"
                        if quote.source == "dhan_ws"
                        else "angel_one"
                        if quote.source == "angel_one_ws"
                        else quote.source
                    ) and mapping.is_verified
                    for mapping in instrument.provider_identifiers
                ),
                market_timestamp=quote_timestamp,
                market_age_seconds=max(0.0, quote_evidence["quote_timestamp_age_seconds"]),
                data_type=quote_evidence["quote_data_type"],
                close=quote.close,
                absolute_change=absolute_change,
                percent_change=percent_change,
                change_basis=change_basis,
                change_reason=change_reason,
                price_source="ltp",
                as_of=quote_timestamp,
                session_state=market_state,
            )
        elif close_basis_bar is not None:
            latest_bar = close_basis_bar
            session_date = _daily_session_date(latest_bar.timestamp)
            closing_time = datetime_time(15, 30) if instrument.country.upper() == "IN" else datetime_time(16, 0)
            quote_timestamp = datetime.combine(
                session_date, closing_time, tzinfo=zone
            ).astimezone(timezone.utc)
            if venue_session(instrument, now) is None:
                freshness = _freshness(
                    db,
                    instrument.id,
                    "1d",
                    source=latest_bar.source,
                    now=now,
                )
                bar_freshness = "fresh" if freshness.status == "fresh" else "stale"
                bar_status = (
                    freshness.status
                    if freshness.status != "never_fetched"
                    else "unavailable"
                )
            else:
                bar_status, _bar_reason = classify_closed_session_price(
                    now=now,
                    price_session_date=_daily_session_date(latest_bar.timestamp),
                    last_completed_session=venue_last_completed_session(
                        db, instrument, latest_bar.source
                    ),
                )
                bar_freshness = "fresh" if bar_status == "session_close" else "stale"
            quote_response = WatchlistQuoteResponse(
                source=latest_bar.source,
                retrieved_at=_utc(latest_bar.retrieved_at),
                freshness=bar_freshness,
                freshness_status=bar_status,
                is_current_session=False,
                is_synthetic=latest_bar.is_synthetic,
                is_verified=any(
                    mapping.provider == latest_bar.source and mapping.is_verified
                    for mapping in instrument.provider_identifiers
                ),
                market_timestamp=quote_timestamp,
                market_age_seconds=max(
                    0.0, (now - quote_timestamp).total_seconds()
                ),
                data_type="daily_close",
                close=latest_bar.close,
                absolute_change=absolute_change,
                percent_change=percent_change,
                change_basis=change_basis,
                change_reason=change_reason,
                price_source="close",
                as_of=quote_timestamp,
                session_state="closed",
            )
        elif quote is not None:
            retrieved_at = _utc(quote.retrieved_at)
            quote_timestamp = _utc(quote.timestamp)
            quote_response = WatchlistQuoteResponse(
                source=quote.source,
                retrieved_at=retrieved_at,
                freshness="fresh" if quote_reason is None else "stale",
                freshness_status=quote_status,
                is_current_session=False,
                is_synthetic=quote.is_synthetic,
                is_verified=any(
                    mapping.provider == (
                        "dhan"
                        if quote.source == "dhan_ws"
                        else "angel_one"
                        if quote.source == "angel_one_ws"
                        else quote.source
                    ) and mapping.is_verified
                    for mapping in instrument.provider_identifiers
                ),
                market_timestamp=quote_timestamp,
                market_age_seconds=max(
                    0.0, quote_evidence["quote_timestamp_age_seconds"]
                ),
                data_type=quote_evidence["quote_data_type"],
                close=quote.close,
                absolute_change=absolute_change,
                percent_change=percent_change,
                change_basis=change_basis,
                change_reason=change_reason,
                price_source="ltp",
                as_of=quote_timestamp,
                session_state=market_state,
                close_pending=close_pending,
            )
        result.append(
            WatchlistEntryResponse(
                instrument_id=instrument.id,
                symbol=instrument.symbol,
                display_name=instrument.display_name,
                asset_class=instrument.asset_class,
                venue=instrument.venue,
                currency=instrument.currency,
                timezone=instrument.timezone,
                is_synthetic=instrument.is_synthetic,
                relink_required=instrument.relink_required,
                quote=quote_response,
            )
        )
    return result


@router.post("/instruments/cleanup-synthetic")
def cleanup_synthetic_instruments(
    provider: MarketDataProvider = Depends(get_market_data_provider),
    _: UserSession = Depends(require_csrf),
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
):
    owned_instrument_ids = set(db.scalars(
        select(PortfolioTransaction.instrument_id)
        .join(Portfolio, Portfolio.id == PortfolioTransaction.portfolio_id)
        .where(
            Portfolio.user_id == active_session.user_id,
            PortfolioTransaction.instrument_id.is_not(None),
        )
    ))
    owned_instrument_ids.update(db.scalars(
        select(WatchlistInstrument.instrument_id).where(
            WatchlistInstrument.user_id == active_session.user_id
        )
    ))
    if not owned_instrument_ids:
        return {
            "deleted_unlinked": 0,
            "marked_for_relink": 0,
            "deleted_ids": [],
            "relink_ids": [],
            "cleared_transaction_ids": {},
            "resolved_replacements": {},
            "resolution_failures": {},
            "message": "No owned synthetic demo instruments were found.",
        }
    synthetic_instruments = db.scalars(
        select(Instrument).where(
            Instrument.is_synthetic.is_(True),
            Instrument.symbol == "ALPHA",
            Instrument.venue.like("DEMO%"),
            Instrument.id.in_(owned_instrument_ids),
        )
    ).all()
    deleted = 0
    marked_for_relink = 0
    deleted_ids: list[str] = []
    relink_ids: list[str] = []
    cleared_transaction_ids: dict[str, list[str]] = {}
    resolved_replacements: dict[str, list[str]] = {}
    resolution_failures: dict[str, str] = {}
    for instrument in synthetic_instruments:
        linked_ids = db.scalars(
            select(PortfolioTransaction.id)
            .join(Portfolio, Portfolio.id == PortfolioTransaction.portfolio_id)
            .where(
                PortfolioTransaction.instrument_id == instrument.id,
                Portfolio.user_id == active_session.user_id,
            )
        ).all()
        other_owner_transaction = db.scalar(
            select(PortfolioTransaction.id)
            .join(Portfolio, Portfolio.id == PortfolioTransaction.portfolio_id)
            .where(
                PortfolioTransaction.instrument_id == instrument.id,
                Portfolio.user_id != active_session.user_id,
            )
            .limit(1)
        )
        other_owner_watchlist = db.scalar(
            select(WatchlistInstrument.id)
            .where(
                WatchlistInstrument.instrument_id == instrument.id,
                WatchlistInstrument.user_id != active_session.user_id,
            )
            .limit(1)
        )
        if other_owner_transaction is not None or other_owner_watchlist is not None:
            resolution_failures[str(instrument.id)] = "linked_to_another_user"
            continue
        if linked_ids:
            db.execute(
                PortfolioTransaction.__table__.update()
                .where(PortfolioTransaction.id.in_(linked_ids))
                .values(instrument_id=None)
            )
            instrument.relink_required = True
            marked_for_relink += 1
            relink_ids.append(str(instrument.id))
            cleared_transaction_ids[str(instrument.id)] = [
                str(transaction_id) for transaction_id in linked_ids
            ]
            for table_model in (
                MarketBar,
                MarketQuote,
                MarketDataSync,
                MarketDataSyncAttempt,
                InstrumentFundamental,
                InstrumentSnapshot,
                InstrumentProviderIdentifier,
            ):
                db.execute(delete(table_model).where(table_model.instrument_id == instrument.id))
            db.execute(
                delete(InstrumentSourceLink).where(
                    InstrumentSourceLink.instrument_id == instrument.id,
                    InstrumentSourceLink.user_id == active_session.user_id,
                )
            )
            owned_run_ids = select(InstrumentResearchRun.id).where(
                InstrumentResearchRun.instrument_id == instrument.id,
                InstrumentResearchRun.user_id == active_session.user_id,
            )
            db.execute(
                delete(InstrumentResearchBrief).where(
                    InstrumentResearchBrief.instrument_id == instrument.id,
                    InstrumentResearchBrief.run_id.in_(owned_run_ids),
                )
            )
            db.execute(
                delete(InstrumentResearchRun).where(
                    InstrumentResearchRun.instrument_id == instrument.id,
                    InstrumentResearchRun.user_id == active_session.user_id,
                )
            )
            db.execute(
                delete(ResearchNote).where(
                    ResearchNote.instrument_id == instrument.id,
                    ResearchNote.user_id == active_session.user_id,
                )
            )
            db.execute(
                delete(ResearchSource).where(
                    ResearchSource.instrument_id == instrument.id,
                    ResearchSource.user_id == active_session.user_id,
                )
            )
            db.execute(
                delete(WatchlistInstrument).where(
                    WatchlistInstrument.instrument_id == instrument.id,
                    WatchlistInstrument.user_id == active_session.user_id,
                )
            )
            replacements = []
            try:
                candidates = provider.search_instruments(instrument.symbol, 50)
            except MarketDataProviderError as error:
                candidates = []
                resolution_failures[str(instrument.id)] = error.code
            except (TimeoutError, ValueError):
                candidates = []
                resolution_failures[str(instrument.id)] = "provider_unavailable"
            for candidate in candidates:
                if candidate.is_synthetic or candidate.symbol.casefold() != instrument.symbol.casefold():
                    continue
                replacement = _upsert_provider_instrument(db, candidate, datetime.now(timezone.utc))
                replacements.append(str(replacement.id))
            if replacements:
                resolved_replacements[str(instrument.id)] = replacements
        else:
            any_transaction = db.scalar(
                select(PortfolioTransaction.id)
                .where(PortfolioTransaction.instrument_id == instrument.id)
                .limit(1)
            )
            if any_transaction is not None:
                resolution_failures[str(instrument.id)] = "linked_to_another_user"
                continue
            other_owner_research = any(
                db.scalar(
                    select(model.id)
                    .where(
                        model.instrument_id == instrument.id,
                        model.user_id != active_session.user_id,
                    )
                    .limit(1)
                )
                is not None
                for model in (
                    ResearchSource,
                    ResearchNote,
                    InstrumentResearchRun,
                    InstrumentSourceLink,
                )
            )
            other_owner_brief = db.scalar(
                select(InstrumentResearchBrief.id)
                .join(
                    InstrumentResearchRun,
                    InstrumentResearchRun.id == InstrumentResearchBrief.run_id,
                )
                .where(
                    InstrumentResearchBrief.instrument_id == instrument.id,
                    InstrumentResearchRun.user_id != active_session.user_id,
                )
                .limit(1)
            )
            if other_owner_research or other_owner_brief is not None:
                resolution_failures[str(instrument.id)] = "linked_to_another_user"
                continue
            for table_model in (
                MarketBar,
                MarketQuote,
                MarketDataSync,
                MarketDataSyncAttempt,
                InstrumentFundamental,
                InstrumentSnapshot,
                InstrumentProviderIdentifier,
                InstrumentSourceLink,
                InstrumentResearchBrief,
                InstrumentResearchRun,
                ResearchNote,
                ResearchSource,
                WatchlistInstrument,
            ):
                db.execute(delete(table_model).where(table_model.instrument_id == instrument.id))
            db.delete(instrument)
            deleted += 1
            deleted_ids.append(str(instrument.id))
    db.commit()
    return {
        "deleted_unlinked": deleted,
        "marked_for_relink": marked_for_relink,
        "deleted_ids": deleted_ids,
        "relink_ids": relink_ids,
        "cleared_transaction_ids": cleared_transaction_ids,
        "resolved_replacements": resolved_replacements,
        "resolution_failures": resolution_failures,
        "message": "Linked ALPHA instruments were retained, unlinked from transactions, and marked for relinking.",
    }


def _user_market_data_instrument_ids(db: Session, user_id: UUID) -> set[UUID]:
    instrument_ids = set(db.scalars(
        select(WatchlistInstrument.instrument_id).where(
            WatchlistInstrument.user_id == user_id
        )
    ))
    portfolios = list(db.scalars(select(Portfolio).where(Portfolio.user_id == user_id)))
    from app.api.portfolio_transactions import calculate_portfolio_ledger

    for portfolio in portfolios:
        ledger = calculate_portfolio_ledger(db, user_id, portfolio.id)
        open_symbols = {
            symbol
            for symbol, position in ledger.positions.items()
            if position.quantity > 0
        }
        if not open_symbols:
            continue
        rows = db.execute(
            select(PortfolioTransaction.symbol, PortfolioTransaction.instrument_id)
            .where(
                PortfolioTransaction.portfolio_id == portfolio.id,
                PortfolioTransaction.instrument_id.is_not(None),
                PortfolioTransaction.transaction_type.in_(("buy", "sell")),
            )
            .order_by(
                PortfolioTransaction.occurred_at.desc(),
                PortfolioTransaction.created_at.desc(),
                PortfolioTransaction.id.desc(),
            )
        ).all()
        linked: dict[str, UUID] = {}
        for symbol, instrument_id in rows:
            if symbol in open_symbols and symbol not in linked:
                linked[symbol] = instrument_id
        instrument_ids.update(linked.values())
    broker_rows = list(db.scalars(
        select(BrokerMirror).where(
            BrokerMirror.user_id == user_id,
            BrokerMirror.quantity != 0,
            (
                (BrokerMirror.kind == "holding")
                | (
                    (BrokerMirror.kind == "position")
                    & (
                        BrokerMirror.position_type.is_(None)
                        | (BrokerMirror.position_type != "CLOSED")
                    )
                )
            ),
        )
    ))
    for row in broker_rows:
        if not row.security_id:
            continue
        mappings = db.scalars(
            select(InstrumentProviderIdentifier).where(
                InstrumentProviderIdentifier.provider == row.broker,
                InstrumentProviderIdentifier.is_verified.is_(True),
                (
                    InstrumentProviderIdentifier.provider_instrument_id
                    == row.security_id
                )
                | InstrumentProviderIdentifier.provider_instrument_id.like(
                    f"{row.security_id}|%"
                ),
            )
        )
        for mapping in mappings:
            instrument = db.get(Instrument, mapping.instrument_id)
            if (
                instrument is not None
                and instrument.symbol.strip().upper().removesuffix("-EQ")
                == row.symbol.strip().upper().removesuffix("-EQ")
                and mapping.provider_symbol.strip().upper().removesuffix("-EQ")
                == row.symbol.strip().upper().removesuffix("-EQ")
            ):
                instrument_ids.add(instrument.id)
    return instrument_ids


@router.post("/purge-synthetic")
def purge_synthetic_market_data(
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(MarketBar.instrument_id, func.count(MarketBar.id))
        .where(MarketBar.is_synthetic.is_(True))
        .group_by(MarketBar.instrument_id)
    ).all()
    quote_rows = db.execute(
        select(MarketQuote.instrument_id, func.count(MarketQuote.id))
        .where(MarketQuote.is_synthetic.is_(True))
        .group_by(MarketQuote.instrument_id)
    ).all()
    counts = {
        instrument_id: {"bars_deleted": count, "quotes_deleted": 0}
        for instrument_id, count in rows
    }
    for instrument_id, count in quote_rows:
        counts.setdefault(instrument_id, {"bars_deleted": 0, "quotes_deleted": 0})
        counts[instrument_id]["quotes_deleted"] = count
    db.execute(delete(MarketBar).where(MarketBar.is_synthetic.is_(True)))
    db.execute(delete(MarketQuote).where(MarketQuote.is_synthetic.is_(True)))
    db.commit()
    return {
        "deleted_by_instrument": [
            {
                "instrument_id": str(instrument_id),
                **values,
            }
            for instrument_id, values in counts.items()
        ],
        "bars_deleted": sum(item["bars_deleted"] for item in counts.values()),
        "quotes_deleted": sum(item["quotes_deleted"] for item in counts.values()),
    }


@router.get("/syncs")
def get_market_data_syncs(
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
):
    instrument_ids = _user_market_data_instrument_ids(db, active_session.user_id)
    if not instrument_ids:
        return {"attempts": []}
    attempts = db.execute(
        select(MarketDataSyncAttempt, Instrument.symbol)
        .join(Instrument, Instrument.id == MarketDataSyncAttempt.instrument_id)
        .where(MarketDataSyncAttempt.instrument_id.in_(instrument_ids))
        .order_by(MarketDataSyncAttempt.attempted_at.desc())
        .limit(20)
    ).all()
    return {
        "attempts": [
            {
                "instrument_id": attempt.instrument_id,
                "symbol": symbol,
                "provider": attempt.provider,
                "interval": attempt.interval,
                "requested_start": _utc(attempt.requested_start),
                "requested_end": _utc(attempt.requested_end),
                "requested_limit": attempt.requested_limit,
                "response_status": attempt.response_status,
                "rows_returned": attempt.rows_returned,
                "rows_written": attempt.rows_written,
                "outcome": attempt.outcome,
                "reason": attempt.reason,
                "attempted_at": _utc(attempt.attempted_at),
            }
            for attempt, symbol in attempts
        ]
    }


@router.get("/coverage")
def get_market_data_coverage(
    source: str | None = Query(default=None, max_length=32),
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
):
    if source is not None and source not in MARKET_DATA_FALLBACK_PRIORITY:
        raise HTTPException(status_code=422, detail="unsupported_market_data_source")
    selected_source = source or _selected_market_data_source(
        db,
        active_session.user_id,
        _available_market_data_sources(db, active_session.user_id),
    )
    instrument_ids = _user_market_data_instrument_ids(db, active_session.user_id)
    if not instrument_ids:
        return {"instruments": []}
    instruments = db.scalars(
        select(Instrument)
        .where(Instrument.id.in_(instrument_ids))
        .order_by(Instrument.symbol, Instrument.venue)
    ).all()
    result = []
    coverage_now = datetime.now(timezone.utc)
    for instrument in instruments:
        bars = (0, None, None)
        sync = None
        if selected_source is not None:
            bars = db.execute(
                select(func.count(MarketBar.id), func.min(MarketBar.timestamp), func.max(MarketBar.timestamp))
                .where(
                    MarketBar.instrument_id == instrument.id,
                    MarketBar.interval == "1d",
                    MarketBar.source == selected_source,
                    MarketBar.is_synthetic.is_(False),
                )
            ).one()
            sync = db.scalar(
                select(MarketDataSync)
                .where(
                    MarketDataSync.instrument_id == instrument.id,
                    MarketDataSync.interval == "1d",
                    MarketDataSync.source == selected_source,
                )
                .order_by(MarketDataSync.attempted_at.desc())
                .limit(1)
            )
        if selected_source is None or bars[0] == 0:
            freshness_status = "unavailable"
        elif sync is None:
            freshness_status = "never-synced"
        elif sync.status != "success":
            freshness_status = "failed"
        elif bars[2] is None or not _is_current_market_session(
            instrument,
            _utc(bars[2]),
            coverage_now,
        ):
            freshness_status = "stale"
        else:
            freshness_status = "fresh"
        result.append({
            "instrument_id": instrument.id,
            "symbol": instrument.symbol,
            "display_name": instrument.display_name,
            "venue": instrument.venue,
            "source": selected_source if bars[0] else None,
            "bars_stored": bars[0],
            "oldest_bar": _utc(bars[1]) if bars[1] else None,
            "newest_bar": _utc(bars[2]) if bars[2] else None,
            "last_sync_status": sync.status if sync else None,
            "last_sync_provider": sync.source if sync else None,
            "last_sync_reason": sync.safe_reason or sync.safe_error_code if sync else None,
            "freshness_status": freshness_status,
            "feed_gaps": [
                {
                    "started_at": _utc(gap.started_at),
                    "ended_at": _utc(gap.ended_at) if gap.ended_at else None,
                    "reason": gap.reason,
                    "backfilled": gap.backfilled_at is not None,
                }
                for gap in db.scalars(
                    select(MarketDataGap)
                    .where(MarketDataGap.instrument_id == instrument.id)
                    .order_by(MarketDataGap.started_at.desc())
                    .limit(20)
                ).all()
            ],
        })
    return {"instruments": result}


def _get_default_watchlist(db: Session, user_id: UUID) -> Watchlist:
    watchlist = db.scalar(
        select(Watchlist)
        .where(Watchlist.user_id == user_id)
        .order_by(Watchlist.created_at, Watchlist.id)
        .limit(1)
    )
    if watchlist is None:
        watchlist = Watchlist(
            user_id=user_id,
            name="Default",
            created_at=datetime.now(timezone.utc),
        )
        db.add(watchlist)
        db.commit()
        db.refresh(watchlist)
    return watchlist


def _get_owned_watchlist(db: Session, user_id: UUID, watchlist_id: UUID) -> Watchlist:
    watchlist = db.scalar(
        select(Watchlist).where(
            Watchlist.id == watchlist_id,
            Watchlist.user_id == user_id,
        )
    )
    if watchlist is None:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return watchlist


@router.get("/watchlists", response_model=list[WatchlistResponse])
def list_watchlists(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _get_default_watchlist(db, user.id)
    watchlists = db.scalars(
        select(Watchlist)
        .where(Watchlist.user_id == user.id)
        .options(selectinload(Watchlist.entries))
        .order_by(Watchlist.created_at, Watchlist.id)
    ).all()
    return [
        WatchlistResponse(
            id=watchlist.id,
            name=watchlist.name,
            instrument_count=len(watchlist.entries),
            created_at=watchlist.created_at,
        )
        for watchlist in watchlists
    ]


@router.post("/watchlists", response_model=WatchlistResponse, status_code=201)
def create_watchlist(
    payload: WatchlistRequest,
    user: User = Depends(get_current_user),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Watchlist name cannot be blank")
    existing = db.scalar(
        select(Watchlist.id).where(
            Watchlist.user_id == user.id,
            func.lower(Watchlist.name) == name.casefold(),
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="A watchlist with that name already exists")
    watchlist = Watchlist(
        user_id=user.id,
        name=name,
        created_at=datetime.now(timezone.utc),
    )
    db.add(watchlist)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="A watchlist with that name already exists"
        ) from error
    db.refresh(watchlist)
    return WatchlistResponse(
        id=watchlist.id,
        name=watchlist.name,
        instrument_count=0,
        created_at=watchlist.created_at,
    )


@router.patch("/watchlists/{watchlist_id}", response_model=WatchlistResponse)
def rename_watchlist(
    watchlist_id: UUID,
    payload: WatchlistRequest,
    user: User = Depends(get_current_user),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    watchlist = _get_owned_watchlist(db, user.id, watchlist_id)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Watchlist name cannot be blank")
    existing = db.scalar(
        select(Watchlist.id).where(
            Watchlist.user_id == user.id,
            Watchlist.id != watchlist.id,
            func.lower(Watchlist.name) == name.casefold(),
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="A watchlist with that name already exists")
    watchlist.name = name
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="A watchlist with that name already exists"
        ) from error
    return WatchlistResponse(
        id=watchlist.id,
        name=watchlist.name,
        instrument_count=len(watchlist.entries),
        created_at=watchlist.created_at,
    )


@router.delete("/watchlists/{watchlist_id}", status_code=204)
def delete_watchlist(
    watchlist_id: UUID,
    user: User = Depends(get_current_user),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    watchlist = _get_owned_watchlist(db, user.id, watchlist_id)
    db.delete(watchlist)
    db.commit()


@router.post(
    "/watchlists/{watchlist_id}/instruments/{instrument_id}", status_code=204
)
def add_instrument_to_watchlist(
    watchlist_id: UUID,
    instrument_id: UUID,
    user: User = Depends(get_current_user),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    watchlist = _get_owned_watchlist(db, user.id, watchlist_id)
    _get_instrument(db, instrument_id)
    existing = db.scalar(
        select(WatchlistInstrument.id).where(
            WatchlistInstrument.watchlist_id == watchlist.id,
            WatchlistInstrument.instrument_id == instrument_id,
        )
    )
    if existing is None:
        db.add(
            WatchlistInstrument(
                user_id=user.id,
                watchlist_id=watchlist.id,
                instrument_id=instrument_id,
                created_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
    return None


@router.delete(
    "/watchlists/{watchlist_id}/instruments/{instrument_id}", status_code=204
)
def remove_instrument_from_watchlist(
    watchlist_id: UUID,
    instrument_id: UUID,
    user: User = Depends(get_current_user),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    watchlist = _get_owned_watchlist(db, user.id, watchlist_id)
    entry = db.scalar(
        select(WatchlistInstrument).where(
            WatchlistInstrument.watchlist_id == watchlist.id,
            WatchlistInstrument.instrument_id == instrument_id,
        )
    )
    if entry is not None:
        db.delete(entry)
        db.commit()
    return None


@router.post("/watchlist/{instrument_id}", status_code=204)
def add_watchlist_instrument(
    instrument_id: UUID,
    user: User = Depends(get_current_user),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    _get_instrument(db, instrument_id)
    watchlist = _get_default_watchlist(db, user.id)
    existing = db.scalar(
        select(WatchlistInstrument).where(
            WatchlistInstrument.watchlist_id == watchlist.id,
            WatchlistInstrument.instrument_id == instrument_id,
        )
    )
    if existing is None:
        db.add(
            WatchlistInstrument(
                user_id=user.id,
                watchlist_id=watchlist.id,
                instrument_id=instrument_id,
                created_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
    return None


@router.delete("/watchlist/{instrument_id}", status_code=204)
def remove_watchlist_instrument(
    instrument_id: UUID,
    user: User = Depends(get_current_user),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    watchlist = _get_default_watchlist(db, user.id)
    item = db.scalar(
        select(WatchlistInstrument).where(
            WatchlistInstrument.watchlist_id == watchlist.id,
            WatchlistInstrument.instrument_id == instrument_id,
        )
    )
    if item is not None:
        db.delete(item)
        db.commit()
    return None


def _dhan_snapshot_quote(
    db: Session,
    instrument: Instrument,
    user: User,
    *,
    refresh: bool,
    now: datetime,
) -> tuple[QuoteResponse | None, tuple[MarketQuote, bool] | None]:
    if instrument.currency.upper() != "INR" or instrument.is_synthetic:
        return None, None
    live_cache = db.scalar(
        select(MarketQuote).where(
            MarketQuote.instrument_id == instrument.id,
            MarketQuote.source == "dhan_ws",
        )
    )
    live_mapping = next(
        (
            item for item in instrument.provider_identifiers
            if item.provider == "dhan" and item.is_verified
        ),
        None,
    )
    stale_live_quote = (
        (live_cache, live_mapping is not None)
        if live_cache is not None and not live_cache.is_synthetic
        else None
    )
    if live_cache is not None and live_mapping is not None and not refresh:
        cache_age = (now - _utc(live_cache.retrieved_at)).total_seconds()
        price_age = (now - _utc(live_cache.timestamp)).total_seconds()
        if (
            0 <= cache_age <= settings.market_data_quote_freshness_seconds
            and 0 <= price_age <= settings.market_data_quote_freshness_seconds
        ):
            response = _quote_response(
                instrument,
                live_cache,
                freshness="fresh",
                freshness_message=(
                    "Most recent Dhan WebSocket tick is cached; persistent feed status "
                    "is only available while the stream is connected."
                ),
                is_cached=True,
                is_verified=True,
                provider_request_status="not_attempted",
                last_completed_session=venue_last_completed_session(db, instrument, "dhan"),
            )
            return (
                response.model_copy(update={
                    "delivery_mode": "websocket_tick",
                    "stream_status": "stale",
                    "provider_connection_status": "disconnected",
                    "feed_active": False,
                }),
                stale_live_quote,
            )
    credential = db.scalar(
        select(BrokerCredential).where(
            BrokerCredential.user_id == user.id,
            BrokerCredential.broker == "dhan",
        )
    )
    adapter = DhanAdapter()
    if credential is None:
        return None, stale_live_quote
    cached_quote = db.scalar(
        select(MarketQuote).where(
            MarketQuote.instrument_id == instrument.id,
            MarketQuote.source == adapter.slug,
        )
    )
    stale_quote = stale_live_quote or (
        (cached_quote, False)
        if cached_quote is not None and not cached_quote.is_synthetic
        else None
    )
    try:
        stored_mapping = next(
            (
                item
                for item in instrument.provider_identifiers
                if item.provider == adapter.slug and item.is_verified
            ),
            None,
        )
        stored_exchange_segment = (
            "NSE_EQ"
            if instrument.venue.upper() in {"NSE", "XNSE", "NSI", "NSE_EQ"}
            else "BSE_EQ"
            if instrument.venue.upper() in {"BSE", "XBOM", "BOM", "BSE_EQ"}
            else None
        )
        if (
            stored_mapping is not None
            and stored_mapping.provider_instrument_id.isdigit()
            and stored_exchange_segment is not None
        ):
            security_id, exchange_segment = (
                stored_mapping.provider_instrument_id,
                stored_exchange_segment,
            )
        else:
            security_id, exchange_segment = adapter.find_verified_equity_mapping(
                instrument.symbol, instrument.venue
            ) or (None, None)
        if security_id is None or exchange_segment is None:
            return None, stale_quote
        provider_id_variants = dhan_provider_id_variants(security_id, exchange_segment)
        mapping_owner = db.scalar(
            select(InstrumentProviderIdentifier.instrument_id).where(
                InstrumentProviderIdentifier.provider == adapter.slug,
                InstrumentProviderIdentifier.provider_instrument_id.in_(provider_id_variants),
                InstrumentProviderIdentifier.instrument_id != instrument.id,
            )
        )
        if mapping_owner is not None:
            return None, stale_quote
        mapping = next(
            (
                item
                for item in instrument.provider_identifiers
                if item.provider == adapter.slug
            ),
            None,
        )
        if mapping is not None and mapping.provider_instrument_id not in provider_id_variants:
            return None, stale_quote
        if mapping is None:
            mapping = InstrumentProviderIdentifier(
                instrument_id=instrument.id,
                provider=adapter.slug,
                provider_instrument_id=dhan_provider_instrument_id(security_id, exchange_segment),
                provider_symbol=instrument.symbol,
                is_verified=True,
                last_seen_at=now,
            )
            instrument.provider_identifiers.append(mapping)
            db.add(mapping)
        else:
            mapping.is_verified = True
            mapping.last_seen_at = now
        if cached_quote is not None and not cached_quote.is_synthetic:
            cache_age = (now - _utc(cached_quote.retrieved_at)).total_seconds()
            price_age = (now - _utc(cached_quote.timestamp)).total_seconds()
            if (
                not refresh
                and 0 <= cache_age <= settings.market_data_quote_freshness_seconds
                and 0 <= price_age <= settings.market_data_quote_freshness_seconds
            ):
                db.commit()
                return (
                    _quote_response(
                        instrument,
                        cached_quote,
                        freshness="fresh",
                        freshness_message="Cached Dhan REST market snapshot is within the configured freshness window.",
                        is_cached=True,
                        is_verified=True,
                        provider_request_status="not_attempted",
                        last_completed_session=venue_last_completed_session(db, instrument, "dhan"),
                    ),
                    stale_quote,
                )

        from app.api.brokers import _fresh_tokens

        tokens = _fresh_tokens(db, adapter, credential)
        bar = adapter.get_market_quote(
            tokens["access_token"], tokens, exchange_segment, security_id
        )
        retrieved_at = datetime.now(timezone.utc)
        if cached_quote is None:
            cached_quote = MarketQuote(
                instrument_id=instrument.id,
                source=adapter.slug,
            )
            db.add(cached_quote)
        cached_quote.timestamp = bar.timestamp
        cached_quote.open = bar.open
        cached_quote.high = bar.high
        cached_quote.low = bar.low
        cached_quote.close = bar.close
        cached_quote.volume = bar.volume
        cached_quote.retrieved_at = retrieved_at
        cached_quote.is_synthetic = False
        db.commit()
        db.refresh(cached_quote)
        is_stale = (
            retrieved_at - _utc(bar.timestamp)
        ).total_seconds() > settings.market_data_quote_freshness_seconds
        return (
            _quote_response(
                instrument,
                cached_quote,
                freshness="stale" if is_stale else "fresh",
                freshness_message=(
                    "Dhan returned a market snapshot older than the configured freshness window."
                    if is_stale
                    else "Quote retrieved from Dhan REST market quote; this is a snapshot, not a WebSocket tick."
                ),
                is_cached=False,
                is_verified=True,
                provider_request_status="succeeded",
                last_completed_session=venue_last_completed_session(db, instrument, "dhan"),
            ),
            stale_quote,
        )
    except BrokerReconnectRequired:
        credential.expires_at = now
        db.commit()
        return None, stale_quote
    except HTTPException:
        db.rollback()
        return None, stale_quote
    except (BrokerAdapterError, KeyError, ValueError, TimeoutError):
        db.rollback()
        return None, stale_quote


async def _stream_angel_one_quote(
    websocket: WebSocket,
    instrument_id: UUID,
    active_session: UserSession,
    db: Session,
) -> None:
    instrument = db.scalar(
        select(Instrument)
        .where(Instrument.id == instrument_id)
        .options(selectinload(Instrument.provider_identifiers))
    )
    if (
        instrument is None
        or instrument.currency.upper() != "INR"
        or instrument.asset_class != "equity"
        or instrument.is_synthetic
    ):
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=4404)
        return
    try:
        provider, _, _ = _market_data_credentials(
            db, active_session.user_id, "angel_one"
        )
        if provider is None:
            raise MarketDataProviderError("provider_unavailable")
        candidate, mapping = _resolve_provider_candidate(db, instrument, provider)
        if not mapping.is_verified:
            raise MarketDataProviderError("unverified_instrument_mapping")
        db.commit()
    except HTTPException as error:
        db.rollback()
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=4401 if error.status_code == 401 else 4404)
        return
    except (MarketDataProviderError, TimeoutError, ValueError):
        db.rollback()
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=4404)
        return

    async def send_status(
        status: str,
        message: str | None = None,
        last_snapshot_at: datetime | None = None,
    ) -> None:
        await websocket.send_json({
            "type": "status",
            "status": status,
            "message": message,
            "last_snapshot_at": (
                _utc(last_snapshot_at).isoformat()
                if last_snapshot_at is not None
                else None
            ),
        })

    if _market_session_state(instrument) != "open":
        last_snapshot_at = db.scalar(
            select(func.max(MarketQuote.retrieved_at)).where(
                MarketQuote.instrument_id == instrument.id
            )
        )
        await send_status(
            "market_closed",
            "Market closed - live feed resumes at 09:15 IST",
            last_snapshot_at,
        )
        await websocket.close(code=1000, reason="Market closed")
        return

    stream_task = asyncio.current_task()

    async def monitor_client() -> None:
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            if stream_task is not None:
                stream_task.cancel()

    client_monitor = asyncio.create_task(monitor_client())
    retry_delay = 1
    has_connected = False
    try:
        while True:
            await send_status("connecting" if not has_connected else "reconnecting")
            try:
                async for bar in provider.stream_quote(candidate):
                    processed = await asyncio.to_thread(
                        _process_stream_tick,
                        str(instrument.id),
                        active_session.user_id,
                        bar,
                        quote_source="angel_one_ws",
                        freshness_message="Live Angel One WebSocket tick received.",
                    )
                    await websocket.send_json({
                        "type": "tick",
                        "quote": processed["quote"].model_dump(mode="json"),
                    })
                    has_connected = True
                    retry_delay = 1
            except InvalidStatus as error:
                if error.response.status_code == 401:
                    preference = _user_market_data_settings(db, active_session.user_id)
                    if preference is not None:
                        preference.angel_expires_at = datetime.now(timezone.utc)
                        preference.updated_at = datetime.now(timezone.utc)
                        db.commit()
                    try:
                        provider, _, _ = _market_data_credentials(
                            db, active_session.user_id, "angel_one"
                        )
                    except HTTPException:
                        await send_status("unavailable")
                        await websocket.close(code=4401)
                        return
                    if provider is None:
                        await send_status("unavailable")
                        await websocket.close(code=4401)
                        return
                    candidate, mapping = _resolve_provider_candidate(db, instrument, provider)
                    if not mapping.is_verified:
                        await send_status("unavailable")
                        await websocket.close(code=4404)
                        return
                elif error.response.status_code == 403:
                    await send_status("unavailable")
                    reason = "Angel One quote request forbidden"
                    logger.warning(
                        "ws_close code=4403 site=angel_one_quote_forbidden reason=%s",
                        reason,
                    )
                    await websocket.close(code=4403, reason=reason)
                    return
                else:
                    await send_status("reconnecting")
                    await asyncio.sleep(retry_delay)
                    retry_delay = min(retry_delay * 2, 30)
            except MarketDataProviderError as error:
                if error.status_code == 401 or error.code == "provider_authentication_failed":
                    preference = _user_market_data_settings(db, active_session.user_id)
                    if preference is not None:
                        preference.angel_expires_at = datetime.now(timezone.utc)
                        preference.updated_at = datetime.now(timezone.utc)
                        db.commit()
                    try:
                        provider, _, _ = _market_data_credentials(
                            db, active_session.user_id, "angel_one"
                        )
                    except HTTPException:
                        await send_status("unavailable")
                        await websocket.close(code=4401)
                        return
                    if provider is None:
                        await send_status("unavailable")
                        await websocket.close(code=4401)
                        return
                else:
                    await send_status("unavailable")
                    await websocket.close(code=1011)
                    return
            except (OSError, TimeoutError, WebSocketException):
                await send_status("reconnecting")
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
            else:
                await send_status("reconnecting")
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 30)
    except WebSocketDisconnect:
        return
    except asyncio.CancelledError:
        return
    finally:
        client_monitor.cancel()
        try:
            await client_monitor
        except asyncio.CancelledError:
            pass


DEPTH_SUPPORTED_SEGMENTS = {"NSE_EQ"}
DEPTH_NO_DATA_AFTER_SECONDS = 20.0
DEPTH_POLL_SECONDS = 5.0
DEPTH_MAX_RECONNECT_ATTEMPTS = 6
_NSE_VENUES = {"NSE", "XNSE", "NSI", "NSE_EQ"}


def resolve_dhan_depth_target(instrument: Any) -> tuple[tuple[str, str] | None, str, str]:
    """Return ``((segment, security_id), "", "")`` or ``(None, reason_code, message)``.

    Verification is never bypassed: only a stored ``is_verified`` Dhan mapping is used.
    The canonical stored id is ``SECURITY_ID|SEGMENT``; legacy rows hold the bare security id.
    Both forms are accepted, but a segment that contradicts the instrument's venue is rejected.
    """
    if (
        (instrument.country or "").upper() != "IN"
        or (instrument.currency or "").upper() != "INR"
        or instrument.asset_class != "equity"
        or instrument.is_synthetic
    ):
        return None, "unsupported_instrument", (
            "Dhan 20-level market depth is available only for NSE equity instruments."
        )
    if (instrument.venue or "").upper() not in _NSE_VENUES:
        return None, "unsupported_venue", (
            f"Dhan 20-level market depth is available only for NSE equity; this instrument trades on {instrument.venue}."
        )
    segment = "NSE_EQ"
    mappings = [m for m in instrument.provider_identifiers if m.provider == "dhan"]
    verified = next((m for m in mappings if m.is_verified), None)
    if verified is None:
        return None, "mapping_unverified" if mappings else "mapping_missing", (
            "The stored Dhan instrument mapping is not verified yet."
            if mappings
            else "No Dhan instrument mapping is stored for this instrument. Load its quote or sync history with Dhan selected to create and verify one."
        )
    security_id, separator, mapped_segment = verified.provider_instrument_id.strip().partition("|")
    if not security_id.isdigit():
        return None, "mapping_malformed", (
            "The verified Dhan mapping does not contain a numeric security id, so depth cannot be subscribed."
        )
    if separator and mapped_segment != segment:
        return None, "mapping_segment_mismatch", (
            f"The verified Dhan mapping is for segment {mapped_segment}, which does not match this NSE equity instrument."
        )
    if segment not in DEPTH_SUPPORTED_SEGMENTS:  # defensive; keeps the support list authoritative
        return None, "unsupported_segment", "Dhan 20-level market depth does not support this segment."
    return (segment, security_id), "", ""


def clean_depth_levels(levels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Dhan always sends 20 slots; unused slots are zero price/quantity and are not real levels."""
    return [
        {**level, "price": str(level["price"])}
        for level in levels
        if level["quantity"] > 0 and level["price"] > 0
    ]


@router.websocket("/instruments/{instrument_id}/depth")
async def dhan_market_depth_stream(
    websocket: WebSocket,
    instrument_id: UUID,
    db: Session = Depends(get_db),
) -> None:
    await websocket.accept()
    allowed_origin = _websocket_origin_allowed("depth", websocket)
    if not allowed_origin:
        reason = "Depth WebSocket origin rejected"
        logger.warning(
            "ws_close code=4403 site=depth_origin_rejected reason=%s "
            "origin=%r configured_allowlist=%r",
            reason,
            websocket.headers.get("origin"),
            settings.allowed_origins,
        )
        await websocket.close(code=4403, reason=reason)
        return
    raw_token = websocket.cookies.get("session_token")
    active_session = (
        db.scalar(
            select(UserSession)
            .where(
                UserSession.token_hash == hash_token(raw_token),
                UserSession.revoked_at.is_(None),
            )
            .options(selectinload(UserSession.user))
        )
        if raw_token
        else None
    )
    expires_at = active_session.expires_at if active_session is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if active_session is None or expires_at <= datetime.now(timezone.utc):
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Sign in again to use market depth.",
        })
        await websocket.close(code=4401)
        return
    if (
        not active_session.user.email_verified
        or not active_session.user.two_factor_enabled
        or not active_session.two_factor_verified
    ):
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Verify this session before using broker market data.",
        })
        reason = "Depth session verification required"
        logger.warning(
            "ws_close code=4403 site=depth_session_verification_required reason=%s",
            reason,
        )
        await websocket.close(code=4403, reason=reason)
        return
    if _default_market_data_source(db, active_session.user_id) != "dhan":
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Select Dhan as the market-data source to use market depth.",
        })
        await websocket.close(code=4404)
        return
    instrument = db.scalar(
        select(Instrument)
        .where(Instrument.id == instrument_id)
        .options(selectinload(Instrument.provider_identifiers))
    )
    if instrument is None:
        await websocket.send_json({
            "type": "status",
            "status": "unsupported",
            "reason": "instrument_not_found",
            "message": "This instrument does not exist.",
        })
        await websocket.close(code=4404)
        return
    target, reason_code, reason_message = resolve_dhan_depth_target(instrument)
    if target is None:
        logger.info("dhan_depth_unsupported instrument_id=%s reason=%s", instrument.id, reason_code)
        await websocket.send_json({
            "type": "status",
            "status": "unsupported",
            "reason": reason_code,
            "message": reason_message,
        })
        await websocket.close(code=4404)
        return
    exchange_segment, security_id = target
    last_snapshot_at = dhan_live_feed_hub.last_depth_snapshot_at(instrument.id)

    async def send_status(
        status: str,
        message: str | None = None,
    ) -> None:
        await websocket.send_json({
            "type": "status",
            "status": status,
            "message": message,
            "feed_health": dhan_live_feed_hub.health("depth"),
            "last_snapshot_at": (
                _utc(last_snapshot_at).isoformat()
                if last_snapshot_at is not None
                else None
            ),
        })

    if _market_session_state(instrument) != "open":
        await send_status(
            "market_closed",
            "Market closed - live feed resumes at 09:15 IST",
        )
        await websocket.close(code=1000, reason="Market closed")
        return

    credential = db.scalar(
        select(BrokerCredential).where(
            BrokerCredential.user_id == active_session.user_id,
            BrokerCredential.broker == "dhan",
        )
    )
    if credential is None:
        await send_status("unavailable", "Connect Dhan to enable live market depth.")
        await websocket.close(code=4404)
        return
    adapter = DhanAdapter()
    try:
        tokens = await asyncio.to_thread(
            _fresh_dhan_tokens_worker, active_session.user_id, adapter
        )
    except HTTPException:
        await send_status("unavailable", "Reconnect Dhan to renew its market-data session.")
        await websocket.close(code=4401)
        return

    await send_status("connecting")
    group_id = str(uuid4())
    dhan_live_feed_hub._owner_ids["depth"] = active_session.user_id
    try:
        feed_queue = await dhan_live_feed_hub.join(
            "depth",
            group_id,
            {str(instrument.id): (exchange_segment, security_id)},
            tokens["access_token"],
            tokens,
        )
    except BrokerAdapterError as error:
        await send_status("unavailable", str(error))
        reason = "Depth Dhan subscription rejected"
        logger.warning(
            "ws_close code=4403 site=depth_dhan_subscription_rejected reason=%s error=%s",
            reason,
            str(error),
        )
        await websocket.close(code=4403, reason=reason)
        return
    stream_task = asyncio.current_task()

    async def monitor_client() -> None:
        try:
            while True:
                message = await websocket.receive_text()
                if message == "unsubscribe":
                    if stream_task is not None:
                        stream_task.cancel()
                    return
        except WebSocketDisconnect:
            if stream_task is not None:
                stream_task.cancel()

    # Setup reads are done: end the transaction so this long-lived socket does not hold a pooled
    # connection "idle in transaction" for the whole session.
    db.commit()
    client_monitor = asyncio.create_task(monitor_client())
    subscribed_at = time.monotonic()
    last_depth_monotonic: float | None = None
    announced: str | None = None  # last no_data/stale notice, so each is sent once per episode
    try:
        while True:
            try:
                event = await asyncio.wait_for(feed_queue.get(), timeout=DEPTH_POLL_SECONDS)
            except asyncio.TimeoutError:
                # Never leave the UI in an endless "connecting": say what is (not) arriving.
                if last_depth_monotonic is None:
                    if (
                        time.monotonic() - subscribed_at >= DEPTH_NO_DATA_AFTER_SECONDS
                        and announced != "no_data"
                    ):
                        announced = "no_data"
                        await send_status(
                            "no_data",
                            "Dhan accepted the connection but has sent no 20-level depth for this "
                            "instrument. Your Dhan account may lack the Full Market Depth "
                            "entitlement, or the instrument may not be eligible.",
                        )
                elif (
                    time.monotonic() - last_depth_monotonic
                    > settings.watchlist_feed_stale_after_seconds
                    and announced != "stale"
                ):
                    announced = "stale"
                    await send_status(
                        "stale",
                        "No depth update has arrived recently; the levels shown are the last received.",
                    )
                continue
            if event["type"] == "status":
                await send_status(event["status"])
                continue
            if event["type"] == "error":
                await send_status("failed", event["message"])
                reason = event["message"][:120]
                close_code = _dhan_feed_close_code(
                    event.get("status_code"), "depth_upstream_http_rejected"
                )
                logger.warning(
                    "ws_close code=%s site=depth_upstream_http_rejected reason=%s",
                    close_code,
                    reason,
                )
                await websocket.close(
                    code=close_code,
                    reason=reason,
                )
                return
            if event["type"] != "depth":
                continue
            depth = event["depth"]
            last_snapshot_at = datetime.now(timezone.utc)
            last_depth_monotonic = time.monotonic()
            announced = None
            await websocket.send_json({
                "type": "depth",
                "instrument_id": str(event["instrument_id"]),
                # Dhan's depth packet carries no exchange timestamp: this is the server receipt time.
                "timestamp": depth["timestamp"].isoformat(),
                "timestamp_basis": "server_received_at",
                "last_snapshot_at": last_snapshot_at.isoformat(),
                "bids": clean_depth_levels(depth["bids"]),
                "asks": clean_depth_levels(depth["asks"]),
            })
    except WebSocketDisconnect:
        return
    except asyncio.CancelledError:
        return
    except BrokerReconnectRequired:
        credential.expires_at = datetime.now(timezone.utc)
        db.commit()
        await send_status("failed", "Reconnect Dhan to renew its market-data session.")
        await websocket.close(code=4401)
    except InvalidStatus as error:
        await send_status(
            "failed",
            f"Dhan rejected the market-depth handshake (HTTP {error.response.status_code}).",
        )
        await websocket.close(code=1011)
    except (BrokerAdapterError, OSError, TimeoutError, WebSocketException) as error:
        logger.warning(
            "Dhan depth stream unavailable instrument_id=%s error_class=%s",
            instrument.id,
            type(error).__name__,
        )
        await send_status(
            "failed",
            f"Dhan market depth disconnected ({type(error).__name__}).",
        )
        await websocket.close(code=1011)
    finally:
        client_monitor.cancel()
        try:
            await client_monitor
        except asyncio.CancelledError:
            pass
        await dhan_live_feed_hub.leave("depth", group_id)


@router.websocket("/instruments/{instrument_id}/stream")
async def dhan_quote_stream(
    websocket: WebSocket,
    instrument_id: UUID,
    db: Session = Depends(get_db),
) -> None:
    await websocket.accept()
    allowed_origin = _websocket_origin_allowed("instrument_stream", websocket)
    if not allowed_origin:
        reason = "Instrument WebSocket origin rejected"
        logger.warning(
            "ws_close code=4403 site=instrument_stream_origin_rejected reason=%s",
            reason,
        )
        await websocket.close(code=4403, reason=reason)
        return
    raw_token = websocket.cookies.get("session_token")
    active_session = (
        db.scalar(
            select(UserSession)
            .where(
                UserSession.token_hash == hash_token(raw_token),
                UserSession.revoked_at.is_(None),
            )
            .options(selectinload(UserSession.user))
        )
        if raw_token
        else None
    )
    expires_at = active_session.expires_at if active_session is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if active_session is None or expires_at <= datetime.now(timezone.utc):
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=4401)
        return
    if (
        not active_session.user.email_verified
        or not active_session.user.two_factor_enabled
        or not active_session.two_factor_verified
    ):
        await websocket.send_json({"type": "status", "status": "unavailable"})
        reason = "Instrument stream session verification required"
        logger.warning(
            "ws_close code=4403 site=instrument_stream_session_verification_required reason=%s",
            reason,
        )
        await websocket.close(code=4403, reason=reason)
        return

    selected_source = _default_market_data_source(db, active_session.user_id)
    if selected_source == "angel_one":
        await _stream_angel_one_quote(
            websocket, instrument_id, active_session, db
        )
        return
    if selected_source != "dhan":
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=4404)
        return

    credential = db.scalar(
        select(BrokerCredential).where(
            BrokerCredential.user_id == active_session.user_id,
            BrokerCredential.broker == "dhan",
        )
    )
    adapter = DhanAdapter()
    instrument = db.scalar(
        select(Instrument)
        .where(Instrument.id == instrument_id)
        .options(selectinload(Instrument.provider_identifiers))
    )
    if (
        credential is None
        or instrument is None
        or instrument.currency.upper() != "INR"
        or instrument.asset_class != "equity"
        or instrument.is_synthetic
    ):
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=4404)
        return

    try:
        mapping_values = await asyncio.to_thread(
            adapter.find_verified_equity_mapping,
            instrument.symbol,
            instrument.venue,
        )
        if mapping_values is None:
            await websocket.send_json({"type": "status", "status": "unavailable"})
            await websocket.close(code=4404)
            return
        security_id, exchange_segment = mapping_values
        provider_id_variants = dhan_provider_id_variants(security_id, exchange_segment)
        mapping_owner = db.scalar(
            select(InstrumentProviderIdentifier.instrument_id).where(
                InstrumentProviderIdentifier.provider == adapter.slug,
                InstrumentProviderIdentifier.provider_instrument_id.in_(provider_id_variants),
                InstrumentProviderIdentifier.instrument_id != instrument.id,
            )
        )
        if mapping_owner is not None:
            await websocket.send_json({"type": "status", "status": "unavailable"})
            await websocket.close(code=4404)
            return
        mapping = next(
            (
                item
                for item in instrument.provider_identifiers
                if item.provider == adapter.slug
            ),
            None,
        )
        if mapping is not None and mapping.provider_instrument_id not in provider_id_variants:
            await websocket.send_json({"type": "status", "status": "unavailable"})
            await websocket.close(code=4404)
            return
        if mapping is None:
            mapping = InstrumentProviderIdentifier(
                instrument_id=instrument.id,
                provider=adapter.slug,
                provider_instrument_id=dhan_provider_instrument_id(security_id, exchange_segment),
                provider_symbol=instrument.symbol,
                is_verified=True,
                last_seen_at=datetime.now(timezone.utc),
            )
            instrument.provider_identifiers.append(mapping)
            db.add(mapping)
        else:
            mapping.is_verified = True
            mapping.last_seen_at = datetime.now(timezone.utc)
        db.commit()
        tokens = await asyncio.to_thread(
            _fresh_dhan_tokens_worker, active_session.user_id, adapter
        )
    except HTTPException:
        db.rollback()
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=4401)
        return
    except (BrokerAdapterError, KeyError, ValueError, TimeoutError):
        db.rollback()
        await websocket.send_json({"type": "status", "status": "unavailable"})
        await websocket.close(code=1011)
        return

    async def send_status(
        status: str,
        message: str | None = None,
        last_snapshot_at: datetime | None = None,
    ) -> None:
        await websocket.send_json({
            "type": "status",
            "status": status,
            "message": message,
            "last_snapshot_at": (
                _utc(last_snapshot_at).isoformat()
                if last_snapshot_at is not None
                else None
            ),
        })

    if _market_session_state(instrument) != "open":
        last_snapshot_at = db.scalar(
            select(func.max(MarketQuote.retrieved_at)).where(
                MarketQuote.instrument_id == instrument.id
            )
        )
        await send_status(
            "market_closed",
            "Market closed - live feed resumes at 09:15 IST",
            last_snapshot_at,
        )
        await websocket.close(code=1000, reason="Market closed")
        return

    group_id = str(uuid4())
    dhan_live_feed_hub._owner_ids["ticker"] = active_session.user_id
    try:
        feed_queue = await dhan_live_feed_hub.join(
            "ticker",
            group_id,
            {str(instrument.id): (exchange_segment, security_id)},
            tokens["access_token"],
            tokens,
        )
    except BrokerAdapterError as error:
        await send_status("unavailable", str(error))
        reason = "Instrument Dhan subscription rejected"
        logger.warning(
            "ws_close code=4403 site=instrument_dhan_subscription_rejected reason=%s error=%s",
            reason,
            str(error),
        )
        await websocket.close(code=4403, reason=reason)
        return

    stream_task = asyncio.current_task()

    async def monitor_client() -> None:
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            if stream_task is not None:
                stream_task.cancel()

    client_monitor = asyncio.create_task(monitor_client())

    try:
        while True:
            event = await feed_queue.get()
            if event["type"] == "status":
                await send_status(event["status"])
                continue
            if event["type"] == "error":
                await send_status("unavailable", event["message"])
                reason = event["message"][:120]
                close_code = _dhan_feed_close_code(
                    event.get("status_code"), "instrument_upstream_http_rejected"
                )
                logger.warning(
                    "ws_close code=%s site=instrument_upstream_http_rejected reason=%s",
                    close_code,
                    reason,
                )
                await websocket.close(
                    code=close_code,
                    reason=reason,
                )
                return
            if event["type"] != "tick":
                continue
            bar = event["bar"]
            processed = await asyncio.to_thread(
                _process_stream_tick,
                str(instrument.id),
                active_session.user_id,
                bar,
                quote_source="dhan_ws",
                freshness_message="Live Dhan WebSocket quote packet received.",
            )
            await websocket.send_json({
                "type": "tick",
                "quote": processed["quote"].model_dump(mode="json"),
            })
    except WebSocketDisconnect:
        return
    except asyncio.CancelledError:
        return
    except BrokerReconnectRequired:
        credential.expires_at = datetime.now(timezone.utc)
        db.commit()
        await send_status(
            "unavailable",
            "Dhan rejected the session with HTTP 401; reconnect to renew the feed token.",
        )
        await websocket.close(code=4401)
    except BrokerAdapterError as error:
        await send_status("unavailable", str(error))
        await websocket.close(code=1011)
    finally:
        client_monitor.cancel()
        try:
            await client_monitor
        except asyncio.CancelledError:
            pass
        await dhan_live_feed_hub.leave("ticker", group_id)


def _live_quote_change(
    db: Session,
    user_id: UUID,
    instrument: Instrument,
    quote_timestamp: datetime,
    close: Decimal,
    feed_previous_close: Decimal | None = None,
    *,
    quote_bar_source: str,
) -> tuple[Decimal | None, Decimal | None, str | None]:
    zone = ZoneInfo(instrument.timezone)
    quote_day = quote_timestamp.astimezone(zone).date()
    prior_reference = datetime.combine(
        quote_day, datetime.min.time(), tzinfo=zone
    ).astimezone(timezone.utc)
    expected_previous_date = _expected_market_session_date(
        instrument, prior_reference
    )
    if feed_previous_close is not None:
        previous, adjustment = _adjust_previous_daily_close(
            db, user_id, instrument, feed_previous_close, quote_day
        )
        change_basis = (
            f"live · {quote_day.isoformat()} vs {expected_previous_date.isoformat()} "
            f"· Dhan previous-close packet · {adjustment}"
        )
        if previous is None:
            return None, None, change_basis
        absolute_change = close - previous
        percent_change = (
            (absolute_change / previous * Decimal("100")).quantize(
                Decimal("0.0001")
            )
            if previous != 0
            else None
        )
        return absolute_change, percent_change, change_basis
    cache_key = (instrument.id, quote_bar_source, expected_previous_date)
    previous_close = _PRIOR_CLOSE_CACHE.get(cache_key)
    if previous_close is None:
        # Only FOUND prior closes are cached: a miss (the bar has not been fetched yet) must be looked up again next time, or the day change would stay
        # blank until the process restarts even after the bar arrives.
        previous_bar = db.scalar(
            select(MarketBar)
            .where(
                MarketBar.instrument_id == instrument.id,
                MarketBar.interval == "1d",
                MarketBar.source == quote_bar_source,
                MarketBar.is_synthetic.is_(instrument.is_synthetic),
                MarketBar.timestamp >= datetime.combine(
                    expected_previous_date, datetime.min.time(), tzinfo=zone
                ).astimezone(timezone.utc),
                MarketBar.timestamp < datetime.combine(
                    expected_previous_date + timedelta(days=1),
                    datetime.min.time(), tzinfo=zone,
                ).astimezone(timezone.utc),
            )
            .order_by(MarketBar.retrieved_at.desc())
        )
        previous_close = _prior_close_value(previous_bar, instrument.timezone)
        if previous_close is not None:
            if len(_PRIOR_CLOSE_CACHE) > 20_000:      # bounded: one entry per instrument, source and session
                _PRIOR_CLOSE_CACHE.clear()
            _PRIOR_CLOSE_CACHE[cache_key] = previous_close
    absolute_change, percent_change, basis, _reason = _daily_close_change(
        db,
        user_id,
        instrument,
        close,
        quote_day,
        previous_close,
        basis="live",
    )
    return absolute_change, percent_change, basis


def _adjust_previous_daily_close(
    db: Session,
    user_id: UUID,
    instrument: Instrument,
    previous_close: Decimal,
    price_date: date,
) -> tuple[Decimal | None, str]:
    actions = db.scalars(
        select(CorporateAction)
        .where(
            CorporateAction.user_id == user_id,
            CorporateAction.instrument_id == instrument.id,
            CorporateAction.ex_date == price_date,
        )
        .order_by(CorporateAction.id)
    ).all()
    if not actions:
        return previous_close, "unadjusted; corporate-action adjustment unavailable"

    adjusted_close = previous_close
    for action in actions:
        if action.action_type == "split" and action.ratio is not None:
            adjusted_close /= action.ratio
        elif action.action_type == "bonus" and action.ratio is not None:
            adjusted_close /= Decimal("1") + action.ratio
        elif action.action_type == "dividend" and action.amount is not None:
            adjusted_close -= action.amount
        else:
            return None, "unadjusted; corporate-action record is incomplete"
    if adjusted_close <= Decimal("0"):
        return None, "unadjusted; corporate-action adjustment is invalid"
    sources = ", ".join(sorted({action.source for action in actions}))
    return adjusted_close, f"adjusted; corporate-action source {sources}"


def _daily_close_change(
    db: Session,
    user_id: UUID,
    instrument: Instrument,
    current_price: Decimal,
    price_date: date,
    previous_bar: PriorCloseValue | None,
    *,
    basis: str,
) -> tuple[Decimal | None, Decimal | None, str, str | None]:
    if previous_bar is not None and not isinstance(previous_bar, PriorCloseValue):
        raise TypeError("previous_bar must be a PriorCloseValue, never a MarketBar ORM row")
    if previous_bar is None:
        return (
            None,
            None,
            f"{basis} · {price_date.isoformat()}",
            "stored real previous-session daily close unavailable",
        )
    previous_date = previous_bar.session_date
    previous, adjustment = _adjust_previous_daily_close(
        db, user_id, instrument, previous_bar.close, price_date
    )
    change_basis = (
        f"{basis} · {price_date.isoformat()} vs {previous_date.isoformat()} "
        f"· {adjustment}"
    )
    if previous is None:
        return None, None, change_basis, adjustment
    absolute_change = current_price - previous
    percent_change = (
        (absolute_change / previous * Decimal("100")).quantize(Decimal("0.0001"))
        if previous != 0
        else None
    )
    return absolute_change, percent_change, change_basis, None


_BACKGROUND_WRITES: set[asyncio.Task[None]] = set()


def _persist_dhan_packets(ticks: list[tuple[str, HistoricalBar]]) -> None:
    received_at = datetime.now(timezone.utc)
    with Session(engine) as db:
        db.add_all([
            DhanMarketTick(
                instrument_id=UUID(instrument_id),
                timestamp=_utc(bar.timestamp),
                received_at=received_at,
                open=bar.open, high=bar.high, low=bar.low, close=bar.close, volume=bar.volume,
            )
            for instrument_id, bar in ticks
        ])
        db.commit()
        # Latest quote per instrument (what the stream used to write on every tick), one batched upsert.
        try:
            latest: dict[UUID, HistoricalBar] = {}
            for instrument_id, bar in ticks:
                latest[UUID(instrument_id)] = bar
            existing = {
                quote.instrument_id: quote
                for quote in db.scalars(select(MarketQuote).where(
                    MarketQuote.instrument_id.in_(list(latest)), MarketQuote.source == "dhan_ws",
                ))
            }
            for instrument_uuid, bar in latest.items():
                quote = existing.get(instrument_uuid)
                if quote is None:
                    quote = MarketQuote(instrument_id=instrument_uuid, source="dhan_ws")
                    db.add(quote)
                elif _utc(quote.timestamp) > _utc(bar.timestamp):
                    continue
                quote.timestamp = bar.timestamp
                quote.open, quote.high, quote.low, quote.close = bar.open, bar.high, bar.low, bar.close
                quote.volume = bar.volume
                quote.retrieved_at = received_at
                quote.is_synthetic = False
            db.commit()
        except Exception:
            db.rollback()
            logger.warning("Dhan latest-quote upsert failed", exc_info=True)


def _persist_dhan_packet(instrument_id: str, bar: HistoricalBar) -> None:
    received_at = datetime.now(timezone.utc)
    with Session(engine) as db:
        db.add(DhanMarketTick(
            instrument_id=UUID(instrument_id),
            timestamp=_utc(bar.timestamp),
            received_at=received_at,
            open=bar.open,
            high=bar.high,
            low=bar.low,
            close=bar.close,
            volume=bar.volume,
        ))
        db.commit()


def _load_universe_fast_cache_sync(
    instrument_ids: list[str],
) -> dict[str, tuple[Instrument, PriorCloseValue | None, date | None]]:
    """One DB pass for the Market watch fast path: each instrument, its stored prior close and the venue's last
    completed session, so a live tick needs no database work at all."""
    from sqlalchemy.orm import Session as WorkerSession

    ids = [UUID(value) for value in instrument_ids]
    out: dict[str, tuple[Instrument, PriorCloseValue | None, date | None]] = {}
    if not ids:
        return out
    now = datetime.now(timezone.utc)
    with WorkerSession(engine) as worker_db:
        instruments = list(worker_db.scalars(
            select(Instrument).where(Instrument.id.in_(ids)).options(selectinload(Instrument.provider_identifiers))
        ))
        if not instruments:
            return out
        today_ist = now.astimezone(ZoneInfo("Asia/Kolkata")).date()
        day_start = datetime.combine(today_ist, datetime.min.time(), tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc)
        bars = worker_db.scalars(
            select(MarketBar)
            .where(
                MarketBar.instrument_id.in_(ids),
                MarketBar.interval == "1d",
                MarketBar.source == "dhan",
                MarketBar.is_synthetic.is_(False),
                MarketBar.timestamp < day_start,
                MarketBar.timestamp >= day_start - timedelta(days=12),   # bounded scan; a prior session is always within 12 days
            )
            .ext(distinct_on(MarketBar.instrument_id))
            .order_by(MarketBar.instrument_id, MarketBar.timestamp.desc())
        ).all()
        prior_by_id = {bar.instrument_id: bar for bar in bars}
        last_session = venue_last_completed_session(worker_db, instruments[0], "dhan_ws")
        for instrument in instruments:
            out[str(instrument.id)] = (
                instrument,
                _prior_close_value(prior_by_id.get(instrument.id), instrument.timezone),
                last_session,
            )
        worker_db.expunge_all()
    return out


def _fast_universe_quote(
    entry: tuple[Instrument, PriorCloseValue | None, date | None],
    bar: HistoricalBar,
    feed_previous_close: Decimal | None,
) -> QuoteResponse | None:
    """Quote payload for one live tick built entirely in memory (None when the market is closed). The change is
    Decimal arithmetic against the feed's previous-close packet, else the stored prior daily close."""
    instrument, prior, last_session = entry
    now = datetime.now(timezone.utc)
    raw_ltt = int(
        bar.timestamp.astimezone(ZoneInfo("Asia/Kolkata")).replace(tzinfo=timezone.utc).timestamp()
    )
    if _market_session_state(instrument, now, raw_ltt=raw_ltt, parsed_ltt_utc=bar.timestamp) == "closed":
        return None
    quote = MarketQuote(
        instrument_id=instrument.id, source="dhan_ws", timestamp=bar.timestamp,
        open=bar.open, high=bar.high, low=bar.low, close=bar.close, volume=bar.volume,
        retrieved_at=now, is_synthetic=False,
    )
    previous: Decimal | None
    if feed_previous_close is not None and feed_previous_close > 0:
        previous, basis = feed_previous_close, "live · Dhan previous-close packet · not adjusted for corporate actions"
    elif prior is not None and prior.close > 0:
        previous, basis = prior.close, f"live · stored daily close of {prior.session_date.isoformat()}"
    else:
        previous, basis = None, None
    absolute_change = bar.close - previous if previous is not None else None
    percent_change = (
        (absolute_change / previous * Decimal("100")).quantize(Decimal("0.0001"))
        if absolute_change is not None and previous else None
    )
    return _quote_response(
        instrument, quote, freshness="fresh",
        freshness_message="Live Dhan WebSocket quote packet received.",
        is_cached=False, is_verified=True, provider_request_status="succeeded",
        last_completed_session=last_session,
    ).model_copy(update={
        "delivery_mode": "websocket_tick", "stream_status": "active",
        "provider_connection_status": "connected", "feed_active": True,
        "absolute_change": absolute_change, "percent_change": percent_change, "change_basis": basis,
    })


UNIVERSE_STREAM_QUEUE_SIZE = 50_000    # several seconds of ticks for the whole Market watch list
WATCHLIST_STREAM_QUEUE_SIZE = 2_000


def _universe_batch_json(
    batch: dict[str, HistoricalBar],
    cache: dict[str, tuple[Instrument, PriorCloseValue | None, date | None]],
    previous_closes: dict[str, Decimal],
    security_ids: Mapping[str, str],
    feed_health: dict[str, Any] | None,
) -> tuple[str, int, bool]:
    """One Market watch message for every stock that ticked in the last second: (json, stocks sent, market closed).
    Runs in a worker thread so building a few thousand quotes never blocks the event loop."""
    items: list[dict[str, Any]] = []
    closed = False
    for instrument_id, bar in batch.items():
        entry = cache.get(instrument_id)
        if entry is None:
            continue
        try:
            quote = _fast_universe_quote(entry, bar, previous_closes.get(instrument_id))
        except Exception:
            logger.exception("Market watch fast quote failed instrument_id=%s", instrument_id)
            continue
        if quote is None:
            closed = True
            continue
        items.append({
            "instrument_id": instrument_id,
            "security_id": security_ids.get(instrument_id),
            "quote": quote.model_dump(mode="json"),
        })
    if not items:
        return "", 0, closed
    return json.dumps({"type": "ticks", "feed_health": feed_health, "items": items}, default=str), len(items), closed


_STREAM_SESSION_CACHE: dict[tuple[str, str], tuple[float, date | None]] = {}


def _stream_last_completed_session(db: Session, instrument: Instrument, source: str) -> date | None:
    """venue_last_completed_session is a venue-wide MAX over all stored daily bars; it changes at most once a
    day, so the per-tick stream path reuses it for 60 s instead of re-running that query on every tick."""
    key = ((instrument.country or "").upper(), source)
    cached = _STREAM_SESSION_CACHE.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < 60.0:
        return cached[1]
    value = venue_last_completed_session(db, instrument, source)
    _STREAM_SESSION_CACHE[key] = (now, value)
    return value


def _process_stream_tick(
    instrument_id: str,
    user_id: UUID,
    bar: HistoricalBar,
    *,
    quote_source: str,
    freshness_message: str,
    watchlist: bool = False,
    feed_previous_close: Decimal | None = None,
    include_portfolio_summary: bool = False,
) -> dict[str, Any]:
    """Persist and derive a websocket tick using a worker-owned DB session."""
    from sqlalchemy.orm import Session as WorkerSession

    with WorkerSession(engine) as worker_db:
        instrument = worker_db.get(Instrument, UUID(instrument_id))
        if instrument is None:
            raise LookupError(f"Instrument {instrument_id} is unavailable")
        if watchlist:
            current_utc = datetime.now(timezone.utc)
            raw_ltt = int(
                bar.timestamp.astimezone(ZoneInfo("Asia/Kolkata"))
                .replace(tzinfo=timezone.utc)
                .timestamp()
            )
            if _market_session_state(
                instrument,
                current_utc,
                raw_ltt=raw_ltt,
                parsed_ltt_utc=bar.timestamp,
            ) == "closed":
                last_snapshot_at = worker_db.scalar(
                    select(func.max(MarketQuote.retrieved_at)).where(
                        MarketQuote.instrument_id == instrument.id
                    )
                )
                return {
                    "symbol": instrument.symbol,
                    "market_closed": True,
                    "last_snapshot_at": last_snapshot_at,
                }
        quote = worker_db.scalar(
            select(MarketQuote).where(
                MarketQuote.instrument_id == instrument.id,
                MarketQuote.source == quote_source,
            )
        )
        if quote is None:
            quote = MarketQuote(
                instrument_id=instrument.id,
                source=quote_source,
            )
            worker_db.add(quote)
        quote.timestamp = bar.timestamp
        quote.open = bar.open
        quote.high = bar.high
        quote.low = bar.low
        quote.close = bar.close
        quote.volume = bar.volume
        quote.retrieved_at = datetime.now(timezone.utc)
        quote.is_synthetic = False
        worker_db.commit()
        worker_db.refresh(quote)
        update: dict[str, Any] = {
            "delivery_mode": "websocket_tick",
            "stream_status": "active",
            "provider_connection_status": "connected",
            "feed_active": True,
        }
        if watchlist:
            absolute_change, percent_change, change_basis = _live_quote_change(
                worker_db,
                user_id,
                instrument,
                bar.timestamp,
                bar.close,
                feed_previous_close,
                quote_bar_source="dhan",
            )
            update.update({
                "absolute_change": absolute_change,
                "percent_change": percent_change,
                "change_basis": change_basis,
            })
        response = _quote_response(
            instrument,
            quote,
            freshness="fresh",
            freshness_message=freshness_message,
            is_cached=False,
            is_verified=True,
            provider_request_status="succeeded",
            last_completed_session=_stream_last_completed_session(
                worker_db, instrument, quote.source
            ),
        ).model_copy(update=update)
        result: dict[str, Any] = {
            "symbol": instrument.symbol,
            "market_closed": False,
            "quote": response,
        }
        if include_portfolio_summary:
            from app.api.brokers import get_broker_portfolio_summary

            result["summary"] = get_broker_portfolio_summary(
                Response(), SimpleNamespace(user_id=user_id), worker_db
            )
        return result


def _fresh_dhan_tokens_worker(user_id: UUID, adapter: DhanAdapter) -> dict[str, str]:
    from sqlalchemy.orm import Session as WorkerSession
    from app.api.brokers import _fresh_tokens

    with WorkerSession(engine) as worker_db:
        credential = worker_db.scalar(
            select(BrokerCredential).where(
                BrokerCredential.user_id == user_id,
                BrokerCredential.broker == "dhan",
            )
        )
        if credential is None:
            raise HTTPException(status_code=409, detail="Broker is not connected")
        return _fresh_tokens(worker_db, adapter, credential)


UNIVERSE_MAX_INSTRUMENTS = 1500


def _sessions_behind(instrument: Instrument, last_session: date, expected: date, *, cap: int = 30) -> int:
    """How many trading sessions ``last_session`` is behind ``expected`` (0 = current)."""
    zone = ZoneInfo(instrument.timezone)
    behind, current = 0, expected
    while current > last_session and behind < cap:
        current = _expected_market_session_date(
            instrument, datetime.combine(current, datetime_time.min, tzinfo=zone).astimezone(timezone.utc))
        behind += 1
    return behind


def _last_completed_session(instrument: Instrument, now: datetime) -> date:
    """The latest session whose daily bar is complete: today once the market has closed (15:45 IST for NSE),
    otherwise the previous trading day. Unlike ``_expected_market_session_date`` this never names a session
    that is still in progress."""
    zone = ZoneInfo(instrument.timezone)
    local = _utc(now).astimezone(zone)
    settled = local.time() >= datetime_time(15, 45)
    reference = _utc(now) if settled else datetime.combine(local.date(), datetime_time.min, tzinfo=zone).astimezone(timezone.utc)
    return _expected_market_session_date(instrument, reference)


def _dhan_feed_eligible_ids(db: Session, *, instrument_ids: Iterable[UUID] | None = None) -> set[UUID]:
    """Every Indian NSE/XNSE equity or ETF with a verified Dhan mapping: everything the Dhan feed CAN serve a live
    quote for, regardless of index membership. ``_universe_instrument_ids`` narrows this to the Market watch
    *default*; a symbol outside that default still lands here once a user searches for it and adds it, so it still
    gets live ticks instead of being treated as unservable."""
    query = select(Instrument.id).join(
        InstrumentProviderIdentifier, InstrumentProviderIdentifier.instrument_id == Instrument.id
    ).where(
        InstrumentProviderIdentifier.provider == "dhan",
        InstrumentProviderIdentifier.is_verified.is_(True),
        Instrument.is_synthetic.is_(False),
        Instrument.country == "IN",
        Instrument.venue.in_(("NSE", "XNSE")),
        Instrument.asset_class.in_(("equity", "etf")),
    )
    if instrument_ids is not None:
        query = query.where(Instrument.id.in_(list(instrument_ids)))
    return set(db.scalars(query))


def _universe_instrument_ids(db: Session) -> set[UUID]:
    """The Market watch *default*: Dhan-eligible NSE equities/ETFs that are also Nifty 500 constituents
    (``NIFTY_500``). This is a floor, not a ceiling — a user can still search for and add any other Dhan-eligible
    symbol (see ``add_market_watch_extra``), and that addition is layered on top of this default elsewhere
    (``get_market_universe``, the live-quote stream), not limited by it.

    The Nifty 500 check is a plain Python membership test (not a SQL ``IN``) so tests can swap ``NIFTY_500`` for a
    stand-in that matches their own fixture symbols, instead of depending on the real, periodically-reconstituted index."""
    rows = db.execute(
        select(Instrument.id, Instrument.symbol)
        .join(InstrumentProviderIdentifier, InstrumentProviderIdentifier.instrument_id == Instrument.id)
        .where(
            InstrumentProviderIdentifier.provider == "dhan",
            InstrumentProviderIdentifier.is_verified.is_(True),
            Instrument.is_synthetic.is_(False),
            Instrument.country == "IN",
            Instrument.venue.in_(("NSE", "XNSE")),
            Instrument.asset_class.in_(("equity", "etf")),
        )
        .order_by(Instrument.symbol)
    )
    matched = [instrument_id for instrument_id, symbol in rows if symbol in NIFTY_500]
    return set(matched[:UNIVERSE_MAX_INSTRUMENTS])


MCX_HOURS_IST = (datetime_time(9, 0), datetime_time(23, 30))


def _mcx_close_time(now: datetime) -> datetime_time:
    """MCX closes at 23:30 IST while US daylight saving is on and at 23:55 IST once it ends (early Nov to mid Mar)."""
    us_standard = not _utc(now).astimezone(ZoneInfo("America/New_York")).dst()
    return datetime_time(23, 55) if us_standard else MCX_HOURS_IST[1]


def _mcx_session_open(now: datetime) -> bool:
    """MCX session state from the MCX calendar (weekdays, hours, holidays; see services/mcx_calendar.py)."""
    from app.services import mcx_calendar
    return bool(mcx_calendar.session_state(now)["open"])


def _mcx_front_contracts(db: Session, today: date, now: datetime | None = None) -> list[Any]:
    """The nearest unexpired futures contract per MCX underlying, from the stored Dhan derivatives master.
    On a contract's expiry day, once the session is over, it counts as expired and the next month is the front."""
    from app.models.derivatives import DerivativeContract
    from app.services import mcx_calendar

    if now is not None:
        local = now.astimezone(ZoneInfo("Asia/Kolkata"))
        if local.date() == today and local.time() >= mcx_calendar.close_time(now):
            today = today + timedelta(days=1)

    rows = db.scalars(
        select(DerivativeContract)
        .where(
            DerivativeContract.exchange == "MCX", DerivativeContract.segment == "MCX_COMM",
            DerivativeContract.instrument_type == "FUTCOM", DerivativeContract.expiry >= today,
            DerivativeContract.status == "active",
        )
        .order_by(DerivativeContract.underlying_symbol, DerivativeContract.expiry)
    ).all()
    front: dict[str, Any] = {}
    for row in rows:
        front.setdefault(row.underlying_symbol, row)  # ordered by expiry: the first is the nearest
    return sorted(front.values(), key=lambda row: row.underlying_symbol)


@router.get("/commodities")
def get_commodities(
    response: Response,
    _: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Front-month MCX commodity futures (the Market watch commodity section). Reference data only: prices
    arrive on the live stream, and a contract without a tick shows no price."""
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo("Asia/Kolkata")).date()
    contracts = _mcx_front_contracts(db, today, now)
    return {
        "count": len(contracts),
        "exchange": "MCX",
        "hours_ist": f"{MCX_HOURS_IST[0].strftime('%H:%M')}–{_mcx_close_time(now).strftime('%H:%M')} Mon–Fri",
        "session_open": _mcx_session_open(now),
        "session": __import__("app.services.mcx_calendar", fromlist=["x"]).session_state(now),
        "instruments": [
            {
                "key": f"mcx:{row.security_id}", "security_id": row.security_id, "symbol": row.underlying_symbol,
                "name": row.display_name, "contract": row.trading_symbol, "expiry": row.expiry.isoformat(),
                "days_to_expiry": (row.expiry - today).days,
                "lot_size": str(row.lot_size) if row.lot_size is not None else None,
                "tick_size": str(row.tick_size) if row.tick_size is not None else None,
            }
            for row in contracts
        ],
        "disclaimer": "Decision support, not investment advice.",
    }


@router.get("/universe")
def get_market_universe(
    response: Response,
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Every Dhan-mapped NSE instrument with its last stored close, previous close and day change.

    Figures come from stored real daily bars (same source, adjacent sessions, corporate-action
    adjusted); anything that cannot be derived is null with a reason. The live stream then updates
    prices in the browser. Decision support, not investment advice.
    """
    response.headers["Cache-Control"] = "no-store"
    feed_ids = _universe_instrument_ids(db)
    # The caller's own watchlist is always part of the table, even for symbols the Dhan feed does not serve
    # (their prices then come from whatever real stored source exists, and they are marked as having no live feed).
    watch_ids = set(db.scalars(
        select(WatchlistInstrument.instrument_id).join(Instrument, Instrument.id == WatchlistInstrument.instrument_id)
        .where(WatchlistInstrument.user_id == active_session.user_id, Instrument.is_synthetic.is_(False))
    ))
    master_extra_ids = set(db.scalars(
        select(MarketWatchExtra.instrument_id).join(Instrument, Instrument.id == MarketWatchExtra.instrument_id)
        .where(MarketWatchExtra.user_id == active_session.user_id, Instrument.is_synthetic.is_(False))
    ))
    extra_ids = (watch_ids | master_extra_ids) - feed_ids
    ids = feed_ids | extra_ids
    if not ids:
        return {"count": 0, "instruments": [], "disclaimer": "Decision support, not investment advice."}
    # An extra outside the Nifty 500 default can still be Dhan-eligible (searched for and added by the caller);
    # it gets live ticks too, so it should not be marked "no live feed" just for sitting outside the default.
    live_feed_ids = feed_ids | (_dhan_feed_eligible_ids(db, instrument_ids=extra_ids) if extra_ids else set())
    instruments = {i.id: i for i in db.scalars(select(Instrument).where(Instrument.id.in_(list(ids))))}
    horizon = datetime.now(timezone.utc) - timedelta(days=21)
    bars: dict[UUID, list[MarketBar]] = {}
    # only the columns in ix_market_bars_daily_cover, so the read stays inside that index (selecting the whole row took seconds on a cold cache)
    for bar in db.execute(
        select(MarketBar.instrument_id, MarketBar.timestamp, MarketBar.source, MarketBar.high, MarketBar.low, MarketBar.close, MarketBar.volume)
        .where(
            MarketBar.instrument_id.in_(list(ids)), MarketBar.interval == "1d",
            or_(MarketBar.source == "dhan", MarketBar.instrument_id.in_(list(extra_ids)) if extra_ids else False),
            MarketBar.is_synthetic.is_(False), MarketBar.timestamp >= horizon,
        )
        .order_by(MarketBar.timestamp.desc())
    ):
        series = bars.setdefault(bar.instrument_id, [])
        # change is only ever measured between bars of ONE source: an extra symbol follows its newest bar's source
        if not series or series[0].source == bar.source:
            series.append(bar)
    sectors = {
        row.instrument_id: row.text_value
        for row in db.scalars(select(ValuationProviderInput).where(
            ValuationProviderInput.instrument_id.in_(list(ids)),
            ValuationProviderInput.provider == "dhan", ValuationProviderInput.metric == "sector",
            ValuationProviderInput.text_value.is_not(None),
        ))
    }
    with_actions = set(db.scalars(
        select(CorporateAction.instrument_id).where(
            CorporateAction.user_id == active_session.user_id, CorporateAction.instrument_id.in_(list(ids)),
            CorporateAction.ex_date >= (horizon.date()),
        )
    ))
    # The newest stored Dhan quote per instrument (one row per instrument and source), so a page reload still shows today's price before today's daily bar exists.
    latest_quotes: dict[UUID, MarketQuote] = {}
    for quote in db.scalars(select(MarketQuote).where(
        MarketQuote.instrument_id.in_(list(ids)), MarketQuote.source.in_(("dhan_ws", "dhan")), MarketQuote.is_synthetic.is_(False),
    )):
        held = latest_quotes.get(quote.instrument_id)
        if held is None or _utc(quote.timestamp) > _utc(held.timestamp):
            latest_quotes[quote.instrument_id] = quote
    rows: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    expected_session: date | None = None
    for instrument_id, instrument in instruments.items():
        series = bars.get(instrument_id, [])
        last = series[0] if series else None
        previous = reason = None
        change = change_pct = None
        expected_session = _last_completed_session(instrument, now)
        stale = False
        behind = None
        if last is None:
            reason = "no stored daily close"
        else:
            session = _daily_session_date(last.timestamp)
            stale = session < expected_session
            behind = _sessions_behind(instrument, session, expected_session) if stale else 0
            reference = datetime.combine(session, datetime_time.min, tzinfo=ZoneInfo(instrument.timezone)).astimezone(timezone.utc)
            expected = _expected_market_session_date(instrument, reference)
            previous = next((b for b in series[1:] if _daily_session_date(b.timestamp) == expected), None)
            if previous is None:
                reason = f"previous-session close for {expected.isoformat()} is not stored"
            else:
                base = previous.close
                if instrument_id in with_actions:
                    base, _note = _adjust_previous_daily_close(db, active_session.user_id, instrument, previous.close, session)
                if base is None or base == 0:
                    reason = "previous close adjustment is unavailable"
                else:
                    change = last.close - base
                    change_pct = (change / base * Decimal("100")).quantize(Decimal("0.01"))
            if stale:  # stored data is true for its own date but is not today's: never present it as current
                reason = (f"last stored close is {session.isoformat()}; {expected_session.isoformat()} is the latest "
                          f"completed session" + (f" ({reason})" if reason else ""))
        # only a quote from a LATER session than the newest daily bar is news; its change is measured only against the immediately previous session's close
        latest = latest_quotes.get(instrument_id)
        today_quote: dict[str, Any] | None = None
        if latest is not None:
            zone = ZoneInfo(instrument.timezone)
            quoted_at = _utc(latest.timestamp).astimezone(zone)
            quote_day = quoted_at.date()
            # A quote saved overnight or on a holiday is the PREVIOUS session's last trade stamped later: never present it as a new session's price.
            in_session = (instrument.country.upper() == "IN" and quote_day.weekday() < 5 and quote_day not in NSE_NON_TRADING_DATES
                          and quoted_at.time() >= datetime_time(9, 15))
            if in_session and (last is None or quote_day > _daily_session_date(last.timestamp)):
                base = None
                if last is not None and _daily_session_date(last.timestamp) == _expected_market_session_date(
                        instrument, datetime.combine(quote_day, datetime_time.min, tzinfo=zone).astimezone(timezone.utc)):
                    base = last.close
                    if instrument_id in with_actions:
                        base, _note = _adjust_previous_daily_close(db, active_session.user_id, instrument, last.close, quote_day)
                moved = latest.close - base if base else None
                today_quote = {
                    "price": str(latest.close), "time": _utc(latest.timestamp).isoformat(), "session": quote_day.isoformat(),
                    "change": str(moved) if moved is not None else None,
                    "change_pct": str((moved / base * Decimal("100")).quantize(Decimal("0.01"))) if moved is not None else None,
                    "day_high": str(latest.high), "day_low": str(latest.low), "volume": str(latest.volume),
                }
        rows.append({
            "quote": today_quote,
            "instrument_id": str(instrument_id), "symbol": instrument.symbol, "name": instrument.display_name,
            "venue": instrument.venue, "sector": sectors.get(instrument_id),
            "live_feed": instrument_id in live_feed_ids,  # False: not served by the Dhan feed, so no live ticks
            "master_extra": instrument_id in master_extra_ids,  # added by the user with "Add to market watch"
            "day_low": str(last.low) if last else None, "day_high": str(last.high) if last else None,  # of last_close_date
            "last_close": str(last.close) if last else None,
            "last_close_date": _daily_session_date(last.timestamp).isoformat() if last else None,
            "volume": str(last.volume) if last else None,
            "previous_close": str(previous.close) if previous else None,
            "change": str(change) if change is not None else None,
            "change_pct": str(change_pct) if change_pct is not None else None,
            "stale": stale or last is None,
            "sessions_behind": behind,  # 0 current, 1 = prior close (today's bar not published yet), >=2 = genuinely stale
            "reason": reason,
        })
    rows.sort(key=lambda row: row["symbol"])
    from app.services import instrument_kind
    funds = sum(1 for row in rows if instrument_kind.is_fund(instruments[UUID(row["instrument_id"])]))
    return {
        "count": len(rows), "instruments": rows,
        "scope": {"instruments": len(rows), "stocks": len(rows) - funds, "funds_and_etfs": funds,
                  "rule": "Nifty 500 constituents with a verified Dhan mapping (stocks, ETFs and funds), plus any other symbol you searched for and added to the Market watch or starred. Research and the Multibagger screen cover the stocks only (funds and ETFs excluded)."},
        "expected_session": expected_session.isoformat() if expected_session else None,
        "disclaimer": "Decision support, not investment advice.",
    }


@router.post("/universe/extras/{instrument_id}", status_code=204)
def add_market_watch_extra(
    instrument_id: UUID,
    active_session: UserSession = Depends(require_verified_market_session),
    _csrf: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    """Add an instrument to the caller's Market watch master list (idempotent). It is separate from the watchlist:
    a symbol in the master list is only on the watchlist once starred."""
    instrument = _get_instrument(db, instrument_id)
    if instrument.is_synthetic:
        raise HTTPException(status_code=422, detail="Synthetic instruments cannot be added to the market watch.")
    exists = db.scalar(select(MarketWatchExtra).where(
        MarketWatchExtra.user_id == active_session.user_id, MarketWatchExtra.instrument_id == instrument_id))
    if exists is None:
        db.add(MarketWatchExtra(user_id=active_session.user_id, instrument_id=instrument_id, created_at=datetime.now(timezone.utc)))
        db.commit()
    return Response(status_code=204)


@router.delete("/universe/extras/{instrument_id}", status_code=204)
def remove_market_watch_extra(
    instrument_id: UUID,
    active_session: UserSession = Depends(require_verified_market_session),
    _csrf: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    db.execute(delete(MarketWatchExtra).where(
        MarketWatchExtra.user_id == active_session.user_id, MarketWatchExtra.instrument_id == instrument_id))
    db.commit()
    return Response(status_code=204)


@router.websocket("/watchlists/{watchlist_id}/stream")
async def dhan_watchlist_quote_stream(
    websocket: WebSocket,
    watchlist_id: UUID,
    db: Session = Depends(get_db),
) -> None:
    try:
        await _dhan_quote_stream(websocket, watchlist_id, db)
    except WebSocketDisconnect:
        pass


def _snapshot_db(action: str, *args: Any) -> Any:
    """MCX snapshot reads and writes on their own session (worker thread). Skipped under pytest, where the real database is not reachable."""
    if "pytest" in sys.modules:
        return {} if action == "load" else None
    from sqlalchemy.orm import Session as OwnSession

    from app.db import engine as own_engine
    from app.services import mcx_last_session as last_session
    try:
        with OwnSession(own_engine) as own:
            if action == "load":
                return last_session.load_snapshots(own, args[0])
            sid, symbol, payload, session_day = args
            return last_session.save_snapshot(own, sid, symbol, payload, session_day, force=True)
    except Exception:  # noqa: BLE001  the watch still shows what Dhan returns
        logger.warning("mcx_snapshot_db_failed action=%s", action)
        return {} if action == "load" else None


@router.websocket("/commodities/stream")
async def dhan_commodity_quote_stream(
    websocket: WebSocket,
    db: Session = Depends(get_db),
) -> None:
    """Live MCX commodity ticks over a dedicated Dhan connection. Display only: nothing is written to the
    database, and the change is computed from the feed's own previous close (Decimal, in Python)."""
    await websocket.accept()
    if not _websocket_origin_allowed("commodity_stream", websocket):
        await websocket.close(code=4403, reason="Commodity WebSocket origin rejected")
        return
    raw_token = websocket.cookies.get("session_token")
    active_session = db.scalar(
        select(UserSession)
        .where(UserSession.token_hash == hash_token(raw_token), UserSession.revoked_at.is_(None))
        .options(selectinload(UserSession.user))
    ) if raw_token else None
    expires_at = active_session.expires_at if active_session is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if active_session is None or expires_at <= datetime.now(timezone.utc):
        await websocket.send_json({"type": "status", "status": "unavailable", "message": "Sign in again to use the live feed."})
        await websocket.close(code=4401)
        return
    user = active_session.user
    if not user.email_verified or not user.two_factor_enabled or not active_session.two_factor_verified:
        await websocket.send_json({"type": "status", "status": "unavailable", "message": "Verify this session before using broker market data."})
        await websocket.close(code=4403, reason="Commodity stream session verification required")
        return
    if _default_market_data_source(db, active_session.user_id) != "dhan":
        await websocket.send_json({"type": "status", "status": "unavailable", "message": "Select Dhan as the market-data source to use this feed."})
        await websocket.close(code=4403, reason="Dhan is not the selected market-data source")
        return

    now = datetime.now(timezone.utc)
    contracts = _mcx_front_contracts(db, now.astimezone(ZoneInfo("Asia/Kolkata")).date(), now)
    subscriptions = {f"mcx:{row.security_id}": ("MCX_COMM", str(row.security_id)) for row in contracts if str(row.security_id).isdigit()}
    symbols = {f"mcx:{row.security_id}": row.underlying_symbol for row in contracts}
    if not subscriptions:
        await websocket.send_json({"type": "status", "status": "unavailable", "message": "No MCX contracts are available in the stored derivatives master."})
        await websocket.close(code=1000, reason="No subscriptions")
        return
    from app.services import mcx_calendar
    market = mcx_calendar.session_state(now)
    expired = [row.trading_symbol for row in contracts if row.expiry < now.astimezone(ZoneInfo("Asia/Kolkata")).date()]
    logger.info("mcx_stream_open open=%s reason=%s contracts=%d nearest_expiry=%s", market["open"], market["reason"], len(contracts), min((r.expiry for r in contracts), default=None))
    adapter = DhanAdapter()
    try:
        tokens = await asyncio.to_thread(_fresh_dhan_tokens_worker, active_session.user_id, adapter)
    except HTTPException:
        await websocket.send_json({"type": "status", "status": "unavailable", "reason": "auth", "message": "Feed not receiving data: Dhan authentication failed. Reconnect Dhan on the Brokers page."})
        await websocket.close(code=4401)
        return
    # One REST snapshot at connect time: the day's reference close (for change) and the current prices, so the
    # table is populated immediately and the live ticks below only have to update it.
    previous_closes: dict[str, Decimal] = {}
    snapshot: dict[str, Any] = {}
    try:
        quotes = await asyncio.to_thread(
            adapter.get_market_quotes_batch, tokens["access_token"], tokens, {"MCX_COMM": [sid for _seg, sid in subscriptions.values()]},
        )
        for security_id, bar in quotes.get("MCX_COMM", {}).items():
            key = f"mcx:{security_id}"
            if key in symbols:
                snapshot[key] = bar
                if bar.session_close is not None and bar.session_close > 0:
                    previous_closes[key] = bar.session_close
    except Exception:  # change simply stays unknown; the live ticks still flow
        logger.warning("commodity_snapshot_unavailable")

    events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    updates: asyncio.Queue[Any] = asyncio.Queue()  # subscription changes: none needed, the contract set is fixed
    status_map = {"packet_received": "active", "active": "active", "connecting": "connecting", "reconnecting": "reconnecting",
                  "idle": "idle", "failed": "unavailable", "connection_failure": "unavailable"}

    async def on_status(status: str, message: str | None = None, *_rest: Any) -> None:
        mapped = status_map.get(status)
        if mapped is not None:
            await events.put({"type": "status", "status": mapped, "message": message})

    async def pump() -> None:
        """Dedicated Dhan connection for commodities: display-only, so no database rows or gap tracking."""
        try:
            async for item in adapter.stream_watchlist_market_quotes(tokens["access_token"], tokens, subscriptions, updates, on_status):
                if len(item) == 3:
                    key, kind, value = item
                    if kind == "previous_close":
                        await events.put({"type": "previous_close", "instrument_id": key, "previous_close": value})
                else:
                    key, bar = item
                    await events.put({"type": "tick", "instrument_id": key, "bar": bar})
        except (BrokerAdapterError, BrokerReconnectRequired) as error:
            await events.put({"type": "error", "message": str(error), "status_code": getattr(error, "status_code", None)})

    last_sent: dict[str, float] = {}
    task = asyncio.current_task()

    def _remember(key: str, bar: Any, previous: Decimal | None) -> None:
        """Keep the latest live figures (throttled) so the watch can show them after the close. Runs on a worker thread with its own session, never on the feed's loop."""
        if not market["open"] or "pytest" in sys.modules:
            return
        sid = subscriptions[key][1]
        payload = {"ltp": bar.close, "previous_close": previous, "open": bar.open, "high": bar.high, "low": bar.low, "volume": bar.volume, "oi": None,
                   "tick_time": datetime.now(timezone.utc).isoformat()}
        symbol, session_day = symbols[key], datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Kolkata")).date()

        def work() -> None:
            try:
                from sqlalchemy.orm import Session as OwnSession

                from app.db import engine as own_engine
                from app.services import mcx_last_session as last_session
                with OwnSession(own_engine) as own:
                    last_session.save_snapshot(own, sid, symbol, payload, session_day)
            except Exception:  # noqa: BLE001  a failed save never interrupts the feed
                logger.warning("mcx_snapshot_save_failed")
        asyncio.get_running_loop().run_in_executor(None, work)

    def tick_message(key: str, bar: Any) -> dict[str, Any]:
        previous = previous_closes.get(key)
        change = bar.close - previous if previous else None
        _remember(key, bar, previous)
        return {
            "type": "tick", "key": key, "symbol": symbols[key], "ltp": str(bar.close),
            "previous_close": str(previous) if previous else None,
            "change": str(change) if change is not None else None,
            "change_pct": str((change / previous * Decimal("100")).quantize(Decimal("0.01"))) if change is not None else None,
            "open": str(bar.open), "high": str(bar.high), "low": str(bar.low), "volume": str(bar.volume),
            "received_at": datetime.now(timezone.utc).isoformat(),  # server clock; the feed's own tick time is not relied on
        }

    async def watch_client() -> None:
        try:
            while True:
                await websocket.receive_text()  # pings keep the socket alive; a disconnect raises
        except WebSocketDisconnect:
            if task is not None:
                task.cancel()

    # Setup reads are done: end the transaction so this long-lived socket does not hold a pooled
    # connection "idle in transaction" for the whole session.
    db.commit()
    monitor = asyncio.create_task(watch_client())
    # market closed: no live feed at all, only the last close from the REST snapshot, clearly labelled
    pump_task = asyncio.create_task(pump()) if market["open"] else None
    try:
        if not market["open"]:
            try:                                           # Dhan reports the last price and previous close even before the first trade; open/high/low are 0 then
                closes = await asyncio.to_thread(adapter.get_last_close_quotes, tokens["access_token"], tokens, "MCX_COMM", [sid for _seg, sid in subscriptions.values()])
            except Exception:  # noqa: BLE001 - the page then shows the contracts without prices, never zeros
                closes = {}
                logger.warning("mcx_last_close_unavailable")
            await websocket.send_json({"type": "status", "status": "market_closed", "reason": market["reason"],
                                       "next_open": market["next_open"], "message": f"Market closed · {market['reason']}. Showing the last close; the live feed opens with the session ({market['hours']})."})
            from app.services import mcx_last_session as last_session

            today_ist = now.astimezone(ZoneInfo("Asia/Kolkata")).date()
            stored = await asyncio.to_thread(_snapshot_db, "load", [sid for _seg, sid in subscriptions.values()])
            for key, (sid_kind, sid) in subscriptions.items():
                saved = stored.get(sid)
                if saved is not None and saved.payload.get("ltp"):                      # 1: what the live ticks last stored
                    await websocket.send_json(last_session.closed_tick(key, symbols[key], {**saved.payload, "session_date": saved.session_date.isoformat() if saved.session_date else None}, source="stored_snapshot"))
                    continue
                bar = snapshot.get(key)                                                  # 2: Dhan's quote, then its last completed daily bar for the rest
                prices = closes.get(sid)
                try:
                    daily = await asyncio.to_thread(adapter.get_last_session_bar, tokens["access_token"], tokens, sid, today_ist)
                except Exception:  # noqa: BLE001
                    daily = None
                    logger.warning("mcx_last_session_bar_unavailable security_id=%s", sid)
                if bar is None and prices is None and daily is None:
                    continue                                                             # unknown stays unknown
                ltp = bar.close if bar is not None else prices[0] if prices else daily["close"] if daily else None
                prev = previous_closes.get(key) or (prices[1] if prices else None)
                payload = {"ltp": ltp, "previous_close": prev,
                           "open": (bar.open if bar is not None and bar.open else None) or (daily["open"] if daily else None),
                           "high": (bar.high if bar is not None and bar.high else None) or (daily["high"] if daily else None),
                           "low": (bar.low if bar is not None and bar.low else None) or (daily["low"] if daily else None),
                           "volume": (bar.volume if bar is not None and bar.volume else None) or (daily["volume"] if daily else None),
                           "oi": daily["oi"] if daily else None, "tick_time": None,
                           "session_date": daily["session_date"].isoformat() if daily else None}
                message = last_session.closed_tick(key, symbols[key], payload, source="dhan_quote_and_daily_bar")
                await websocket.send_json(message)
                if message["ltp"] is not None:
                    await asyncio.to_thread(_snapshot_db, "save", sid, symbols[key], dict(payload), daily["session_date"] if daily else None)
            await monitor                                   # keep the socket for pings only; nothing is subscribed
            return
        await websocket.send_json({"type": "status", "status": "connecting", "message": "Market open, waiting for the first tick."})
        for key, bar in snapshot.items():
            await websocket.send_json(tick_message(key, bar))
        first_tick = time.monotonic()
        got_tick = False
        while True:
            try:
                event = await asyncio.wait_for(events.get(), timeout=15 if not got_tick else None)
            except asyncio.TimeoutError:
                reason = ("contract expired or not found: " + ", ".join(expired)) if expired else (
                    "subscription accepted but no packets (contract may not be trading, or Dhan data access is not enabled for MCX)")
                logger.warning("mcx_no_ticks_after_15s reason=%s", reason)
                await websocket.send_json({"type": "status", "status": "no_data", "reason": reason, "message": "Feed not receiving data: " + reason})
                got_tick = True                             # report once; ticks that arrive later still flow
                continue
            kind = event["type"]
            if kind == "status":
                await websocket.send_json({"type": "status", "status": event["status"], "message": event.get("message")})
            elif kind == "previous_close":
                value = event.get("previous_close")
                if isinstance(value, Decimal) and value > 0:
                    previous_closes[event["instrument_id"]] = value
            elif kind == "error":
                await websocket.send_json({"type": "status", "status": "unavailable", "reason": "auth" if event.get("status_code") in (401, 403) else "upstream", "message": "Feed not receiving data: " + str(event["message"])})
                await websocket.close(code=_dhan_feed_close_code(event.get("status_code"), "commodity_upstream_rejected"))
                return
            elif kind == "tick":
                key, bar = event["instrument_id"], event["bar"]
                if key not in symbols:
                    continue
                if not got_tick:
                    got_tick = True
                    await websocket.send_json({"type": "status", "status": "active", "message": None})
                moment = time.monotonic()
                if moment - last_sent.get(key, 0.0) < 0.4:  # at most ~2.5 updates/second per contract
                    continue
                last_sent[key] = moment
                await websocket.send_json(tick_message(key, bar))
    except (asyncio.CancelledError, WebSocketDisconnect):
        pass
    finally:
        monitor.cancel()
        if pump_task is not None:
            pump_task.cancel()


@router.websocket("/universe/stream")
async def dhan_universe_quote_stream(
    websocket: WebSocket,
    db: Session = Depends(get_db),
) -> None:
    """Live ticks for every Dhan-mapped NSE instrument (the Market watch terminal). Same hub, session
    checks, throttling and message format as a watchlist stream."""
    try:
        await _dhan_quote_stream(websocket, None, db)
    except WebSocketDisconnect:
        pass


async def _dhan_quote_stream(
    websocket: WebSocket,
    watchlist_id: UUID | None,
    db: Session,
) -> None:
    """``watchlist_id=None`` streams the whole Indian universe instead of one watchlist."""
    await websocket.accept()
    logger.info("ws_client_accepted route=watchlist_stream watchlist_id=%s", watchlist_id)
    allowed_origin = _websocket_origin_allowed("watchlist_stream", websocket)
    if not allowed_origin:
        reason = "Watchlist WebSocket origin rejected"
        logger.warning(
            "ws_close code=4403 site=watchlist_stream_origin_rejected reason=%s "
            "origin=%r configured_allowlist=%r",
            reason,
            websocket.headers.get("origin"),
            settings.allowed_origins,
        )
        await websocket.close(code=4403, reason=reason)
        return
    raw_token = websocket.cookies.get("session_token")
    active_session = (
        db.scalar(
            select(UserSession)
            .where(
                UserSession.token_hash == hash_token(raw_token),
                UserSession.revoked_at.is_(None),
            )
            .options(selectinload(UserSession.user))
        )
        if raw_token
        else None
    )
    expires_at = active_session.expires_at if active_session is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if active_session is None or expires_at <= datetime.now(timezone.utc):
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Sign in again to use the live feed.",
        })
        await websocket.close(code=4401)
        return
    if (
        not active_session.user.email_verified
        or not active_session.user.two_factor_enabled
        or not active_session.two_factor_verified
    ):
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Verify this session before using broker market data.",
        })
        reason = "Watchlist stream session verification required"
        logger.warning(
            "ws_close code=4403 site=watchlist_stream_session_verification_required reason=%s",
            reason,
        )
        await websocket.close(code=4403, reason=reason)
        return
    if _default_market_data_source(db, active_session.user_id) != "dhan":
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Select Dhan as the market-data source to use this feed.",
        })
        await websocket.close(code=4404)
        return

    watchlist = (
        db.scalar(
            select(Watchlist).where(
                Watchlist.id == watchlist_id,
                Watchlist.user_id == active_session.user_id,
            )
        )
        if watchlist_id is not None
        else "universe"
    )
    if watchlist is None:
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Selected watchlist is unavailable.",
        })
        await websocket.close(code=4404)
        return
    credential = db.scalar(
        select(BrokerCredential).where(
            BrokerCredential.user_id == active_session.user_id,
            BrokerCredential.broker == "dhan",
        )
    )
    if credential is None:
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Connect Dhan on the Brokers page to enable live market data.",
        })
        await websocket.close(code=4404)
        return

    active_user_id = active_session.user_id
    # end the request session's read transaction: a long-lived stream must not pin a pooled Postgres connection
    # for its whole life (enough open tabs exhausted the pool and stalled other requests for ~20 s); later work uses its own sessions
    db.commit()
    adapter = DhanAdapter()
    current_market_instrument_ids: set[str] = set()
    current_market_security_ids: dict[str, str] = {}
    current_market_symbols: dict[str, str] = {}

    def _resolve_subscriptions_sync(
        detail_id: UUID | None,
    ) -> tuple[dict[str, tuple[str, str]], int, int, set[str], dict[str, str], dict[str, str]]:
        from sqlalchemy.orm import Session as WorkerSession

        with WorkerSession(engine) as worker_db:
            entry_ids = (
                (
                    _universe_instrument_ids(worker_db)
                    # the Nifty 500 default plus whatever the caller searched for and added themselves, so an
                    # added symbol outside the default still gets live ticks instead of sitting there stale
                    | set(worker_db.scalars(
                        select(WatchlistInstrument.instrument_id).where(WatchlistInstrument.user_id == active_user_id)
                    ))
                    | set(worker_db.scalars(
                        select(MarketWatchExtra.instrument_id).where(MarketWatchExtra.user_id == active_user_id)
                    ))
                )
                if watchlist_id is None
                else set(
                    worker_db.scalars(
                        select(WatchlistInstrument.instrument_id).where(
                            WatchlistInstrument.watchlist_id == watchlist_id,
                            WatchlistInstrument.user_id == active_user_id,
                        )
                    ).all()
                )
            )
            broker_rows = worker_db.scalars(
                select(BrokerMirror).where(
                    BrokerMirror.user_id == active_user_id,
                    BrokerMirror.quantity != 0,
                    (
                        (BrokerMirror.kind == "holding")
                        | (
                            (BrokerMirror.kind == "position")
                            & (
                                BrokerMirror.position_type.is_(None)
                                | (BrokerMirror.position_type != "CLOSED")
                            )
                        )
                    ),
                )
            ).all()
            for broker_row in broker_rows:
                if (
                    broker_row.kind == "position"
                    and (broker_row.product or "").strip().upper() == "CNC"
                    and broker_row.quantity < 0
                ):
                    continue
                if not broker_row.security_id:
                    continue
                portfolio_mappings = worker_db.scalars(
                    select(InstrumentProviderIdentifier).where(
                        InstrumentProviderIdentifier.provider == adapter.slug,
                        InstrumentProviderIdentifier.is_verified.is_(True),
                        (
                            InstrumentProviderIdentifier.provider_instrument_id
                            == broker_row.security_id
                        )
                        | InstrumentProviderIdentifier.provider_instrument_id.like(
                            f"{broker_row.security_id}|%"
                        ),
                    )
                ).all()
                normalized_symbol = (
                    broker_row.symbol.strip().upper().removesuffix("-EQ")
                )
                for portfolio_mapping in portfolio_mappings:
                    portfolio_instrument = worker_db.get(
                        Instrument, portfolio_mapping.instrument_id
                    )
                    if (
                        portfolio_instrument is not None
                        and portfolio_instrument.symbol.strip().upper().removesuffix("-EQ")
                        == normalized_symbol
                        and portfolio_mapping.provider_symbol.strip().upper().removesuffix("-EQ")
                        == normalized_symbol
                    ):
                        entry_ids.add(portfolio_instrument.id)
            if detail_id is not None:
                entry_ids.add(detail_id)
            instruments = worker_db.scalars(
                select(Instrument)
                .where(Instrument.id.in_(entry_ids))
                .options(selectinload(Instrument.provider_identifiers))
            ).all() if entry_ids else []
            subscriptions: dict[str, tuple[str, str]] = {}
            resolved_instrument_ids: set[str] = set()
            resolved_security_ids: dict[str, str] = {}
            resolved_symbols: dict[str, str] = {}
            supported_count = 0
            open_count = 0
            session_now = datetime.now(timezone.utc)
            session_now_ist = session_now.astimezone(ZoneInfo("Asia/Kolkata"))
            for instrument in instruments:
                session_state = _market_session_state(instrument, session_now)
                mapping = next(
                    (
                        item
                        for item in instrument.provider_identifiers
                        if item.provider == adapter.slug and item.is_verified
                    ),
                    None,
                )
                mapping_value = (
                    mapping.provider_instrument_id if mapping is not None else "none"
                )
                mapping_segment = (
                    mapping.provider_instrument_id.rsplit("|", maxsplit=1)[-1]
                    if mapping is not None and "|" in mapping.provider_instrument_id
                    else None
                )
                if session_state == "unknown":
                    logger.warning(
                        "Watchlist market session unknown; counts_as_open=false "
                        "symbol=%s exchange=%s country=%s evaluated_at_utc=%s",
                        instrument.symbol,
                        instrument.venue,
                        instrument.country,
                        session_now.isoformat(),
                    )
                supported_mapping_segments = {
                    "NSE_EQ",
                    "NSE_FNO",
                    "NSE_CURRENCY",
                    "BSE_EQ",
                    "BSE_FNO",
                    "BSE_CURRENCY",
                    "MCX_COMM",
                }
                mapping_has_supported_segment = (
                    mapping_segment in supported_mapping_segments
                )
                if (
                    instrument.country.upper() != "IN"
                    or instrument.currency.upper() != "INR"
                    or (
                        instrument.asset_class != "equity"
                        and not mapping_has_supported_segment
                    )
                    or instrument.is_synthetic
                ):
                    logger.info(
                        "watchlist_instrument_session symbol=%s exchange=%s "
                        "provider_mapping=%s mapping_segment=%s session_state=%s "
                        "supported=false evaluated_at_utc=%s evaluated_at_ist=%s",
                        instrument.symbol,
                        instrument.venue,
                        mapping_value,
                        mapping_segment,
                        session_state,
                        session_now.isoformat(),
                        session_now_ist.isoformat(),
                    )
                    continue
                supported_count += 1
                if session_state != "open":
                    logger.info(
                        "watchlist_instrument_session symbol=%s exchange=%s "
                        "provider_mapping=%s mapping_segment=%s session_state=%s "
                        "supported=true evaluated_at_utc=%s evaluated_at_ist=%s",
                        instrument.symbol,
                        instrument.venue,
                        mapping_value,
                        mapping_segment,
                        session_state,
                        session_now.isoformat(),
                        session_now_ist.isoformat(),
                    )
                    continue
                open_count += 1
                if mapping is None:
                    if instrument.asset_class != "equity":
                        continue
                    mapping_values = adapter.find_verified_equity_mapping(
                        instrument.symbol,
                        instrument.venue,
                    )
                    if mapping_values is None:
                        logger.info(
                            "watchlist_instrument_session symbol=%s exchange=%s "
                            "provider_mapping=none session_state=%s supported=true "
                            "evaluated_at_utc=%s evaluated_at_ist=%s",
                            instrument.symbol,
                            instrument.venue,
                            session_state,
                            session_now.isoformat(),
                            session_now_ist.isoformat(),
                        )
                        continue
                    security_id, exchange_segment = mapping_values
                    owner = worker_db.scalar(
                        select(InstrumentProviderIdentifier.instrument_id).where(
                            InstrumentProviderIdentifier.provider == adapter.slug,
                            InstrumentProviderIdentifier.provider_instrument_id.in_(
                                dhan_provider_id_variants(security_id, exchange_segment)
                            ),
                            InstrumentProviderIdentifier.instrument_id != instrument.id,
                        )
                    )
                    if owner is not None:
                        logger.info(
                            "watchlist_instrument_session symbol=%s exchange=%s "
                            "provider_mapping=conflict session_state=%s supported=true "
                            "evaluated_at_utc=%s evaluated_at_ist=%s",
                            instrument.symbol,
                            instrument.venue,
                            session_state,
                            session_now.isoformat(),
                            session_now_ist.isoformat(),
                        )
                        continue
                    mapping = InstrumentProviderIdentifier(
                        instrument_id=instrument.id,
                        provider=adapter.slug,
                        provider_instrument_id=dhan_provider_instrument_id(security_id, exchange_segment),
                        provider_symbol=instrument.symbol,
                        is_verified=True,
                        last_seen_at=datetime.now(timezone.utc),
                    )
                    instrument.provider_identifiers.append(mapping)
                    worker_db.add(mapping)
                    mapping_value = mapping.provider_instrument_id
                else:
                    exchange_segment = mapping_segment or (
                        "NSE_EQ"
                        if instrument.venue.upper() in {"NSE", "XNSE"}
                        else "BSE_EQ"
                    )
                if exchange_segment not in supported_mapping_segments:
                    continue
                mapping.last_seen_at = datetime.now(timezone.utc)
                subscriptions[str(instrument.id)] = (
                    exchange_segment,
                    mapping.provider_instrument_id,
                )
                resolved_instrument_ids.add(str(instrument.id))
                resolved_security_ids[str(instrument.id)] = (
                    mapping.provider_instrument_id.partition("|")[0]
                )
                resolved_symbols[str(instrument.id)] = instrument.symbol
                logger.info(
                    "watchlist_instrument_session symbol=%s exchange=%s "
                    "provider_mapping=%s mapping_segment=%s session_state=%s "
                    "supported=true evaluated_at_utc=%s evaluated_at_ist=%s",
                    instrument.symbol,
                    instrument.venue,
                    mapping_value,
                    mapping_segment,
                    session_state,
                    session_now.isoformat(),
                    session_now_ist.isoformat(),
                )
            worker_db.commit()
            if len(subscriptions) > 5000:
                raise HTTPException(
                    status_code=422,
                    detail="Dhan supports at most 5000 instruments on one connection.",
                )
            return (
                subscriptions,
                supported_count,
                open_count,
                resolved_instrument_ids,
                resolved_security_ids,
                resolved_symbols,
            )

    async def resolve_subscriptions(
        detail_id: UUID | None,
    ) -> tuple[dict[str, tuple[str, str]], int, int]:
        (
            subscriptions,
            supported_count,
            open_count,
            instrument_ids,
            security_ids,
            symbols,
        ) = await asyncio.to_thread(_resolve_subscriptions_sync, detail_id)
        current_market_instrument_ids.clear()
        current_market_instrument_ids.update(instrument_ids)
        current_market_security_ids.clear()
        current_market_security_ids.update(security_ids)
        current_market_symbols.clear()
        current_market_symbols.update(symbols)
        return subscriptions, supported_count, open_count

    def valid_detail_id(value: Any) -> UUID | None:
        if value in (None, ""):
            return None
        try:
            return UUID(str(value))
        except ValueError:
            return None

    client_messages_sent = 0

    async def send_status(
        status: str,
        message: str | None = None,
        last_snapshot_at: datetime | None = None,
        feed_health: dict[str, Any] | None = None,
    ) -> None:
        nonlocal client_messages_sent
        try:
            await websocket.send_json({
                "type": "status",
                "status": status,
                "message": message,
                "feed_health": (
                    feed_health
                    if feed_health is not None
                    else dhan_live_feed_hub.health("ticker")
                ),
                "last_snapshot_at": (
                    _utc(last_snapshot_at).isoformat()
                    if last_snapshot_at is not None
                    else None
                ),
            })
        except WebSocketDisconnect:
            return
        client_messages_sent += 1

    def _watchlist_snapshot_time_sync() -> datetime | None:
        from sqlalchemy.orm import Session as WorkerSession

        with WorkerSession(engine) as worker_db:
            instrument_ids = (
                list(
                    _universe_instrument_ids(worker_db)
                    | set(worker_db.scalars(
                        select(WatchlistInstrument.instrument_id).where(WatchlistInstrument.user_id == active_user_id)
                    ))
                    | set(worker_db.scalars(
                        select(MarketWatchExtra.instrument_id).where(MarketWatchExtra.user_id == active_user_id)
                    ))
                )
                if watchlist_id is None
                else worker_db.scalars(
                    select(WatchlistInstrument.instrument_id).where(
                        WatchlistInstrument.watchlist_id == watchlist_id,
                        WatchlistInstrument.user_id == active_user_id,
                    )
                ).all()
            )
            if not instrument_ids:
                return None
            return worker_db.scalar(
                select(func.max(MarketQuote.retrieved_at)).where(
                    MarketQuote.instrument_id.in_(instrument_ids)
                )
            )

    async def watchlist_snapshot_time() -> datetime | None:
        return await asyncio.to_thread(_watchlist_snapshot_time_sync)

    def _watchlist_market_open_sync(instrument_ids: list[str]) -> bool:
        from sqlalchemy.orm import Session as WorkerSession

        with WorkerSession(engine) as worker_db:
            instruments = worker_db.scalars(
                select(Instrument).where(
                    Instrument.id.in_([UUID(value) for value in instrument_ids])
                )
            ).all()
            return any(
                _market_session_state(instrument) == "open"
                for instrument in instruments
            )

    async def watchlist_market_open(instrument_ids: list[str]) -> bool:
        return await asyncio.to_thread(_watchlist_market_open_sync, instrument_ids)

    try:
        initial_subscriptions, supported_count, open_count = await resolve_subscriptions(None)
    except HTTPException:
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "This watchlist exceeds Dhan's 5000-instrument connection limit.",
        })
        await websocket.close(code=4404)
        return
    if not initial_subscriptions:
        logger.info(
            "watchlist_market_session_summary supported_count=%d open_count=%d "
            "initial_subscriptions=%d",
            supported_count,
            open_count,
            len(initial_subscriptions),
        )
        status = "market_closed" if supported_count and not open_count else "unavailable"
        message = (
            "Market closed - live feed resumes at 09:15 IST"
            if status == "market_closed"
            else "No eligible Dhan-mapped instruments are in this watchlist."
        )
        await send_status(
            status,
            message,
            await watchlist_snapshot_time() if status == "market_closed" else None,
        )
        await websocket.close(
            code=1000,
            reason="Market closed" if status == "market_closed" else "No eligible subscriptions",
        )
        return

    try:
        tokens = await asyncio.to_thread(
            _fresh_dhan_tokens_worker, active_user_id, adapter
        )
    except HTTPException:
        await websocket.send_json({
            "type": "status",
            "status": "unavailable",
            "message": "Reconnect Dhan on the Brokers page to renew its session.",
        })
        await websocket.close(code=4401)
        return

    logger.info("dhan_credentials_resolved route=watchlist_stream")
    group_id = str(uuid4())
    dhan_live_feed_hub._owner_ids["ticker"] = active_user_id
    try:
        feed_queue = await dhan_live_feed_hub.join(
            "ticker",
            group_id,
            initial_subscriptions,
            tokens["access_token"],
            tokens,
            # The hub drops the oldest message when a client queue is full. 128 could not hold one second of
            # ticks for a full market, so whole stocks' updates were lost and their prices lagged.
            queue_size=UNIVERSE_STREAM_QUEUE_SIZE if watchlist_id is None else WATCHLIST_STREAM_QUEUE_SIZE,
        )
    except BrokerAdapterError as error:
        await send_status("unavailable", str(error))
        reason = "Watchlist Dhan subscription rejected"
        logger.warning(
            "ws_close code=4403 site=watchlist_dhan_subscription_rejected reason=%s error=%s",
            reason,
            str(error),
        )
        await websocket.close(code=4403, reason=reason)
        return

    logger.info(
        "Dhan watchlist subscription registered watchlist_id=%s instruments=%d "
        "backend_websocket_route=/api/v1/market-data/watchlists/%s/stream "
        "upstream_url=wss://api-feed.dhan.co?version=2&token=[REDACTED]"
        "&clientId=[REDACTED]&authType=2",
        watchlist_id,
        len(initial_subscriptions),
        watchlist_id,
    )
    stream_task = asyncio.current_task()
    client_exit_reason = "handler_completed"
    market_closed_status_sent = False
    active_detail_id: UUID | None = None
    feed_previous_closes: dict[str, Decimal] = {}
    last_price_push_at: dict[str, float] = {}
    last_aggregate_push_at = 0.0

    async def monitor_client() -> None:
        nonlocal client_exit_reason
        nonlocal market_closed_status_sent
        nonlocal client_messages_sent
        nonlocal active_detail_id
        try:
            while True:
                message = await websocket.receive_text()
                if message == "ping":
                    market_is_open = (
                        await watchlist_market_open(list(current_market_instrument_ids))
                        if current_market_instrument_ids
                        else False
                    )
                    if current_market_instrument_ids and not market_is_open:
                        if not market_closed_status_sent:
                            await send_status(
                                "market_closed",
                                "Market closed - live feed resumes at 09:15 IST",
                                await watchlist_snapshot_time(),
                            )
                            market_closed_status_sent = True
                            await dhan_live_feed_hub.update(
                                "ticker", group_id, {}
                            )
                    elif market_closed_status_sent and market_is_open:
                        desired, _valid_count, _open_count = await resolve_subscriptions(
                            active_detail_id
                        )
                        if desired:
                            await dhan_live_feed_hub.update(
                                "ticker", group_id, desired
                            )
                            market_closed_status_sent = False
                    continue
                try:
                    payload = json.loads(message)
                except json.JSONDecodeError:
                    logger.warning("Dhan watchlist stream received invalid client JSON")
                    continue
                if not isinstance(payload, dict) or payload.get("type") != "subscriptions":
                    continue
                detail_id = valid_detail_id(payload.get("detail_instrument_id"))
                active_detail_id = detail_id
                try:
                    desired, valid_count, open_count = await resolve_subscriptions(detail_id)
                except HTTPException:
                    client_exit_reason = "subscription_limit"
                    await websocket.send_json({
                        "type": "status",
                        "status": "unavailable",
                        "message": "This watchlist exceeds Dhan's 5000-instrument connection limit.",
                    })
                    client_messages_sent += 1
                    await websocket.close(code=4404)
                    if stream_task is not None:
                        stream_task.cancel()
                    return
                if not desired:
                    status = "market_closed" if valid_count and not open_count else "unavailable"
                    await send_status(
                        status,
                        (
                            "Market closed - live feed resumes at 09:15 IST"
                            if status == "market_closed"
                            else "No eligible Dhan-mapped instruments are selected."
                        ),
                        await watchlist_snapshot_time() if status == "market_closed" else None,
                    )
                    await websocket.close(
                        code=1000,
                        reason=(
                            "Market closed"
                            if status == "market_closed"
                            else "No eligible subscriptions"
                        ),
                    )
                    client_exit_reason = (
                        "market_closed" if status == "market_closed"
                        else "no_eligible_subscriptions"
                    )
                    if stream_task is not None:
                        stream_task.cancel()
                    return
                await dhan_live_feed_hub.update("ticker", group_id, desired)
        except WebSocketDisconnect:
            client_exit_reason = "client_disconnect"
            if stream_task is not None:
                stream_task.cancel()

    client_monitor = asyncio.create_task(monitor_client())

    async def log_watchlist_counters() -> None:
        nonlocal client_messages_sent
        while True:
            await asyncio.sleep(10)
            logger.info(
                "Dhan watchlist delivery counter C_messages_sent_per_client "
                "watchlist_id=%s count=%d",
                watchlist_id,
                client_messages_sent,
            )
            client_messages_sent = 0

    client_counter_task = asyncio.create_task(log_watchlist_counters())
    universe_cache: dict[str, tuple[Instrument, PriorCloseValue | None, date | None]] = {}
    # Market watch universe: the newest tick of every stock is kept here and all of them are sent together once a
    # second, on the second, so every stock in the list updates at the same moment and none is skipped.
    universe_pending: dict[str, HistoricalBar] = {}
    universe_health: dict[str, Any] | None = None
    universe_unknown: set[str] = set()   # ids the database does not have; not looked up again every second
    next_universe_send = math.floor(time.time()) + 1.0

    async def send_universe_batch() -> None:
        nonlocal universe_pending, client_messages_sent, market_closed_status_sent
        batch, universe_pending = universe_pending, {}
        if not batch:
            return
        missing = [iid for iid in batch if iid not in universe_cache and iid not in universe_unknown]
        if missing:
            universe_cache.update(await asyncio.to_thread(_load_universe_fast_cache_sync, missing))
            universe_unknown.update(iid for iid in missing if iid not in universe_cache)
        text, sent, closed = await asyncio.to_thread(
            _universe_batch_json, batch, universe_cache, dict(feed_previous_closes),
            current_market_security_ids, universe_health,
        )
        if sent:
            await websocket.send_text(text)
            client_messages_sent += 1
        elif closed and not market_closed_status_sent:
            await send_status("market_closed", "Market closed - live feed resumes at 09:15 IST")
            market_closed_status_sent = True

    try:
        while True:
            if watchlist_id is None:
                wait = next_universe_send - time.time()
                if wait <= 0:
                    next_universe_send = math.floor(time.time()) + 1.0
                    try:
                        await send_universe_batch()
                    except WebSocketDisconnect:
                        raise
                    except Exception:
                        logger.exception("Market watch batch send failed stocks=%d", len(universe_pending))
                    continue
                try:
                    event = await asyncio.wait_for(feed_queue.get(), wait)
                except TimeoutError:
                    continue
            else:
                event = await feed_queue.get()
            if event["type"] == "status":
                if market_closed_status_sent:
                    # the shared hub keeps reconnecting after the close; its connecting/reconnecting
                    # must not overwrite this client's "market closed" (cleared when the market reopens)
                    continue
                await send_status(
                    event["status"],
                    feed_health=event.get("feed_health"),
                )
                continue
            if event["type"] == "previous_close":
                previous_close = event.get("previous_close")
                if isinstance(previous_close, Decimal):
                    feed_previous_closes[event["instrument_id"]] = previous_close
                continue
            if event["type"] == "error":
                client_exit_reason = "upstream_error"
                await send_status(
                    "unavailable",
                    event["message"],
                    feed_health=event.get("feed_health"),
                )
                reason = event["message"][:120]
                close_code = _dhan_feed_close_code(
                    event.get("status_code"), "watchlist_upstream_http_rejected"
                )
                logger.warning(
                    "ws_close code=%s site=watchlist_upstream_http_rejected reason=%s",
                    close_code,
                    reason,
                )
                await websocket.close(
                    code=close_code,
                    reason=reason,
                )
                return
            if event["type"] != "tick":
                continue
            instrument_id = event["instrument_id"]
            bar = event["bar"]
            if instrument_id not in current_market_instrument_ids:
                continue
            tick_now = time.monotonic()
            price_interval = settings.watchlist_price_update_interval_ms / 1000
            aggregate_interval = settings.watchlist_aggregate_update_interval_ms / 1000
            push_price = (
                tick_now - last_price_push_at.get(instrument_id, 0.0)
                >= (1.0 if watchlist_id is None else price_interval)
            )
            push_aggregates = tick_now - last_aggregate_push_at >= aggregate_interval
            if watchlist_id is None:
                # Market watch universe: keep only the newest tick per stock; send_universe_batch turns them into
                # quotes in memory (no DB, no portfolio summary) and sends them in one message each second.
                # The hub saves ticks and the latest quote in batches.
                held = universe_pending.get(instrument_id)
                if held is None or bar.timestamp >= held.timestamp:
                    universe_pending[instrument_id] = bar
                universe_health = event.get("feed_health") or universe_health
                continue
            if not push_price and not push_aggregates:
                continue
            instrument_symbol = current_market_symbols.get(instrument_id, instrument_id)
            try:
                processed = await asyncio.to_thread(
                    _process_stream_tick,
                    instrument_id,
                    active_user_id,
                    bar,
                    quote_source="dhan_ws",
                    freshness_message="Live Dhan WebSocket quote packet received.",
                    watchlist=True,
                    feed_previous_close=feed_previous_closes.get(instrument_id),
                    include_portfolio_summary=push_aggregates,
                )
                instrument_symbol = processed["symbol"]
                if processed["market_closed"]:
                    if not market_closed_status_sent:
                        await send_status(
                            "market_closed",
                            "Market closed - live feed resumes at 09:15 IST",
                            processed["last_snapshot_at"],
                        )
                        market_closed_status_sent = True
                    continue
                response = processed["quote"]
                payload = {
                    "type": "tick" if push_price else "portfolio_values",
                    "feed_health": event.get("feed_health"),
                }
                if push_price:
                    last_price_push_at[instrument_id] = tick_now
                    payload.update({
                        "instrument_id": instrument_id,
                        "security_id": current_market_security_ids.get(instrument_id),
                        "quote": response.model_dump(mode="python"),
                    })
                if push_aggregates:
                    summary = processed["summary"]
                    dhan_summary = next(
                        (item for item in summary["brokers"] if item["source"] == "dhan"),
                        None,
                    )
                    field_metadata = {}
                    if dhan_summary:
                        for field, figure in dhan_summary["provenance"].items():
                            observations = [
                                *figure.get("quote_observations", []),
                                *figure.get("previous_close_observations", []),
                                *figure.get("mirror_observations", []),
                            ]
                            timestamps = [
                                item["timestamp"] for item in observations
                                if item.get("timestamp")
                            ]
                            field_metadata[field] = {
                                "basis": figure.get("description", figure.get("type", "unavailable")),
                                "provider_timestamp": max(timestamps) if timestamps else None,
                            }
                    payload["portfolio_values"] = {
                        "sequence": int(tick_now * 1000),
                        "provider_timestamp": bar.timestamp,
                        "basis": "derived_decimal",
                        "totals": summary["totals"],
                        "provenance": dhan_summary["provenance"] if dhan_summary else {},
                        "unavailable_reasons": (
                            dhan_summary["unavailable_reasons"] if dhan_summary else {}
                        ),
                        "field_metadata": field_metadata,
                        "rows": dhan_summary["stream_rows"] if dhan_summary else [],
                    }
                    last_aggregate_push_at = tick_now
                logger.debug(
                    "ws_send_attempt instrument=%s payload_keys=%s",
                    instrument_id,
                    list(payload),
                )
                await websocket.send_json(
                    jsonable_encoder(payload, custom_encoder={Decimal: str})
                )
                logger.debug("ws_send_ok instrument=%s", instrument_id)
                client_messages_sent += 1
            except WebSocketDisconnect:
                raise  # the client left mid-send: not an instrument failure
            except Exception as error:
                reason = f"{type(error).__name__}: {error}"[:240]
                failed_at = datetime.now(timezone.utc)
                logger.exception(
                    "Dhan watchlist instrument processing failed instrument_id=%s symbol=%s reason=%s",
                    instrument_id,
                    instrument_symbol,
                    reason,
                )
                dhan_live_feed_hub._feed_health["ticker"]["last_instrument_error"] = {
                    "instrument_id": instrument_id,
                    "symbol": instrument_symbol,
                    "reason": reason,
                    "failed_at": failed_at.isoformat(),
                }
                await websocket.send_json(jsonable_encoder({
                    "type": "instrument_error",
                    "instrument_id": instrument_id,
                    "symbol": instrument_symbol,
                    "reason": reason,
                    "provider_timestamp": bar.timestamp,
                    "failed_at": failed_at.isoformat(),
                    "feed_health": dhan_live_feed_hub.health("ticker"),
                }, custom_encoder={Decimal: str}))
    except WebSocketDisconnect:
        client_exit_reason = "client_disconnect"
        return
    except asyncio.CancelledError:
        if client_exit_reason == "handler_completed":
            client_exit_reason = "cancelled"
        return
    except BrokerReconnectRequired:
        client_exit_reason = "broker_reconnect_required"
        credential.expires_at = datetime.now(timezone.utc)
        db.commit()
        await send_status("unavailable")
        await websocket.close(code=4401)
    except (BrokerAdapterError, HTTPException):
        client_exit_reason = "broker_or_http_exception"
        await send_status("unavailable")
        await websocket.close(code=1011)
    except Exception:
        if client_exit_reason == "handler_completed":
            client_exit_reason = "exception"
        logger.exception(
            "Dhan watchlist stream handler failed exit_reason=%s",
            client_exit_reason,
        )
        raise
    finally:
        client_monitor.cancel()
        client_counter_task.cancel()
        try:
            await asyncio.gather(client_monitor, client_counter_task)
        except asyncio.CancelledError:
            pass
        await dhan_live_feed_hub.leave(
            "ticker",
            group_id,
            exit_reason=client_exit_reason,
        )


@router.get("/instruments/{instrument_id}/quote", response_model=QuoteResponse)
def latest_quote(
    instrument_id: UUID,
    refresh: bool = Query(default=False),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    instrument = _get_instrument(db, instrument_id)
    now = datetime.now(timezone.utc)
    stale_cache: tuple[MarketQuote, bool] | None = None
    active_providers = _providers(provider)
    # Internal callers (e.g. broker valuation fallback) pass no user and keep the
    # previous provider chain; source selection only applies to authenticated requests.
    selected_source = (
        _selected_market_data_source(db, _user.id, _available_market_data_sources(db, _user.id))
        if isinstance(_user, User)
        else None
    )
    selected_skips: list[ProviderAttemptResponse] = []
    last_completed_session = venue_last_completed_session(db, instrument, selected_source)
    if selected_source in SELECTED_SOURCE_EXCLUSIVE_PROVIDERS:
        selected_skips = [
            ProviderAttemptResponse(
                provider=item.name,
                outcome="skipped",
                reason="not_selected_source",
            )
            for item in active_providers
            if item.name != selected_source
        ]
        active_providers = [
            item for item in active_providers if item.name == selected_source
        ]
    unavailable_attempts = [
        ProviderAttemptResponse(
            provider=attempt["provider"],
            outcome="unavailable",
            reason=attempt["reason"],
        )
        for attempt in getattr(provider, "unavailable_providers", [])
    ]
    provider_attempts = sorted(
        unavailable_attempts,
        key=lambda attempt: (
            MARKET_DATA_FALLBACK_PRIORITY.index(attempt.provider)
            if attempt.provider in MARKET_DATA_FALLBACK_PRIORITY
            else len(MARKET_DATA_FALLBACK_PRIORITY)
        ),
    )
    fallback_reason = (
        provider_attempts[0].reason if provider_attempts else None
    )
    provider_attempts.extend(selected_skips)

    if (
        selected_source == "dhan"
        and _market_session_state(instrument, now) == "closed"
        and last_completed_session is not None
    ):
        stored_closes = db.scalars(
            select(MarketBar).where(
                MarketBar.instrument_id == instrument.id,
                MarketBar.interval == "1d",
                MarketBar.source == "dhan",
                MarketBar.is_synthetic.is_(False),
            ).order_by(MarketBar.retrieved_at.desc())
        ).all()
        official_close = next((bar for bar in stored_closes
            if is_official_session_close(bar, instrument, last_completed_session)
        ), None)
        if official_close is not None:
            official = _quote_response(
                instrument,
                official_close,
                freshness="fresh",
                freshness_message="Official Dhan session close; timestamp is when Dhan supplied the REST quote.",
                is_cached=True,
                is_verified=True,
                provider_request_status="succeeded",
                last_completed_session=last_completed_session,
            )
            observed_at = _utc(official_close.retrieved_at)
            close_as_of = official_session_close_at(instrument, last_completed_session)
            provider_attempts.append(ProviderAttemptResponse(provider="dhan", outcome="used", reason="stored_official_session_close"))
            return official.model_copy(update={
                "freshness": "fresh",
                "freshness_status": "session_close",
                "freshness_message": "Official Dhan close at 15:30 IST; the close retrieval time is recorded separately.",
                "is_current_session": False,
                "market_timestamp": close_as_of,
                "market_age_seconds": max(0.0, (now - close_as_of).total_seconds()),
                "as_of": close_as_of,
                "data_type": "daily_close",
                "price_source": "close",
                "close_pending": False,
                "session_state": "closed",
                "provider_attempts": provider_attempts,
                "bar": HistoricalBar(
                    timestamp=close_as_of, open=official_close.open, high=official_close.high,
                    low=official_close.low, close=official_close.close, volume=official_close.volume,
                ),
            })

    def record_lower_priority_skips(source: str) -> None:
        if source not in MARKET_DATA_FALLBACK_PRIORITY:
            return
        source_position = MARKET_DATA_FALLBACK_PRIORITY.index(source)
        attempted = {attempt.provider for attempt in provider_attempts}
        enabled_names = {active.name for active in active_providers}
        for lower_priority in MARKET_DATA_FALLBACK_PRIORITY[source_position + 1:]:
            if lower_priority in enabled_names and lower_priority not in attempted:
                provider_attempts.append(ProviderAttemptResponse(
                    provider=lower_priority,
                    outcome="skipped",
                    reason="higher_priority_provider_succeeded",
                ))
    if active_providers and active_providers[0].name == "angel_one":
        live_quote = db.scalar(
            select(MarketQuote).where(
                MarketQuote.instrument_id == instrument.id,
                MarketQuote.source == "angel_one_ws",
            )
        )
        live_mapping = next(
            (
                item for item in instrument.provider_identifiers
                if item.provider == "angel_one" and item.is_verified
            ),
            None,
        )
        if live_quote is not None:
            stale_cache = (live_quote, live_mapping is not None)
            _, _, evidence = classify_quote(
                live_quote, instrument, None, now, last_completed_session=last_completed_session
            )
            if not refresh and live_mapping is not None and evidence["quote_freshness_status"] in USABLE_FRESHNESS_STATUSES:
                return _quote_response(
                    instrument,
                    live_quote,
                    freshness="fresh",
                    freshness_message="Latest Angel One WebSocket tick is within the configured freshness window.",
                    is_cached=True,
                    is_verified=True,
                    provider_request_status="not_attempted",
                    last_completed_session=venue_last_completed_session(
                        db, instrument, live_quote.source
                    ),
                ).model_copy(update={
                    "provider_connection_status": "connected",
                    "feed_active": True,
                    "stream_status": "active",
                    "provider_attempts": provider_attempts,
                    "fallback_reason": fallback_reason,
                })
    dhan_snapshot_attempted = False
    if active_providers and active_providers[0].name == "dhan":
        dhan_quote, stale_dhan_quote = _dhan_snapshot_quote(
            db, instrument, _user, refresh=refresh, now=now
        )
        if dhan_quote is not None:
            if dhan_quote.freshness_status in USABLE_FRESHNESS_STATUSES:
                provider_attempts.append(ProviderAttemptResponse(
                    provider="dhan",
                    outcome="used",
                    reason=None,
                ))
                record_lower_priority_skips("dhan")
                return dhan_quote.model_copy(update={
                    "provider_attempts": provider_attempts,
                    "fallback_reason": fallback_reason,
                })
            provider_attempts.append(ProviderAttemptResponse(
                provider="dhan",
                outcome="stale",
                reason=dhan_quote.freshness_status,
            ))
            fallback_reason = fallback_reason or dhan_quote.freshness_status
            cached_dhan_quote = db.scalar(
                select(MarketQuote).where(
                    MarketQuote.instrument_id == instrument.id,
                    MarketQuote.source == dhan_quote.source,
                )
            )
            stale_cache = (
                (cached_dhan_quote, dhan_quote.is_verified)
                if cached_dhan_quote is not None
                else stale_dhan_quote
            )
            dhan_snapshot_attempted = dhan_quote.provider_request_status == "succeeded"
        else:
            stale_cache = stale_dhan_quote
    for active_provider in active_providers:
        if dhan_snapshot_attempted and active_provider.name == "dhan":
            continue
        if active_provider.is_mock and not instrument.is_synthetic:
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="skipped",
                reason="synthetic_provider_not_used_for_real_instrument",
            ))
            continue
        attempt_started = time.monotonic()
        breaker_reason = _provider_circuit_breaker.before_attempt(
            active_provider.name
        )
        if breaker_reason is not None:
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="skipped",
                reason=breaker_reason,
                reason_category=_reason_category(breaker_reason),
            ))
            fallback_reason = fallback_reason or breaker_reason
            continue
        provider_mapping = next(
            (
                item for item in instrument.provider_identifiers
                if item.provider == active_provider.name
            ),
            None,
        )
        cached_quote = db.scalar(
            select(MarketQuote).where(
                MarketQuote.instrument_id == instrument.id,
                MarketQuote.source == active_provider.name,
            )
        )
        if cached_quote is not None and (
            instrument.is_synthetic or not cached_quote.is_synthetic
        ):
            cache_age = (now - _utc(cached_quote.retrieved_at)).total_seconds()
            if not refresh and 0 <= cache_age <= settings.market_data_quote_freshness_seconds:
                price_age = (now - _utc(cached_quote.timestamp)).total_seconds()
                price_is_stale = price_age > settings.market_data_quote_freshness_seconds
                response = _quote_response(
                    instrument,
                    cached_quote,
                    freshness="stale" if price_is_stale else "fresh",
                    freshness_message=(
                        "Quote data is older than the configured freshness window."
                        if price_is_stale
                        else "Cached quote is within the configured freshness window."
                    ),
                    is_cached=True,
                    is_verified=provider_mapping.is_verified if provider_mapping else False,
                    provider_request_status="not_attempted",
                    last_completed_session=last_completed_session,
                )
                if response.freshness_status in {"live", "session_close", "unverified"}:
                    db.commit()
                    provider_attempts.append(ProviderAttemptResponse(
                        provider=active_provider.name,
                        outcome="used",
                        reason=(
                            "session_close"
                            if response.freshness_status == "session_close"
                            else None
                        ),
                    ))
                    record_lower_priority_skips(active_provider.name)
                    return response.model_copy(update={
                        "provider_attempts": provider_attempts,
                        "fallback_reason": fallback_reason,
                    })
                provider_attempts.append(ProviderAttemptResponse(
                    provider=active_provider.name,
                    outcome="stale",
                    reason=response.freshness_status,
                ))
                fallback_reason = fallback_reason or response.freshness_status
            stale_cache = stale_cache or (
                cached_quote,
                provider_mapping.is_verified if provider_mapping else False,
            )
        try:
            candidate, mapping = _resolve_provider_candidate(db, instrument, active_provider)
        except (MarketDataProviderError, TimeoutError, ValueError) as error:
            reason = (
                _safe_provider_error_code(error.code)
                if isinstance(error, MarketDataProviderError)
                else "instrument_mapping_failed"
            )
            unsupported = reason in {
                "instrument_not_found",
                "provider_symbol_unavailable",
                "invalid_instrument_mapping",
            }
            if not unsupported:
                _provider_circuit_breaker.record_failure(active_provider.name)
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="unsupported" if unsupported else "unavailable",
                reason=reason,
                reason_category=_reason_category(reason),
                http_status=(
                    error.status_code
                    if isinstance(error, MarketDataProviderError)
                    else None
                ),
                latency_ms=(time.monotonic() - attempt_started) * 1000,
            ))
            fallback_reason = fallback_reason or reason
            continue
        except Exception as error:
            db.rollback()
            reason = f"internal_error:{type(error).__name__}"
            logger.exception(
                "Unexpected market-data provider mapping failure; trying next provider.",
                extra={
                    "provider": active_provider.name,
                    "instrument_id": str(instrument.id),
                },
            )
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="unavailable",
                reason=reason,
                reason_category=ReasonCategory.INTERNAL_ERROR,
                http_status=getattr(active_provider, "last_response_status", None),
                latency_ms=(time.monotonic() - attempt_started) * 1000,
            ))
            fallback_reason = fallback_reason or reason
            continue
        if cached_quote is not None and stale_cache is not None:
            stale_cache = (stale_cache[0], mapping.is_verified)
        try:
            bar = HistoricalBar.model_validate(active_provider.get_latest_quote(candidate))
        except (MarketDataProviderError, TimeoutError, ValueError) as error:
            reason = (
                _safe_provider_error_code(error.code)
                if isinstance(error, MarketDataProviderError)
                else "provider_invalid_response"
            )
            if reason == "rate_limited":
                _provider_circuit_breaker.record_failure(
                    active_provider.name,
                    cooldown_seconds=30,
                )
            else:
                _provider_circuit_breaker.record_failure(active_provider.name)
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="unavailable",
                reason=reason,
                reason_category=_reason_category(reason),
                http_status=(
                    error.status_code
                    if isinstance(error, MarketDataProviderError)
                    else getattr(active_provider, "last_response_status", None)
                ),
                latency_ms=(time.monotonic() - attempt_started) * 1000,
            ))
            fallback_reason = fallback_reason or reason
            continue
        except Exception as error:
            db.rollback()
            reason = f"internal_error:{type(error).__name__}"
            logger.exception(
                "Unexpected market-data quote failure; trying next provider.",
                extra={
                    "provider": active_provider.name,
                    "instrument_id": str(instrument.id),
                },
            )
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="unavailable",
                reason=reason,
                reason_category=ReasonCategory.INTERNAL_ERROR,
                http_status=getattr(active_provider, "last_response_status", None),
                latency_ms=(time.monotonic() - attempt_started) * 1000,
            ))
            fallback_reason = fallback_reason or reason
            continue
        if active_provider.is_mock or candidate.is_synthetic:
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="unavailable",
                reason="synthetic_data_not_accepted",
            ))
            fallback_reason = fallback_reason or "synthetic_data_not_accepted"
            continue

        retrieved_at = datetime.now(timezone.utc)
        if cached_quote is None:
            cached_quote = MarketQuote(instrument_id=instrument.id, source=active_provider.name)
            db.add(cached_quote)
        cached_quote.timestamp = bar.timestamp
        cached_quote.open = bar.open
        cached_quote.high = bar.high
        cached_quote.low = bar.low
        cached_quote.close = bar.close
        cached_quote.volume = bar.volume
        cached_quote.retrieved_at = retrieved_at
        cached_quote.is_synthetic = active_provider.is_mock or candidate.is_synthetic
        price_is_stale = (
            retrieved_at - _utc(bar.timestamp)
        ).total_seconds() > settings.market_data_quote_freshness_seconds
        db.commit()
        db.refresh(cached_quote)
        response = _quote_response(
            instrument,
            cached_quote,
            freshness="stale" if price_is_stale else "fresh",
            freshness_message=(
                "Synthetic fallback quote; this is not a live market price."
                if cached_quote.is_synthetic
                else "Provider returned a quote older than the configured freshness window."
                if price_is_stale
                else f"Quote retrieved from {active_provider.name}."
            ),
            is_cached=False,
            is_verified=mapping.is_verified,
            provider_request_status="succeeded",
            last_completed_session=last_completed_session,
        )
        if response.freshness_status not in {"live", "session_close", "unverified"}:
            _provider_circuit_breaker.record_failure(active_provider.name)
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="stale",
                reason=response.freshness_status,
                reason_category=_reason_category(response.freshness_status),
                http_status=getattr(active_provider, "last_response_status", None),
                latency_ms=(time.monotonic() - attempt_started) * 1000,
            ))
            fallback_reason = fallback_reason or response.freshness_status
            stale_cache = (cached_quote, mapping.is_verified)
            continue
        _provider_circuit_breaker.record_success(active_provider.name)
        provider_attempts.append(ProviderAttemptResponse(
            provider=active_provider.name,
            outcome="used",
            reason=(
                "session_close"
                if response.freshness_status == "session_close"
                else "unverified_instrument_mapping"
                if response.freshness_status == "unverified"
                else None
            ),
            http_status=getattr(active_provider, "last_response_status", None),
            latency_ms=(time.monotonic() - attempt_started) * 1000,
            bars=1,
        ))
        record_lower_priority_skips(active_provider.name)
        return response.model_copy(update={
            "provider_attempts": provider_attempts,
            "provider_intervals_requested": [],
            "fallback_reason": fallback_reason,
        })

    db.rollback()
    if stale_cache is not None:
        cached_quote, is_verified = stale_cache
        return _quote_response(
            instrument,
            cached_quote,
            freshness="stale",
            freshness_message=(
                "All configured providers failed; showing the last cached quote, which may be stale."
            ),
            is_cached=True,
            is_verified=is_verified,
            provider_request_status="failed",
            last_completed_session=last_completed_session,
        ).model_copy(update={
            "provider_attempts": provider_attempts,
            "fallback_reason": fallback_reason or "all_providers_unavailable_or_stale",
        })
    raise HTTPException(
        status_code=503,
        detail={
            "message": "Quote is temporarily unavailable.",
            "provider_attempts": [
                attempt.model_dump() for attempt in provider_attempts
            ],
            "fallback_reason": fallback_reason or "all_providers_unavailable_or_stale",
        },
    )


def _quote_response(
    instrument: Instrument,
    quote: MarketQuote,
    *,
    freshness: Literal["fresh", "stale"],
    freshness_message: str,
    is_cached: bool,
    is_verified: bool,
    provider_request_status: Literal["succeeded", "not_attempted", "failed"],
    last_completed_session: date | None,
) -> QuoteResponse:
    now = datetime.now(timezone.utc)
    usable, reason, evidence = classify_quote(
        quote, instrument, None, now, last_completed_session=last_completed_session
    )
    resolution = resolve_market_price(
        instrument,
        price=quote.close,
        provider=quote.source,
        observed_at=quote.timestamp,
        now=now,
        is_official_close=(
            isinstance(quote, MarketBar)
            and is_official_session_close(quote, instrument)
        ),
        is_synthetic=quote.is_synthetic,
        close_pending=(
            isinstance(quote, MarketQuote)
            and quote.source in {"dhan", "dhan_ws"}
        ),
    )
    freshness_status = evidence["quote_freshness_status"]
    if (
        quote.source == "yfinance"
        and instrument.country.upper() == "IN"
        and is_verified
        and evidence["quote_data_type"] == "daily_close"
        and freshness_status == "historical"
        and _market_session_state(instrument, now) == "closed"
        and _is_current_market_session(instrument, quote.timestamp, now)
    ):
        freshness_status = "session_close"
        freshness_message = "EOD close from the last available NSE session; not a live quote."
    elif (
        quote.source in {"dhan", "dhan_ws"}
        and instrument.country.upper() == "IN"
        and _market_session_state(instrument, now) == "closed"
        and _is_current_market_session(instrument, quote.timestamp, now)
        and quote.timestamp.astimezone(ZoneInfo(instrument.timezone)).time() < datetime_time(15, 30)
    ):
        freshness_status = "delayed"
        freshness_message = (
            "last tick "
            + quote.timestamp.astimezone(ZoneInfo(instrument.timezone)).strftime("%H:%M:%S")
            + " · official close unavailable"
        )
    elif freshness_status == "session_close":
        freshness_message = (
            "Closing price from the last completed NSE session on "
            f"{evidence['quote_session_date']}; the market is closed, not a live quote."
        )
    elif freshness_status == FRESHNESS_PRIOR_CLOSE:
        freshness_message = (
            "Previous completed session close from "
            f"{evidence['quote_timestamp']}; it is not a live quote."
        )
    elif reason == "delayed_price":
        freshness_message = (
            "The venue session is open but the latest price is older than the freshness window."
        )
    elif reason == "last_completed_session_unavailable":
        freshness_message = (
            "The last completed NSE session could not be determined from stored bars; "
            "this price is not used for action."
        )
    elif reason == "session_state_unknown":
        freshness_message = (
            "Market session state cannot be determined; this price is not used for action."
        )
    elif reason == "historical_close_not_current":
        freshness_message = (
            "Daily-bar close only; this is historical data, not a current market quote."
        )
    elif reason == "unverified_provider_mapping":
        freshness_message = (
            "The observation is recent, but its provider instrument mapping is unverified."
        )
    elif reason == "future_dated_price":
        freshness_message = "The provider timestamp is in the future; this price is not usable."
    elif reason == "market_timestamp_unavailable":
        freshness_message = "The provider did not supply a market timestamp."
    elif (
        reason == "stale_price"
        and quote.source != "dhan"
        and "All configured providers failed" not in freshness_message
    ):
        freshness_message = "The market observation or retrieval is outside the freshness window."
    elif not usable and reason == "synthetic_price":
        freshness_message = "Synthetic data is not a current market price."

    return QuoteResponse(
        instrument_id=instrument.id,
        symbol=instrument.symbol,
        currency=instrument.currency,
        source=quote.source,
        retrieved_at=_utc(quote.retrieved_at),
        freshness="fresh" if usable else "stale",
        freshness_status=freshness_status,
        is_current_session=_is_current_market_session(
            instrument, quote.timestamp, now
        ),
        freshness_message=freshness_message,
        is_cached=is_cached,
        is_synthetic=quote.is_synthetic,
        is_verified=is_verified,
        provider_configured=True,
        provider_request_status=provider_request_status,
        market_timestamp=resolution["as_of"] or _utc(quote.timestamp),
        market_age_seconds=(
            max(0.0, (now - resolution["as_of"]).total_seconds())
            if resolution["as_of"] is not None
            else max(0.0, evidence["quote_timestamp_age_seconds"])
        ),
        data_type=evidence["quote_data_type"],
        delivery_mode=(
            "websocket_tick"
            if quote.source in {"dhan_ws", "angel_one_ws"}
            else "rest_snapshot"
            if quote.source == "dhan"
            else "on_demand_rest"
        ),
        stream_status="not_configured",
        provider=quote.source.removesuffix("_ws"),
        fetched_at=_utc(quote.retrieved_at),
        as_of=resolution["as_of"] or _utc(quote.timestamp),
        interval="quote",
        session_state=resolution["session_state"],
        price_source=resolution["source"],
        close_pending=resolution["close_pending"],
        bar=HistoricalBar(
            timestamp=resolution["as_of"] or _utc(quote.timestamp),
            open=quote.open,
            high=quote.high,
            low=quote.low,
            close=quote.close,
            volume=quote.volume,
        ),
    )


@router.post(
    "/instruments/{instrument_id}/history/sync",
    response_model=HistoryResponse,
)
def sync_history(
    instrument_id: UUID,
    start: datetime,
    end: datetime,
    background_tasks: BackgroundTasks,
    interval: BarInterval = Query(default="1d"),
    limit: int = Query(default=MAX_BARS, ge=1, le=MAX_BARS),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    _user: User = Depends(get_current_user),
    _csrf: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
):
    instrument = _get_instrument(db, instrument_id)
    interval = _canonical_interval(interval)
    start_utc, end_utc = _validate_range(interval, start, end)
    if instrument.is_synthetic:
        raise HTTPException(status_code=409, detail="Synthetic instruments cannot sync market history.")
    active_providers = _providers(provider)
    exclusive_source = _exclusive_selected_source(db, _user.id)
    breaker_owner = str(_user.id)
    if exclusive_source is not None:
        active_providers = [
            item for item in active_providers if item.name == exclusive_source
        ]
        if not active_providers:
            raise HTTPException(
                status_code=409,
                detail="The selected market data source is not available for history sync.",
            )
    selected_source = active_providers[0].name if active_providers else None
    cached_interval = "1d" if interval == "1d" else "1m"
    provider_attempts = [
        ProviderAttemptResponse(
            provider=attempt["provider"],
            outcome="unavailable",
            reason=attempt["reason"],
        )
        for attempt in getattr(provider, "unavailable_providers", [])
    ]

    def read_history(source: str | None) -> HistoryResponse:
        source_provider = next(
            (active for active in active_providers if active.name == source),
            None,
        )
        response = get_history(
            instrument_id=instrument_id,
            interval=interval,
            start=start_utc,
            end=end_utc,
            offset=0,
            limit=min(limit, MAX_BARS),
            _user=_user,
            provider=MarketDataProviderChain(
                [source_provider] if source_provider is not None else []
            ),
            db=db,
        )
        return response.model_copy(update={
            "provider_attempts": provider_attempts,
            "fallback_reason": next(
                (attempt.reason for attempt in provider_attempts if attempt.reason),
                None,
            ),
        })

    cached_query = (
        select(MarketBar)
        .where(
            MarketBar.instrument_id == instrument.id,
            MarketBar.interval == cached_interval,
            MarketBar.is_synthetic.is_(False),
            MarketBar.timestamp >= start_utc,
            MarketBar.timestamp < end_utc,
        )
    )
    if selected_source is not None:
        cached_query = cached_query.where(MarketBar.source == selected_source)
    else:
        cached_query = cached_query.where(MarketBar.source.is_(None))
    cached_bars = list(db.scalars(
        cached_query.order_by(MarketBar.timestamp)
        if interval == "1d"
        else cached_query.order_by(MarketBar.timestamp).limit(1)
    ))
    missing_ranges: list[tuple[datetime, datetime]] = []
    if interval == "1d" and cached_bars:
        cached_timestamps = sorted({
            _utc(bar.timestamp).replace(hour=0, minute=0, second=0, microsecond=0)
            for bar in cached_bars
        })
        if start_utc < cached_timestamps[0]:
            missing_ranges.append((start_utc, cached_timestamps[0]))
        for previous, current in zip(cached_timestamps, cached_timestamps[1:]):
            if current - previous > timedelta(days=3):
                missing_ranges.append((previous + timedelta(days=1), current))
        if cached_timestamps[-1] + timedelta(days=1) < end_utc:
            missing_ranges.append(
                (cached_timestamps[-1] + timedelta(days=1), end_utc)
            )
    elif cached_bars:
        missing_ranges.append((start_utc, end_utc))
    else:
        missing_ranges.append((start_utc, end_utc))

    if not missing_ranges:
        return read_history(selected_source)

    active_job_id = getattr(_history_sync_job_context, "job_id", None)
    if (
        background_tasks is not None
        and active_job_id is None
        and selected_source == "dhan"
        and interval != "1d"
        and end_utc - start_utc > timedelta(days=89)
    ):
        job_key = (instrument.id, cached_interval)
        with _history_sync_jobs_lock:
            existing_job_id = _history_sync_jobs_in_flight.get(job_key)
            if existing_job_id is None:
                job_id = str(uuid4())
                chunk_count = (int((end_utc - start_utc).total_seconds()) + 89 * 86400 - 1) // (89 * 86400)
                _history_sync_jobs[job_id] = {
                    "id": job_id,
                    "instrument_id": str(instrument.id),
                    "interval": cached_interval,
                    "provider_interval": cached_interval,
                    "status": "queued",
                    "chunks_completed": 0,
                    "chunks_total": chunk_count,
                    "bars_fetched": 0,
                    "current_window": None,
                    "error": None,
                    "owner_id": str(_user.id),
                }
                _history_sync_jobs_in_flight[job_key] = job_id
                background_tasks.add_task(
                    _run_history_sync_job,
                    job_id,
                    instrument.id,
                    _user.id,
                    start_utc,
                    end_utc,
                    cached_interval,
                    MAX_DHAN_1M_BACKFILL_BARS if cached_interval == "1m" else limit,
                )
            else:
                job_id = existing_job_id
        with _history_sync_jobs_lock:
            job_snapshot = dict(_history_sync_jobs[job_id])
        job_snapshot.pop("owner_id", None)
        return read_history(selected_source).model_copy(update={
            "sync_job": job_snapshot,
            "provider_intervals_requested": [cached_interval],
        })

    selected_provider: MarketDataProvider | None = None
    selected_candidate: InstrumentCandidate | None = None
    validated_bars: list[HistoricalBar] = []
    provider_failures: list[dict[str, str]] = []
    supported_provider_attempted = False
    for active_provider in active_providers:
        fetch_interval = "1d" if interval == "1d" else "1m"
        fetch_limit = limit if interval == "1d" else max(limit, MAX_DHAN_1M_CHUNK_BARS if active_provider.name == "dhan" else limit)
        limitation = _provider_history_limitation(
            active_provider.name, fetch_interval, start_utc
        )
        if limitation is not None:
            provider_failures.append({
                "provider": active_provider.name,
                "reason": limitation,
            })
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="unsupported",
                reason=limitation,
                reason_category=ReasonCategory.UNSUPPORTED_INTERVAL_OR_LOOKBACK,
            ))
            continue
        supported_provider_attempted = True
        breaker_reason = _provider_circuit_breaker.before_attempt(
            active_provider.name, owner=breaker_owner
        )
        if breaker_reason is not None:
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="skipped",
                reason=breaker_reason,
                reason_category=_reason_category(breaker_reason),
            ))
            provider_failures.append({
                "provider": active_provider.name,
                "reason": breaker_reason,
            })
            continue
        attempted_at = datetime.now(timezone.utc)
        attempt_started = time.monotonic()
        provider_http_diagnostics = getattr(
            active_provider, "last_http_diagnostics", None
        )
        if isinstance(provider_http_diagnostics, list):
            provider_http_diagnostics.clear()
        response_status = None
        safe_error = None
        provider_rows_returned = [0]
        no_new_bars = False
        try:
            candidate, _mapping = _resolve_provider_candidate(db, instrument, active_provider)
            provider_bars: list[HistoricalBar] = []
            provider_ranges = (
                missing_ranges
                if active_provider.name == selected_source
                else [(start_utc, end_utc)]
            )
            if active_provider.name == "dhan" and fetch_interval != "1d":
                bounded_ranges: list[tuple[datetime, datetime]] = []
                for range_start, range_end in provider_ranges:
                    chunk_end = range_end
                    while chunk_end > range_start:
                        chunk_start = max(
                            range_start,
                            chunk_end - timedelta(days=89),
                        )
                        bounded_ranges.append((chunk_start, chunk_end))
                        chunk_end = chunk_start
                provider_ranges = sorted(
                    bounded_ranges,
                    key=lambda time_range: time_range[1],
                    reverse=True,
                )
            job_id = active_job_id
            if job_id is not None:
                _update_history_sync_job(
                    job_id,
                    status="running",
                    chunks_total=len(provider_ranges),
                )
            if not provider_ranges:
                no_new_bars = True
                selected_provider = active_provider
                selected_candidate = candidate
                break
            for chunk_index, (range_start, range_end) in enumerate(provider_ranges, 1):
                remaining = fetch_limit - len(provider_bars)
                if remaining <= 0:
                    break
                if job_id is not None:
                    _update_history_sync_job(job_id, current_window={
                        "start": range_start.isoformat(),
                        "end": range_end.isoformat(),
                    })
                try:
                    provider_bars.extend(_fetch_provider_history(
                        active_provider,
                        candidate,
                        fetch_interval,
                        range_start,
                        range_end,
                        remaining,
                        rows_returned=provider_rows_returned,
                    ))
                except MarketDataProviderError as gap_error:
                    # A gap range can contain no trading day at all (a weekend or holiday between stored sessions); the provider answers
                    # "no data" for it. That must not discard the ranges that did return candles. If nothing at all came back,
                    # the check after this loop still reports provider_no_history_for_range.
                    if gap_error.code != "provider_no_history_for_range" or len(provider_ranges) < 2:
                        raise
                if job_id is not None:
                    _update_history_sync_job(
                        job_id,
                        chunks_completed=chunk_index,
                        bars_fetched=provider_rows_returned[0],
                    )
            if not provider_bars:
                if _market_session_state(instrument, attempted_at) == "closed":
                    no_new_bars = True
                else:
                    raise MarketDataProviderError("provider_no_history_for_range")
            selected_provider = active_provider
            selected_candidate = candidate
            validated_bars = sorted(
                {bar.timestamp: bar for bar in provider_bars}.values(),
                key=lambda bar: bar.timestamp,
            )
        except MarketDataProviderError as error:
            db.rollback()
            safe_error = _safe_provider_error_code(error.code)
            if safe_error == "rate_limited":
                _provider_circuit_breaker.record_failure(
                    active_provider.name,
                    cooldown_seconds=30,
                    owner=breaker_owner,
                )
            elif safe_error not in _BENIGN_PROVIDER_ERROR_CATEGORIES:
                _provider_circuit_breaker.record_failure(
                    active_provider.name, owner=breaker_owner
                )
            log = (
                logger.info
                if safe_error in _BENIGN_PROVIDER_ERROR_CATEGORIES
                else logger.error
            )
            log(
                "market_data_provider_failure",
                extra={
                    "provider": active_provider.name,
                    "operation": "history_sync",
                    "instrument_id": str(instrument.id),
                    "interval": fetch_interval,
                    "error_category": safe_error,
                    "upstream_status": error.status_code,
                },
            )
            provider_failures.append({
                "provider": active_provider.name,
                "reason": safe_error,
            })
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome=(
                    "rate_limited"
                    if safe_error == "rate_limited"
                    else "unsupported"
                    if safe_error in {
                        "instrument_not_found",
                        "provider_symbol_unavailable",
                        "unsupported_interval",
                    }
                    else "unavailable"
                ),
                reason=safe_error,
                reason_category=_reason_category(safe_error),
                http_status=getattr(
                    active_provider, "last_response_status", None
                ) or error.status_code,
                provider_error_code=error.provider_error_code,
                provider_message=error.provider_message,
                latency_ms=(time.monotonic() - attempt_started) * 1000,
                bars=provider_rows_returned[0],
            ))
            response_status = getattr(
                active_provider, "last_response_status", None
            ) or error.status_code
        except Exception as error:
            db.rollback()
            safe_error = (
                f"internal_error:{type(error).__name__}"
                if active_provider.name == "angel_one"
                else "provider_unexpected_error"
            )
            if active_provider.name != "angel_one":
                _provider_circuit_breaker.record_failure(
                    active_provider.name, owner=breaker_owner
                )
            logger.error(
                "market_data_provider_failure",
                extra={
                    "provider": active_provider.name,
                    "operation": "history_sync",
                    "instrument_id": str(instrument.id),
                    "interval": fetch_interval,
                    "error_category": safe_error,
                    "exception_type": type(error).__name__,
                    "upstream_status": getattr(
                        active_provider, "last_response_status", None
                    ),
                },
            )
            response_status = getattr(active_provider, "last_response_status", None)
            provider_failures.append({
                "provider": active_provider.name,
                "reason": safe_error,
            })
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="unavailable",
                reason=safe_error,
                reason_category=_reason_category(safe_error),
                http_status=getattr(
                    active_provider, "last_response_status", None
                ),
                latency_ms=(time.monotonic() - attempt_started) * 1000,
                bars=provider_rows_returned[0],
            ))
        if selected_provider is not active_provider:
            _sync_record(
                db,
                instrument.id,
                fetch_interval,
                source=active_provider.name,
                attempted_at=attempted_at,
                status="unavailable",
                rows_received=provider_rows_returned[0],
                safe_error_code=(safe_error or "provider_unavailable")[:48],
                requested_start=start_utc,
                requested_end=end_utc,
                requested_limit=fetch_limit,
                response_status=response_status,
                safe_reason=safe_error or "provider_unavailable",
            )
            _record_sync_attempt(
                db,
                instrument_id=instrument.id,
                interval=fetch_interval,
                provider=active_provider.name,
                start=start_utc,
                end=end_utc,
                limit=fetch_limit,
                response_status=response_status,
                rows_returned=provider_rows_returned[0],
                rows_written=0,
                outcome="unavailable",
                reason=safe_error or "provider_unavailable",
                reason_category=_reason_category(safe_error or "provider_unavailable"),
                attempted_at=attempted_at,
                http_diagnostics=provider_http_diagnostics,
            )
            db.commit()
            continue
        _provider_circuit_breaker.record_success(
            active_provider.name, owner=breaker_owner
        )
        if no_new_bars:
            provider_attempts.append(ProviderAttemptResponse(
                provider=active_provider.name,
                outcome="no_new_bars",
                reason_category=ReasonCategory.CLOSED_SESSION_NO_NEW_BARS,
                http_status=getattr(active_provider, "last_response_status", None),
                latency_ms=(time.monotonic() - attempt_started) * 1000,
                bars=0,
            ))
        break
    if selected_provider is None or selected_candidate is None:
        db.commit()
        if not supported_provider_attempted:
            raise HTTPException(
                status_code=422,
                detail={
                    "stage": "provider_capability_check",
                    "message": "No configured provider supports this interval and requested range.",
                    "providers": provider_failures,
                },
            )
        if cached_bars:
            saved = read_history(selected_source)
            return saved.model_copy(update={
                "sync_status": "unavailable",
                "is_cached": True,
                "fallback_reason": saved.fallback_reason or "provider_history_fetch",
            })
        raise HTTPException(
            status_code=503,
            detail={
                "stage": "provider_history_fetch",
                "message": "Historical market data is temporarily unavailable.",
                "providers": provider_failures,
                "provider_attempts": [
                    attempt.model_dump() for attempt in provider_attempts
                ],
            },
        )

    retrieved_at = datetime.now(timezone.utc)
    rows_written = (
        0
        if no_new_bars
        else _persist_real_bars(
            db,
            instrument,
            selected_provider,
            selected_candidate,
            fetch_interval,
            validated_bars,
            retrieved_at,
        )
    )

    previous_failures = [
        attempt for attempt in provider_attempts
        if attempt.outcome in {"unavailable", "unsupported"}
        and attempt.provider != selected_provider.name
    ]
    fallback_reason = (
        f"fallback_after_{previous_failures[0].provider}_"
        f"{previous_failures[0].reason or previous_failures[0].outcome}"
        if previous_failures
        else None
    )
    if fallback_reason is not None:
        fallback_reason = fallback_reason[:160]
    success_reason = ";".join(
        reason for reason in (
            fallback_reason,
            "provider_data_already_stored" if not rows_written else None,
        ) if reason
    ) or None
    _sync_record(
        db,
        instrument.id,
        fetch_interval,
        source=selected_provider.name,
        attempted_at=retrieved_at,
        status="success",
        rows_received=provider_rows_returned[0],
        safe_error_code=None,
        requested_start=start_utc,
        requested_end=end_utc,
        requested_limit=fetch_limit,
        rows_written=rows_written,
        response_status=getattr(selected_provider, "last_response_status", None),
        safe_reason="no_new_bars" if no_new_bars else success_reason,
    )
    _record_sync_attempt(
        db,
        instrument_id=instrument.id,
        interval=fetch_interval,
        provider=selected_provider.name,
        start=start_utc,
        end=end_utc,
        limit=fetch_limit,
        response_status=getattr(selected_provider, "last_response_status", None),
        rows_returned=provider_rows_returned[0],
        rows_written=rows_written,
        outcome=(
            "unchanged"
            if no_new_bars
            else "success"
            if rows_written
            else "unavailable"
        ),
        reason=(
            "no_new_bars"
            if no_new_bars
            else None
            if rows_written
            else "provider_data_already_stored"
        ),
        reason_category=(
            ReasonCategory.CLOSED_SESSION_NO_NEW_BARS
            if no_new_bars
            else None
            if rows_written
            else ReasonCategory.PROVIDER_DATA_ALREADY_STORED
        ),
        attempted_at=retrieved_at,
        http_diagnostics=provider_http_diagnostics,
    )
    db.commit()
    if not no_new_bars:
        provider_attempts.append(ProviderAttemptResponse(
            provider=selected_provider.name,
            outcome="used",
            http_status=getattr(selected_provider, "last_response_status", None),
            latency_ms=(time.monotonic() - attempt_started) * 1000,
            bars=len(validated_bars),
        ))
    return read_history(selected_provider.name).model_copy(update={
        "is_cached": no_new_bars or rows_written == 0,
        "fetched_at": retrieved_at if not no_new_bars else None,
        "sync_status": "no_new_bars" if no_new_bars else "success",
        "provider_intervals_requested": [] if no_new_bars else [fetch_interval],
    })


@router.get("/history/sync-jobs/{job_id}")
def get_history_sync_job(
    job_id: UUID,
    _user: User = Depends(get_current_user),
) -> dict[str, Any]:
    with _history_sync_jobs_lock:
        job = _history_sync_jobs.get(str(job_id))
        if job is None or job.get("owner_id") != str(_user.id):
            raise HTTPException(status_code=404, detail="History sync job not found.")
        return {key: value for key, value in job.items() if key != "owner_id"}


class IntradayBatchBackfillBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instrument_ids: list[UUID] = Field(min_length=1, max_length=50)
    start: date
    end: date


@router.post("/backfill/intraday-1m", status_code=202)
def start_intraday_1m_backfill(
    body: IntradayBatchBackfillBody,
    background_tasks: BackgroundTasks,
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Backfill 1-minute candles for the chosen instruments over [start, end] (exchange sessions, inclusive).

    Poll ``GET /market-data/history/sync-jobs/{id}``: it reports per-instrument progress, rate-limit pauses, and before/after missing share.
    """
    from app.services import intraday_backfill

    user_id = active_session.user_id
    selected_source = _selected_market_data_source(db, user_id, _available_market_data_sources(db, user_id))
    if selected_source != "dhan":
        raise HTTPException(status_code=409, detail="Dhan must be the selected market-data source to backfill 1-minute history.")
    if body.end < body.start or (body.end - body.start).days > 1830:
        raise HTTPException(status_code=422, detail="Window must be at most 5 years and end on or after start.")
    if (body.end - body.start).days > 400 and len(set(body.instrument_ids)) > 10:
        raise HTTPException(status_code=422, detail="Downloads longer than 400 days are limited to 10 stocks at a time (disk space).")
    ist = ZoneInfo("Asia/Kolkata")
    first_served = (datetime.now(ist) - timedelta(days=365 * 5)).date()          # Dhan serves intraday history for five years
    start_utc = datetime.combine(max(body.start, first_served), datetime.min.time(), tzinfo=ist).astimezone(timezone.utc)
    end_utc = datetime.combine(body.end + timedelta(days=1), datetime.min.time(), tzinfo=ist).astimezone(timezone.utc)
    ordered_ids = list(dict.fromkeys(body.instrument_ids))
    instruments = [_get_instrument(db, instrument_id) for instrument_id in ordered_ids]
    if any(instrument.is_synthetic for instrument in instruments):
        raise HTTPException(status_code=409, detail="Synthetic instruments cannot sync market history.")
    key = (user_id, intraday_backfill.BATCH_KEY)
    with _history_sync_jobs_lock:
        existing = _history_sync_jobs_in_flight.get(key)
        if existing is not None:
            snapshot = {k: v for k, v in _history_sync_jobs[existing].items() if k != "owner_id"}
            return {**snapshot, "already_running": True}
        job = intraday_backfill.new_job(user_id, instruments, start_utc, end_utc)
        _history_sync_jobs[job["id"]] = job
        _history_sync_jobs_in_flight[key] = job["id"]
        snapshot = {k: v for k, v in job.items() if k != "owner_id"}
    background_tasks.add_task(intraday_backfill.run_batch, job["id"], user_id, [i.id for i in instruments], start_utc, end_utc)
    return {**snapshot, "already_running": False}


@router.post("/backfill/intraday/watchlist")
def backfill_watchlist_intraday(
    background_tasks: BackgroundTasks,
    years: int = Query(default=2, ge=1, le=5),
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    user_id = active_session.user_id
    selected_source = _selected_market_data_source(
        db, user_id, _available_market_data_sources(db, user_id)
    )
    if selected_source != "dhan" or not any(
        item.name == "dhan" for item in _providers(provider)
    ):
        raise HTTPException(
            status_code=409,
            detail="Select Dhan as the market-data source before starting this backfill.",
        )
    watched = [
        instrument for instrument_id in _user_market_data_instrument_ids(db, user_id)
        if (instrument := db.get(Instrument, instrument_id)) is not None
        and not instrument.is_synthetic
    ]
    watched.sort(key=lambda instrument: (instrument.symbol, str(instrument.id)))
    by_symbol: dict[tuple[str, str], list[Instrument]] = {}
    for instrument in watched:
        symbol = instrument.symbol.strip().upper().removesuffix("-EQ")
        venue = instrument.venue.strip().upper()
        normalized_venue = "NSE" if venue in {"NSE", "XNSE", "NSI", "NSE_EQ"} else venue
        by_symbol.setdefault((symbol, normalized_venue), []).append(instrument)

    selected_instruments: list[Instrument] = []
    for instruments in by_symbol.values():
        def score(item: Instrument) -> tuple[bool, int]:
            has_mapping = db.scalar(select(InstrumentProviderIdentifier.id).where(
                InstrumentProviderIdentifier.instrument_id == item.id,
                InstrumentProviderIdentifier.provider == "dhan",
                InstrumentProviderIdentifier.is_verified.is_(True),
            )) is not None
            base_count = int(db.scalar(select(func.count(MarketBar.id)).where(
                MarketBar.instrument_id == item.id,
                MarketBar.interval == "1m",
                MarketBar.source == "dhan",
                MarketBar.is_synthetic.is_(False),
            )) or 0)
            return has_mapping, base_count

        selected_instruments.append(max(instruments, key=score))

    now = datetime.now(timezone.utc)
    jobs: list[dict[str, Any]] = []
    for instrument in selected_instruments:
        zone = ZoneInfo(instrument.timezone)
        local_today = now.astimezone(zone).date()
        start = datetime.combine(local_today - timedelta(days=365 * years), datetime_time.min, tzinfo=zone).astimezone(timezone.utc)
        end = now
        job_key = (instrument.id, "1m")
        with _history_sync_jobs_lock:
            existing_id = _history_sync_jobs_in_flight.get(job_key)
            existing = _history_sync_jobs.get(existing_id) if existing_id else None
            if existing is not None and existing.get("owner_id") == str(user_id):
                jobs.append({
                    "id": existing_id,
                    "instrument_id": str(instrument.id),
                    "symbol": instrument.symbol,
                    "status": existing["status"],
                    "chunks_completed": existing["chunks_completed"],
                    "chunks_total": existing["chunks_total"],
                })
                continue
            if existing_id is not None:
                raise HTTPException(status_code=409, detail="A market-history backfill is already running for one of these instruments.")
            job_id = str(uuid4())
            chunk_count = (int((end - start).total_seconds()) + 89 * 86400 - 1) // (89 * 86400)
            _history_sync_jobs[job_id] = {
                "id": job_id,
                "instrument_id": str(instrument.id),
                "interval": "1m",
                "provider_interval": "1m",
                "status": "queued",
                "chunks_completed": 0,
                "chunks_total": chunk_count,
                "bars_fetched": 0,
                "current_window": None,
                "error": None,
                "owner_id": str(user_id),
            }
            _history_sync_jobs_in_flight[job_key] = job_id
        background_tasks.add_task(
            _run_history_sync_job,
            job_id,
            instrument.id,
            user_id,
            start,
            end,
            "1m",
            MAX_DHAN_1M_BACKFILL_BARS,
        )
        jobs.append({
            "id": job_id,
            "instrument_id": str(instrument.id),
            "symbol": instrument.symbol,
            "status": "queued",
            "chunks_completed": 0,
            "chunks_total": chunk_count,
        })
    return {
        "status": "queued",
        "base_interval": "1m",
        "years": years,
        "instrument_count": len(selected_instruments),
        "jobs": jobs,
        "progress_endpoint": "/market-data/history/sync-jobs/{job_id}",
        "disclaimer": "Decision support, not investment advice.",
    }


def _count_real_daily_bars(
    db: Session, instrument_id: UUID, start: datetime, end: datetime
) -> int:
    return int(db.scalar(
        select(func.count(MarketBar.id)).where(
            MarketBar.instrument_id == instrument_id,
            MarketBar.interval == "1d",
            MarketBar.is_synthetic.is_(False),
            MarketBar.timestamp >= start,
            MarketBar.timestamp < end,
        )
    ) or 0)


def _backfill_instrument(
    db: Session,
    instrument: Instrument,
    provider: MarketDataProvider,
    *,
    user_id: UUID,
    years: int,
    request_budget: list[int],
) -> dict:
    if instrument.is_synthetic:
        return {
            "instrument_id": str(instrument.id),
            "symbol": instrument.symbol,
            "status": "unavailable",
            "bars_before": 0,
            "bars_after": 0,
            "chunks_attempted": 0,
            "chunks_failed": 0,
            "chunks": [],
            "reason": "synthetic_instrument_requires_relink",
        }
    local_today = datetime.now(timezone.utc).astimezone(
        ZoneInfo(instrument.timezone)
    ).date()
    end = datetime.combine(
        local_today,
        datetime_time.min,
        ZoneInfo(instrument.timezone),
    ).astimezone(timezone.utc)
    start = (end - timedelta(days=365 * years)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    requested_start = start
    bars_before = _count_real_daily_bars(db, instrument.id, start, end)
    active_providers = _providers(provider)
    exclusive_source = _exclusive_selected_source(db, user_id)
    if exclusive_source is not None:
        active_providers = [
            item for item in active_providers if item.name == exclusive_source
        ]
    if not active_providers:
        attempted_at = datetime.now(timezone.utc)
        reason = "no_real_provider_available"
        _sync_record(
            db,
            instrument.id,
            "1d",
            source="unavailable",
            attempted_at=attempted_at,
            status="unavailable",
            rows_received=0,
            safe_error_code=reason,
            requested_start=start,
            requested_end=end,
            requested_limit=MAX_BARS,
            rows_written=0,
            response_status=None,
            safe_reason=reason,
        )
        _record_sync_attempt(
            db,
            instrument_id=instrument.id,
            interval="1d",
            provider="unavailable",
            start=start,
            end=end,
            limit=MAX_BARS,
            response_status=None,
            rows_returned=0,
            rows_written=0,
            outcome="unavailable",
            reason=reason,
            reason_category=ReasonCategory.NO_MARKET_DATA_PROVIDER_CONFIGURED,
            attempted_at=attempted_at,
        )
        db.commit()
        return {
            "instrument_id": str(instrument.id),
            "symbol": instrument.symbol,
            "status": "unavailable",
            "bars_before": bars_before,
            "bars_after": bars_before,
            "chunks_attempted": 1,
            "chunks_failed": 1,
            "chunks": [{
                "start": start,
                "end": end,
                "provider": "unavailable",
                "response_status": None,
                "rows_returned": 0,
                "rows_written": 0,
                "outcome": "unavailable",
                "reason": reason,
            }],
            "reason": reason,
        }
    dhan_mapping = db.scalar(
        select(InstrumentProviderIdentifier).where(
            InstrumentProviderIdentifier.instrument_id == instrument.id,
            InstrumentProviderIdentifier.provider == "dhan",
            InstrumentProviderIdentifier.is_verified.is_(True),
        )
    )
    if dhan_mapping is not None:
        try:
            master_details = DhanAdapter.get_instrument_master_details(
                dhan_mapping.provider_instrument_id,
                instrument.venue,
                instrument.symbol,
            )
        except BrokerAdapterError as error:
            logger.warning(
                "Dhan listing date unavailable for history backfill "
                "(instrument_id=%s reason=%s)",
                instrument.id,
                str(error),
            )
            master_details = None
        listing_date_value = (
            master_details.get("listing_date") if master_details else None
        )
        listing_date = None
        if listing_date_value:
            for date_format in ("%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y", "%Y%m%d"):
                try:
                    listing_date = datetime.strptime(
                        listing_date_value.strip(), date_format
                    ).date()
                    break
                except ValueError:
                    continue
        if listing_date is not None:
            start = max(
                start,
                datetime.combine(listing_date, datetime_time.min, timezone.utc),
            )
            logger.info(
                "Dhan backfill start bounded by instrument listing "
                "instrument_id=%s listing_date=%s requested_start=%s",
                instrument.id,
                listing_date,
                requested_start.date(),
            )
    bars_before = _count_real_daily_bars(db, instrument.id, start, end)
    chunks: list[BackfillChunkDetail] = []
    chunks_failed = 0
    chunk_start = start
    while chunk_start < end and len(chunks) < MAX_BACKFILL_CHUNKS:
        chunk_end = min(chunk_start + timedelta(days=BACKFILL_CHUNK_DAYS), end)
        detail: BackfillChunkDetail = {
            "start": chunk_start,
            "end": chunk_end,
            "provider": None,
            "response_status": None,
            "rows_returned": 0,
            "rows_written": 0,
            "outcome": "unavailable",
            "reason": None,
        }
        succeeded = False
        rate_limited = False
        for active_provider in active_providers:
            attempted_at = datetime.now(timezone.utc)
            detail["provider"] = active_provider.name
            provider_rows_returned = [0]
            try:
                candidate, _mapping = _resolve_provider_candidate(db, instrument, active_provider)
                bars = _fetch_provider_history(
                    active_provider,
                    candidate,
                    "1d",
                    chunk_start,
                    chunk_end,
                    MAX_BARS,
                    request_budget,
                    rows_returned=provider_rows_returned,
                )
                if not bars:
                    raise MarketDataProviderError("provider_no_history_for_range")
                detail["rows_returned"] = len(bars)
                detail["response_status"] = getattr(active_provider, "last_response_status", None)
                detail["rows_written"] = _persist_real_bars(
                    db,
                    instrument,
                    active_provider,
                    candidate,
                    "1d",
                    bars,
                    attempted_at,
                )
                detail["outcome"] = (
                    "success" if detail["rows_written"] else "unchanged"
                )
                detail["reason"] = (
                    None if detail["rows_written"] else "provider_data_already_stored"
                )
                _sync_record(
                    db,
                    instrument.id,
                    "1d",
                    source=active_provider.name,
                    attempted_at=attempted_at,
                    status="success",
                    rows_received=len(bars),
                    safe_error_code=None,
                    requested_start=chunk_start,
                    requested_end=chunk_end,
                    requested_limit=MAX_BARS,
                    rows_written=detail["rows_written"],
                    response_status=detail["response_status"],
                    safe_reason=detail["reason"],
                )
                _record_sync_attempt(
                    db,
                    instrument_id=instrument.id,
                    interval="1d",
                    provider=active_provider.name,
                    start=chunk_start,
                    end=chunk_end,
                    limit=MAX_BARS,
                    response_status=detail["response_status"],
                    rows_returned=len(bars),
                    rows_written=detail["rows_written"],
                    outcome=detail["outcome"],
                    reason=detail["reason"],
                    reason_category=(
                        None
                        if detail["rows_written"]
                        else ReasonCategory.PROVIDER_DATA_ALREADY_STORED
                    ),
                    attempted_at=attempted_at,
                )
                succeeded = True
                break
            except MarketDataProviderError as error:
                if (
                    error.request_url is not None
                    and error.code != "provider_no_history_for_range"
                ):
                    logger.warning(
                        "Market history upstream failure provider=%s instrument_id=%s "
                        "url=%s request_body=%s status=%s response_snippet=%s",
                        active_provider.name,
                        instrument.id,
                        error.request_url,
                        error.request_body or "unavailable",
                        error.status_code,
                        error.response_body or "unavailable",
                    )
                if error.code == "provider_no_history_for_range":
                    logger.info(
                        "Market history chunk returned no bars "
                        "(provider=%s instrument_id=%s start=%s end=%s)",
                        active_provider.name,
                        instrument.id,
                        chunk_start.date(),
                        chunk_end.date(),
                    )
                else:
                    _log_market_data_failure(
                        "Market history backfill chunk failed (provider=%s instrument_id=%s)",
                        error,
                        error.code,
                        active_provider.name,
                        instrument.id,
                    )
                detail["response_status"] = error.status_code or getattr(
                    active_provider, "last_response_status", None
                )
                detail["rows_returned"] = provider_rows_returned[0]
                detail["reason"] = error.code
                no_data_for_range = (
                    active_provider.name == "dhan"
                    and error.code == "provider_no_history_for_range"
                )
                if no_data_for_range:
                    detail["outcome"] = "unchanged"
                _sync_record(
                    db,
                    instrument.id,
                    "1d",
                    source=active_provider.name,
                    attempted_at=attempted_at,
                    status="unavailable",
                    rows_received=provider_rows_returned[0],
                    safe_error_code=error.code[:48],
                    requested_start=chunk_start,
                    requested_end=chunk_end,
                    requested_limit=MAX_BARS,
                    response_status=detail["response_status"],
                    safe_reason=error.code,
                )
                _record_sync_attempt(
                    db,
                    instrument_id=instrument.id,
                    interval="1d",
                    provider=active_provider.name,
                    start=chunk_start,
                    end=chunk_end,
                    limit=MAX_BARS,
                    response_status=detail["response_status"],
                    rows_returned=provider_rows_returned[0],
                    rows_written=0,
                    outcome="unchanged" if no_data_for_range else "unavailable",
                    reason=error.code,
                    reason_category=_reason_category(
                        _safe_provider_error_code(error.code)
                    ),
                    attempted_at=attempted_at,
                )
                if no_data_for_range:
                    succeeded = True
                    break
                if error.status_code == 429:
                    rate_limited = True
                    break
                if error.code == "provider_request_cap_reached":
                    break
            except Exception as error:
                _log_market_data_failure(
                    "Unexpected market history backfill failure (provider=%s instrument_id=%s)",
                    error,
                    "provider_unavailable_or_invalid_response",
                    active_provider.name,
                    instrument.id,
                )
                safe_reason = "provider_unavailable_or_invalid_response"
                detail["reason"] = safe_reason
                detail["rows_returned"] = provider_rows_returned[0]
                detail["response_status"] = getattr(
                    active_provider, "last_response_status", None
                )
                _sync_record(
                    db,
                    instrument.id,
                    "1d",
                    source=active_provider.name,
                    attempted_at=attempted_at,
                    status="unavailable",
                    rows_received=provider_rows_returned[0],
                    safe_error_code=safe_reason,
                    requested_start=chunk_start,
                    requested_end=chunk_end,
                    requested_limit=MAX_BARS,
                    response_status=detail["response_status"],
                    safe_reason=safe_reason,
                )
                _record_sync_attempt(
                    db,
                    instrument_id=instrument.id,
                    interval="1d",
                    provider=active_provider.name,
                    start=chunk_start,
                    end=chunk_end,
                    limit=MAX_BARS,
                    response_status=detail["response_status"],
                    rows_returned=provider_rows_returned[0],
                    rows_written=0,
                    outcome="unavailable",
                    reason=safe_reason,
                    reason_category=_reason_category(safe_reason),
                    attempted_at=attempted_at,
                )
        if not succeeded:
            chunks_failed += 1
            if detail["reason"] is None:
                detail["reason"] = (
                    "provider_request_cap_reached"
                    if request_budget[0] <= 0
                    else "no_real_provider_available"
                )
            if rate_limited:
                detail["outcome"] = "partial"
            if request_budget[0] <= 0 or rate_limited:
                chunks.append(detail)
                db.commit()
                break
        chunks.append(detail)
        db.commit()
        chunk_start = chunk_end
    bars_after = _count_real_daily_bars(db, instrument.id, start, end)
    written = bars_after - bars_before
    status = (
        "partial" if chunks_failed
        else "success" if written > 0
        else "unchanged"
    )
    return {
        "instrument_id": str(instrument.id),
        "symbol": instrument.symbol,
        "status": status,
        "bars_before": bars_before,
        "bars_after": bars_after,
        "chunks_attempted": len(chunks),
        "chunks_failed": chunks_failed,
        "chunks": chunks,
    }


@router.post("/instruments/{instrument_id}/history/backfill")
def backfill_instrument_history(
    instrument_id: UUID,
    years: int = Query(default=10, ge=1, le=10),
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    db: Session = Depends(get_db),
):
    instrument = _get_instrument(db, instrument_id)
    if instrument_id not in _user_market_data_instrument_ids(
        db, active_session.user_id
    ):
        raise HTTPException(status_code=404, detail="Instrument is not linked to this user's holdings or watchlist.")
    budget = [MAX_BACKFILL_REQUESTS]
    return _backfill_instrument(
        db,
        instrument,
        provider,
        user_id=active_session.user_id,
        years=years,
        request_budget=budget,
    )


@router.post("/backfill/holdings")
def backfill_open_holdings(
    years: int = Query(default=10, ge=1, le=10),
    active_session: UserSession = Depends(require_verified_market_session),
    _: UserSession = Depends(require_csrf),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    db: Session = Depends(get_db),
):
    instrument_ids = sorted(
        _user_market_data_instrument_ids(db, active_session.user_id),
        key=str,
    )
    instruments = [
        instrument for instrument_id in instrument_ids
        if (instrument := db.get(Instrument, instrument_id)) is not None
    ]
    request_budget = [MAX_BACKFILL_REQUESTS]
    results = []
    for instrument in instruments:
        if request_budget[0] <= 0:
            now = datetime.now(timezone.utc)
            zone = ZoneInfo(instrument.timezone)
            end = datetime.combine(
                now.astimezone(zone).date(),
                datetime_time.min,
                zone,
            ).astimezone(timezone.utc)
            start = end - timedelta(days=365 * years)
            reason = "provider_request_cap_reached"
            _sync_record(
                db,
                instrument.id,
                "1d",
                source="unavailable",
                attempted_at=now,
                status="unavailable",
                rows_received=0,
                safe_error_code=reason,
                requested_start=start,
                requested_end=end,
                requested_limit=MAX_BARS,
                rows_written=0,
                response_status=None,
                safe_reason=reason,
            )
            _record_sync_attempt(
                db,
                instrument_id=instrument.id,
                interval="1d",
                provider="unavailable",
                start=start,
                end=end,
                limit=MAX_BARS,
                response_status=None,
                rows_returned=0,
                rows_written=0,
                outcome="partial",
                reason=reason,
                reason_category=ReasonCategory.PROVIDER_REQUEST_CAP_REACHED,
                attempted_at=now,
            )
            db.commit()
            results.append({
                "instrument_id": str(instrument.id),
                "symbol": instrument.symbol,
                "status": "partial",
                "bars_before": None,
                "bars_after": None,
                "chunks_attempted": 0,
                "chunks_failed": 0,
                "chunks": [],
                "reason": reason,
            })
            continue
        results.append(_backfill_instrument(
            db,
            instrument,
            provider,
            user_id=active_session.user_id,
            years=years,
            request_budget=request_budget,
        ))
    return {
        "instruments": results,
        "provider_requests_remaining": request_budget[0],
        "status": (
            "partial"
            if any(result["status"] in {"partial", "unavailable"} for result in results)
            else "success"
            if any(result["status"] == "success" for result in results)
            else "unchanged"
        ),
    }


def _get_history_response(
    instrument_id: UUID,
    interval: BarInterval = Query(default="1d"),
    start: datetime | None = None,
    end: datetime | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=MAX_BARS),
    source_override: str | None = None,
    _user: User = Depends(get_current_user),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    db: Session = Depends(get_db),
):
    instrument = _get_instrument(db, instrument_id)
    interval = _canonical_interval(interval)
    if (start is None) != (end is None):
        raise HTTPException(status_code=422, detail="start and end must be supplied together")
    gap_query = select(MarketDataGap).where(MarketDataGap.instrument_id == instrument.id)
    if start is not None and end is not None:
        gap_start, gap_end = _validate_range(interval, start, end)
        gap_query = gap_query.where(
            MarketDataGap.started_at < gap_end,
            or_(MarketDataGap.ended_at.is_(None), MarketDataGap.ended_at > gap_start),
        )
    feed_gaps = db.scalars(gap_query.order_by(MarketDataGap.started_at.desc()).limit(100)).all()
    feed_gap_evidence = [
        {
            "started_at": _utc(gap.started_at),
            "ended_at": _utc(gap.ended_at) if gap.ended_at else None,
            "reason": gap.reason,
            "backfilled": gap.backfilled_at is not None,
            "backfilled_at": _utc(gap.backfilled_at) if gap.backfilled_at else None,
        }
        for gap in feed_gaps
    ]
    query = select(MarketBar).where(
        MarketBar.instrument_id == instrument.id,
        MarketBar.interval == interval,
    )
    selected_providers = _providers(provider)
    exclusive_source = _exclusive_selected_source(db, _user.id)
    if source_override is not None:
        selected_source = source_override
    elif exclusive_source is not None:
        selected_source = exclusive_source
    else:
        selected_source = selected_providers[0].name if selected_providers else None
    if interval != "1d" and interval != "1m":
        alignment = _session_alignment(instrument)
        intraday_minutes = _interval_minutes(interval)
        provider_query = select(MarketBar).where(
            MarketBar.instrument_id == instrument.id,
            MarketBar.interval == interval,
            MarketBar.is_synthetic.is_(False),
        )
        base_query = select(MarketBar).where(
            MarketBar.instrument_id == instrument.id,
            MarketBar.interval == "1m",
            MarketBar.is_synthetic.is_(False),
        )
        if selected_source is not None:
            provider_query = provider_query.where(MarketBar.source == selected_source)
            base_query = base_query.where(MarketBar.source == selected_source)
        else:
            provider_query = provider_query.where(MarketBar.source.is_(None))
            base_query = base_query.where(MarketBar.source.is_(None))
        if start is not None and end is not None:
            start_utc, end_utc = _validate_range(interval, start, end)
            provider_query = provider_query.where(
                MarketBar.timestamp >= start_utc, MarketBar.timestamp < end_utc
            )
            base_query = base_query.where(
                MarketBar.timestamp >= start_utc, MarketBar.timestamp < end_utc
            )
        provider_rows = list(reversed(db.scalars(
            provider_query.order_by(MarketBar.timestamp.desc()).offset(offset).limit(limit)
        ).all()))
        base_limit = min(
            250_000,
            max(1_000, (offset + limit) * min(
                intraday_minutes,
                alignment[1] if alignment is not None else intraday_minutes,
            ) + (alignment[1] if alignment is not None else 0)),
        )
        base_rows_orm = list(reversed(db.scalars(
            base_query.order_by(MarketBar.timestamp.desc()).limit(base_limit)
        ).all()))
        now = datetime.now(timezone.utc)
        derived_values: tuple[tuple[Any, ...], ...] = ()
        coverage: dict[str, Any] = {
            "base_interval": "1m",
            "base_source": selected_source,
            "observed_base_bars": len(base_rows_orm),
            "gaps": [],
        }
        if alignment is not None and base_rows_orm:
            open_time, session_minutes, alignment_description, zone_name = alignment
            as_of_minute = now.replace(second=0, microsecond=0)
            cache_key = (
                instrument.id,
                interval,
                selected_source,
                len(base_rows_orm),
                _utc(base_rows_orm[0].timestamp),
                _utc(base_rows_orm[-1].timestamp),
                max(_utc(row.retrieved_at) for row in base_rows_orm),
                settings.nse_no_continuous_trading_start,
                settings.nse_no_continuous_trading_end,
                as_of_minute,
            )
            derived_values, coverage = _cached_intraday_aggregation(
                cache_key,
                interval,
                open_time.isoformat(),
                session_minutes,
                zone_name,
                instrument.country,
                as_of_minute.isoformat(),
                base_rows_orm,
            )
            coverage = {
                **coverage,
                "base_source": selected_source,
                "alignment_rule": alignment_description,
            }
        elif alignment is None:
            coverage["reason"] = "venue session alignment is not configured; no derived interval was created"
        elif not base_rows_orm:
            coverage["reason"] = "no stored 1m base bars are available for the selected source and range"

        derived_by_bucket: dict[datetime, MarketBarResponse] = {}
        for row in derived_values:
            timestamp, bar_open, bar_high, bar_low, bar_close, volume, retrieved_at, is_complete = row
            derived_by_bucket[timestamp] = MarketBarResponse(
                timestamp=timestamp,
                open=bar_open,
                high=bar_high,
                low=bar_low,
                close=bar_close,
                volume=volume,
                source=f"derived:{selected_source or 'unknown'}:1m",
                retrieved_at=retrieved_at,
                is_synthetic=False,
                provenance="derived_1m",
                is_complete=is_complete,
            )
        provider_by_bucket: dict[datetime, MarketBarResponse] = {}
        base_bucket_starts = {
            bucket
            for base_bar in base_rows_orm
            if (bucket := _intraday_bucket_start(base_bar.timestamp, instrument, interval)) is not None
        }
        disagreements: list[dict[str, Any]] = []
        for row in provider_rows:
            bucket = _intraday_bucket_start(row.timestamp, instrument, interval)
            if bucket is None:
                continue
            provider_bar = MarketBarResponse(
                timestamp=_utc(row.timestamp), open=row.open, high=row.high,
                low=row.low, close=row.close, volume=row.volume,
                source=row.source, retrieved_at=_utc(row.retrieved_at),
                is_synthetic=row.is_synthetic,
                provenance="provider_fallback",
                is_complete=_intraday_bucket_end(bucket, instrument, interval) <= now,
            )
            provider_by_bucket[bucket] = provider_bar
            derived = derived_by_bucket.get(bucket)
            if derived is not None:
                differing = [field for field in ("open", "high", "low", "close", "volume")
                             if getattr(provider_bar, field) != getattr(derived, field)]
                if differing:
                    disagreements.append({
                        "timestamp": bucket,
                        "provider_source": row.source,
                        "derived_source": derived.source,
                        "fields": differing,
                    })
        merged = list(derived_by_bucket.values())
        merged.extend(
            bar for bucket, bar in provider_by_bucket.items()
            if bucket not in derived_by_bucket and bucket not in base_bucket_starts
        )
        merged.sort(key=lambda bar: bar.timestamp)
        page_end = len(merged) - offset if offset else len(merged)
        paged = merged[max(0, page_end - limit):page_end]
        coverage = {
            **coverage,
            "feed_gaps": feed_gap_evidence,
            "data_complete": not feed_gap_evidence,
            "provider_fallback_bars": sum(
                bucket not in derived_by_bucket and bucket not in base_bucket_starts
                for bucket in provider_by_bucket
            ),
            "derived_bars": len(derived_values),
            "interval_disagreement_count": len(disagreements),
        }
        return HistoryResponse(
            instrument_id=instrument.id,
            interval=interval,
            freshness=_freshness(db, instrument.id, "1m", source=selected_source),
            bars=paged,
            offset=offset,
            limit=limit,
            provider=selected_source,
            fetched_at=max((_utc(row.retrieved_at) for row in base_rows_orm + provider_rows), default=None),
            as_of=paged[-1].timestamp if paged else None,
            currency=instrument.currency,
            session_state=_market_session_state(instrument),
            is_cached=True,
            coverage=coverage,
            interval_disagreements=disagreements,
        )
    if selected_source is not None:
        query = query.where(MarketBar.source == selected_source)
    if not instrument.is_synthetic:
        query = query.where(MarketBar.is_synthetic.is_(False))
    if start is not None and end is not None:
        start_utc, end_utc = _validate_range(interval, start, end)
        query = query.where(MarketBar.timestamp >= start_utc, MarketBar.timestamp < end_utc)
    # Page from the newest edge so the first response is useful for a live chart.
    # offset=0 is the latest page; larger offsets continue backwards in time.
    newest_first = db.scalars(
        query.order_by(MarketBar.timestamp.desc()).offset(offset).limit(limit)
    ).all()
    bars = list(reversed(newest_first))
    return HistoryResponse(
        instrument_id=instrument.id,
        interval=interval,
        freshness=_freshness(db, instrument.id, interval, source=selected_source),
        bars=[
            MarketBarResponse(
                timestamp=_utc(bar.timestamp),
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
                source=bar.source,
                retrieved_at=_utc(bar.retrieved_at),
                is_synthetic=bar.is_synthetic,
                is_complete=(
                    True
                    if interval == "1d"
                    else _intraday_bucket_end(bar.timestamp, instrument, interval)
                    <= datetime.now(timezone.utc)
                ),
                session_date=_daily_session_date(bar.timestamp) if interval == "1d" else None,
            )
            for bar in bars
        ],
        offset=offset,
        limit=limit,
        provider=selected_source,
        fetched_at=(
            max(_utc(bar.retrieved_at) for bar in bars)
            if bars
            else None
        ),
        as_of=_utc(bars[-1].timestamp) if bars else None,
        currency=instrument.currency,
        session_state=_market_session_state(instrument),
        is_cached=True,
        coverage={"feed_gaps": feed_gap_evidence, "data_complete": not feed_gap_evidence},
    )


@router.get("/instruments/{instrument_id}/history", response_model=HistoryResponse)
def get_history(
    instrument_id: UUID,
    interval: BarInterval = Query(default="1d"),
    start: datetime | None = None,
    end: datetime | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=MAX_BARS),
    _user: User = Depends(get_current_user),
    provider: MarketDataProvider = Depends(get_market_data_provider),
    db: Session = Depends(get_db),
):
    return _get_history_response(
        instrument_id=instrument_id,
        interval=interval,
        start=start,
        end=end,
        offset=offset,
        limit=limit,
        _user=_user,
        provider=provider,
        db=db,
    )


@router.get("/rail-summary")
def get_rail_summary(
    instrument_ids: str = Query(default="", description="Comma-separated instrument ids (max 200)."),
    active_session: UserSession = Depends(require_verified_market_session),
    db: Session = Depends(get_db),
):
    """Sector grouping and day-move breadth for the caller's own instruments.

    Everything is derived from stored data: sector labels from stored provider classifications
    and moves from stored real daily closes (same provider, adjacent sessions, corporate-action
    adjusted). Anything that cannot be derived is reported as unknown with the reason. This is
    breadth of the supplied instruments only, never the whole market.
    """
    try:
        requested = list(dict.fromkeys(UUID(item) for item in instrument_ids.split(",") if item.strip()))
    except ValueError:
        raise HTTPException(status_code=422, detail="instrument_ids must be comma-separated UUIDs.")
    if not requested:
        # No ids supplied: the summary is of the caller's own watchlists (the scope line says so), never an empty "0 instruments" for a user who has some.
        requested = list(dict.fromkeys(db.scalars(
            select(WatchlistInstrument.instrument_id).join(Watchlist, Watchlist.id == WatchlistInstrument.watchlist_id).where(Watchlist.user_id == active_session.user_id)
        )))[:200]
    if len(requested) > 200:
        raise HTTPException(status_code=422, detail="At most 200 instruments per request.")
    instruments = {
        instrument.id: instrument
        for instrument in db.scalars(select(Instrument).where(Instrument.id.in_(requested)))
    } if requested else {}

    sector_inputs = db.scalars(
        select(ValuationProviderInput).where(
            ValuationProviderInput.instrument_id.in_(list(instruments)),
            ValuationProviderInput.metric.in_(("sector", "industry")),
            ValuationProviderInput.text_value.is_not(None),
        )
    ).all() if instruments else []
    classification: dict[UUID, dict[str, dict[str, str]]] = {}
    for item in sector_inputs:
        if item.text_value and item.text_value.strip():
            classification.setdefault(item.instrument_id, {}).setdefault(item.provider, {})[item.metric] = item.text_value.strip()
    snapshots = {
        snapshot.instrument_id: snapshot
        for snapshot in db.scalars(
            select(InstrumentSnapshot).where(InstrumentSnapshot.instrument_id.in_(list(instruments)))
        )
    } if instruments else {}
    bars_by_instrument: dict[UUID, list[MarketBar]] = {}
    if instruments:
        for bar in db.scalars(
            select(MarketBar)
            .where(
                MarketBar.instrument_id.in_(list(instruments)),
                MarketBar.interval == "1d",
                MarketBar.is_synthetic.is_(False),
            )
            .order_by(MarketBar.timestamp.desc())
        ):
            bars_by_instrument.setdefault(bar.instrument_id, []).append(bar)

    rows: list[dict] = []
    for instrument_id in requested:
        instrument = instruments.get(instrument_id)
        if instrument is None:
            continue
        sector = sector_source = industry = None
        by_provider = classification.get(instrument_id, {})
        for provider_name in ("dhan", "yfinance"):  # Dhan's taxonomy first; sources are never mixed silently
            if by_provider.get(provider_name, {}).get("sector"):
                sector = by_provider[provider_name]["sector"]
                industry = by_provider[provider_name].get("industry")
                sector_source = provider_name
                break
        if sector is None and (snapshot := snapshots.get(instrument_id)) is not None and snapshot.sector:
            sector, industry, sector_source = snapshot.sector, snapshot.industry, snapshot.source

        status = "unknown"
        change_percent: str | None = None
        session_date: date | None = None
        reason: str | None = None
        missing_previous_date: str | None = None
        bars = bars_by_instrument.get(instrument_id, [])
        sources = sorted({bar.source for bar in bars}, key=lambda name: (name != "dhan", name))
        if not bars:
            reason = "no stored daily close"
        else:
            same_source = [bar for bar in bars if bar.source == sources[0]]
            latest = same_source[0]
            session_date = _daily_session_date(latest.timestamp)
            zone = ZoneInfo(instrument.timezone)
            reference = datetime.combine(session_date, datetime_time.min, tzinfo=zone).astimezone(timezone.utc)
            expected_previous = _expected_market_session_date(instrument, reference)
            previous = next(
                (bar for bar in same_source if _daily_session_date(bar.timestamp) == expected_previous),
                None,
            )
            if previous is None:
                reason = f"previous-session close for {expected_previous.isoformat()} is not stored"
                missing_previous_date = expected_previous.isoformat()
            else:
                adjusted, _note = _adjust_previous_daily_close(
                    db, active_session.user_id, instrument, previous.close, session_date
                )
                if adjusted is None or adjusted == 0:
                    reason = "previous close adjustment is unavailable"
                else:
                    move = latest.close - adjusted
                    status = "advancing" if move > 0 else "declining" if move < 0 else "unchanged"
                    change_percent = str((move / adjusted * Decimal("100")).quantize(Decimal("0.01")))
        rows.append({
            "instrument_id": str(instrument_id),
            "symbol": instrument.symbol,
            "sector": sector,
            "industry": industry,
            "sector_source": sector_source,
            "status": status,
            "change_percent": change_percent,
            "session_date": session_date.isoformat() if session_date else None,
            "missing_previous_date": missing_previous_date,
            "reason": reason,
        })

    latest_session = max((row["session_date"] for row in rows if row["session_date"]), default=None)
    for row in rows:  # a move measured on an older session is not today's move
        if row["status"] != "unknown" and row["session_date"] != latest_session:
            row.update(
                status="unknown",
                change_percent=None,
                reason=f"latest stored close is {row['session_date']}, older than {latest_session}",
            )
    counts = {
        name: sum(row["status"] == name for row in rows)
        for name in ("advancing", "declining", "unchanged", "unknown")
    }
    return {
        "as_of_session": latest_session,
        "scope": f"Your holdings and watchlist ({len(rows)} instruments); not the whole market.",
        "breadth": {**counts, "total": len(rows)},
        "instruments": rows,
        "disclaimer": "Decision support, not investment advice.",
    }
