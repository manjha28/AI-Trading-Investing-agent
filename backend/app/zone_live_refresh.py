"""Keeps the zone board live: during the NSE session, every 2 minutes, fetch the newest COMPLETED 1-minute candles for the stocks the board can show, then rebuild the board cache so a request never waits.

Each pass refreshes the stocks that have a live zone (ranked as the board ranks them, up to TOP_N) and, in turn, a slice of the rest (TAIL_PER_PASS), so every stock is still
refreshed every few passes while the day's call count stays well inside Dhan's 100,000. Tail stocks ask from the open (still one request a stock), so a stock visited every
few passes never has a hole. On the first pass of a day (also after a restart mid-session) the live-zone stocks ask from the open too; the tail keeps its usual slice, so the
first pass is no longer a sweep of every stock that holds the board stale for many minutes. Bid and ask are read before the candles, so a slow pass never holds them back.

Read-only Dhan market-data calls through the same sync path as the nightly completion (rate-limit retries and pauses included); no order endpoint is touched. The Dhan adapter drops candles that are
still forming, and storage ignores duplicates, so a bar is stored once, complete. A failing stock is logged and skipped; the board's own freshness checks then hide it with a stated reason.
After the close the existing completion pass still fills any hole."""
from __future__ import annotations

import asyncio
import logging
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import NSE_NON_TRADING_DATES
from app.models import BrokerCredential, Instrument, User, UserMarketDataSettings

logger = logging.getLogger("zone_live_refresh")
IST = ZoneInfo("Asia/Kolkata")
OPEN, CLOSE_PLUS = time(9, 15), time(15, 36)       # the last pass runs a few minutes after the close so the final candles are stored
CYCLE_MINUTES = 2                                  # a pass every 2 minutes. A pass per minute over every stock exceeded Dhan's data limits (about 5 requests a second, 100,000 a day)
TOP_N = 120                                        # stocks with a live zone, refreshed on every pass
TAIL_PER_PASS = 100                                # the other shown and hidden stocks, refreshed in turn: about 220 requests a pass, about 41,000 in a session
CYCLE_DELAY_SECONDS = 15                           # after the boundary, so the last minute of the candle is complete at the provider
MIN_REQUEST_GAP = 0.4                              # at most 2.5 candle requests a second across all workers (the Dhan candle gate spaces them the same way): about 90 s for a 220-stock pass
WORKERS = 4
OVERLAP_MINUTES = 12                               # each pass re-asks the last few minutes, so a missed pass or a short outage heals itself
PASS_BUDGET_SECONDS = CYCLE_MINUTES * 60 - 15      # a pass stops asking before the next one is due: the live-zone stocks go first, the rest of the slice waits for the next pass instead of making every pass late
BOARD_DELAY_SECONDS = 6                            # the minute rebuild runs this long after each minute ends: the feed marks a minute ended 3 s after it and writes every second
COVERED_FOR = timedelta(minutes=6)                 # the 1-minute rotation (master_bar_refresh) leaves this loop's live-zone stocks alone while a pass ran this recently


_gate = threading.Lock()
_next_slot = 0.0


def _pace() -> None:
    """Spaces provider calls across all workers so a pass stays under Dhan's rate limit instead of tripping it and pausing everything."""
    global _next_slot
    with _gate:
        now = _time.monotonic()
        at = max(now, _next_slot)
        _next_slot = at + MIN_REQUEST_GAP
    if at > now:
        _time.sleep(at - now)


def seconds_to_next_pass(now: datetime) -> float:
    """Seconds until CYCLE_DELAY_SECONDS after the next 5-minute boundary."""
    local = now.astimezone(IST)
    into = (local.minute % CYCLE_MINUTES) * 60 + local.second + local.microsecond / 1e6
    return max(5.0, CYCLE_MINUTES * 60 - into + CYCLE_DELAY_SECONDS)


def in_session(now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.weekday() < 5 and local.date() not in NSE_NON_TRADING_DATES and OPEN < local.time() <= CLOSE_PLUS


def window(now: datetime, first_of_day: bool) -> tuple[datetime, datetime]:
    local = now.astimezone(IST)
    open_at = datetime.combine(local.date(), OPEN, tzinfo=IST)
    start = open_at if first_of_day else max(open_at, local - timedelta(minutes=OVERLAP_MINUTES))
    return start.astimezone(timezone.utc), now


def _dhan_user(db: Session) -> User | None:
    return db.scalar(select(User).join(UserMarketDataSettings, UserMarketDataSettings.user_id == User.id).join(BrokerCredential, BrokerCredential.user_id == User.id)
                     .where(User.email_verified.is_(True), UserMarketDataSettings.selected_provider == "dhan", BrokerCredential.broker == "dhan").order_by(User.created_at).limit(1))


def plan_pass(board: dict[str, Any], first_of_day: bool, offset: int) -> tuple[list[str], list[str], int]:
    """(top, tail, next_offset). top: stocks with a live zone on either side, in the board's own ranking order, interleaved, at most TOP_N. tail: the next
    TAIL_PER_PASS of the rest (shown stocks, then hidden ones), rotating from ``offset``. ``first_of_day`` no longer widens the tail (the caller asks the top from the open)."""
    from app.services import zone_board as zb
    ranked = [zb.rank(board, d, "all", set(), show_untradeable=True) for d in ("bullish", "bearish")]
    top: list[str] = []
    for i in range(max((len(r) for r in ranked), default=0)):
        for r in ranked:
            if i < len(r) and r[i]["symbol"] not in top:
                top.append(r[i]["symbol"])
    top = top[:TOP_N]
    chosen = set(top)
    rest = [s for s in sorted(board["stocks"]) if s not in chosen]
    rest += sorted({h["symbol"] for h in board["hidden"]} - chosen - set(rest))
    if not rest:
        return top, rest, 0
    start = offset % len(rest)
    k = min(len(rest), TAIL_PER_PASS + max(0, TOP_N - len(top)))      # fewer live zones (the morning, before today's bars) leave room for more of the rest; a pass stays about TOP_N + TAIL_PER_PASS requests
    return top, (rest[start:] + rest[:start])[:k], (start + k) % len(rest)


def board_instruments(db: Session, include_hidden: bool = True) -> list[UUID]:
    """Every stock the board has seen in its recent window, shown or hidden (a hidden one may come back), shown ones first, one row per stock. New listings join after the next nightly pass."""
    from app.services import zone_board as zb
    b = zb.get_board(db)
    shown = sorted(b["stocks"])
    hidden = sorted({h["symbol"] for h in b["hidden"]} - set(shown)) if include_hidden else []
    return _ids(db, shown + hidden, b)


def _ids(db: Session, symbols: list[str], board: dict[str, Any] | None = None) -> list[UUID]:
    """One instrument per symbol, in the given order: the row the board itself was built from when it shows the stock, otherwise the row Dhan is mapped to
    (zone_board.stock_ids). Never a duplicate row of the same stock, which has no Dhan mapping and only produced "provider_history_unavailable" failures."""
    from app.services import zone_board as zb
    if not symbols:
        return []
    by: dict[str, UUID] = {}
    for s in symbols:
        iid = ((board or {}).get("stocks", {}).get(s) or {}).get("instrument_id")
        if iid:
            by[s] = UUID(str(iid))
    by |= {s: UUID(str(i)) for s, i in zb.stock_ids(db, [s for s in symbols if s not in by]).items()}
    return [by[s] for s in symbols if s in by]


def _chunk(ids: list[UUID], parts: int) -> list[list[UUID]]:
    return [ids[i::parts] for i in range(parts) if ids[i::parts]]      # round-robin keeps the shown stocks at the front of every worker's list


def refresh_chunk(user_id: UUID, ids: list[UUID], start: datetime, end: datetime, starts: dict[UUID, datetime] | None = None, deadline: float | None = None) -> dict[str, Any]:
    """Fetch the newest 1-minute candles for ``ids`` in order. With ``deadline`` (a monotonic time) the stocks not reached by then are left for the next pass and returned as ``skipped``."""
    from app.api import market_data as md
    from app.db import engine
    from app.services import history_backfill
    done = failed = 0
    skipped: list[UUID] = []
    reasons: dict[str, int] = {}
    with Session(engine) as db:
        user = db.get(User, user_id)
        if user is None:
            return {"done": 0, "failed": len(ids), "skipped": [], "reasons": {"data login user not found": len(ids)}}
        provider = md.market_data_provider_for_user(db, user_id)
        for n, iid in enumerate(ids):
            if deadline is not None and _time.monotonic() >= deadline:
                skipped = list(ids[n:])
                break
            instrument = db.get(Instrument, iid)
            if instrument is None:
                continue
            since = (starts or {}).get(iid, start)
            _pace()
            asked_until = max(since + timedelta(minutes=1), datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=2))   # fresh per call, padded: Dhan can return a candle stamped at the window end, which the strict range check rejects as out of range and counts toward the circuit breaker. Unfinished candles are still dropped by the completeness filter
            reason = history_backfill._sync(md, db, user, provider, instrument, since, asked_until, "1m", 500)
            if reason:
                failed += 1
                reasons[reason[:80]] = reasons.get(reason[:80], 0) + 1
                logger.warning("zone_live_failed symbol=%s reason=%s", instrument.symbol, reason[:100])
            else:
                done += 1
    return {"done": done, "failed": failed, "skipped": skipped, "reasons": reasons}


def capture_depth(user_id: UUID, ids: list[UUID], now: datetime | None = None) -> int:
    """Best bid and ask for the board's stocks from Dhan's market quote (one request per 1000 stocks), stored as the latest row per stock. Returns rows stored.
    Read-only provider call; failures are logged and the board simply shows no bid/ask (never zero)."""
    from app.api import market_data as md
    from app.db import engine
    from app.models import InstrumentProviderIdentifier
    from app.models.quote_depth import QuoteDepth
    if not ids:
        return 0
    now = now or datetime.now(timezone.utc)
    with Session(engine) as db:
        chain = md.market_data_provider_for_user(db, user_id)
        dhan = next((p for p in getattr(chain, "providers", [chain]) if p.name == "dhan" and hasattr(p, "adapter")), None)
        if dhan is None:
            return 0
        by_seg: dict[str, list[str]] = {}
        owner: dict[tuple[str, str], UUID] = {}
        for iid, pid in db.execute(select(InstrumentProviderIdentifier.instrument_id, InstrumentProviderIdentifier.provider_instrument_id)
                                   .where(InstrumentProviderIdentifier.provider == "dhan", InstrumentProviderIdentifier.instrument_id.in_(ids))):
            sid, _, seg = (pid or "").partition("|")
            if sid.isdigit() and seg in {"NSE_EQ", "BSE_EQ"}:
                by_seg.setdefault(seg, []).append(sid)
                owner[(seg, sid)] = iid
        got = dhan.adapter.get_market_depth_batch(dhan.tokens["access_token"], dhan.tokens, by_seg)
        n = 0
        for key, d in got.items():
            iid = owner.get(key)
            if iid is None:
                continue
            db.merge(QuoteDepth(instrument_id=iid, captured_at=now, **d))
            n += 1
        db.commit()
    return n


_tail_offset = 0
_covered: dict[str, Any] = {"ids": frozenset(), "at": None}
_last_pass: dict[str, Any] = {}          # the newest pass's outcome, shown on the board when it is not live (so a failing fetch says why)
_last_skip_log = 0.0


def last_pass() -> dict[str, Any] | None:
    """When the newest candle pass ran and what it stored, or None before the first pass in this process."""
    return dict(_last_pass) or None


def _note_pass(now: datetime, **outcome: Any) -> None:
    _last_pass.clear()
    _last_pass.update(at=now.isoformat(), **outcome)


def covered_ids(now: datetime) -> frozenset[UUID]:
    """The live-zone stocks this loop refreshes on every pass, while its last pass is recent; empty otherwise, so nothing is left unrefreshed if this loop stops."""
    at = _covered["at"]
    return _covered["ids"] if at is not None and timedelta(0) <= now - at <= COVERED_FOR else frozenset()


def run_cycle(now: datetime | None = None, first_of_day: bool = False, include_hidden: bool = True) -> dict[str, Any] | None:
    """One pass. None when no Dhan data user exists. Rebuilds the board cache at the end so the next request is instant."""
    global _tail_offset
    from app.db import engine
    from app.services import zone_board as zb
    now = now or datetime.now(timezone.utc)
    t0 = _time.monotonic()
    with Session(engine) as db:
        user = _dhan_user(db)
        if user is None:
            _note_pass(now, stored=0, failed=0, skipped=0, reason="no Dhan market data login is set up, so no candles were fetched")
            return None
        user_id = user.id
        board = zb.get_board(db)
        top_syms, tail_syms, next_offset = plan_pass(board, first_of_day, _tail_offset)
        if not include_hidden:
            tail_syms = [s for s in tail_syms if s in board["stocks"]]
        top, tail = _ids(db, top_syms, board), _ids(db, tail_syms, board)
        shown_ids = _ids(db, sorted(board["stocks"]), board)
    depth: int | str
    from app.zone_feed import feed_current
    with Session(engine) as db:
        streamed = feed_current(db, now)
    if streamed:
        depth = "live feed"                                 # the feed socket already writes bid/ask every second: no quote request is spent
    else:
        try:
            depth = capture_depth(user_id, shown_ids)      # fallback while the feed is down: one request for every shown stock, before the candles
        except Exception as error:  # noqa: BLE001 - bid/ask is extra; the candles and the board rebuild still go ahead
            depth = f"failed: {type(error).__name__}"
    start, end = window(now, first_of_day)
    day_start, _ = window(now, True)
    starts = {iid: day_start for iid in tail}               # a tail stock is visited every few passes: ask from the open so nothing is missed (one request either way)
    ids = top + tail
    totals = {"done": 0, "failed": 0, "skipped": 0}
    reasons: dict[str, int] = {}
    skipped_tail = 0
    tail_set = set(tail)
    _covered.update(ids=frozenset(top), at=now)
    deadline = t0 + PASS_BUDGET_SECONDS
    if ids:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            for r in pool.map(lambda part: refresh_chunk(user_id, part, start, end, starts, deadline), _chunk(ids, WORKERS)):
                totals["done"] += r["done"]
                totals["failed"] += r["failed"]
                totals["skipped"] += len(r["skipped"])
                skipped_tail += sum(1 for i in r["skipped"] if i in tail_set)
                for reason, count in r.get("reasons", {}).items():
                    reasons[reason] = reasons.get(reason, 0) + count
    _tail_offset = next_offset - skipped_tail               # the slice not reached is asked first on the next pass (plan_pass takes the offset modulo the list)
    fetched = _time.monotonic() - t0
    top_reason = max(reasons, key=reasons.get) if reasons else None
    _note_pass(now, stored=totals["done"], failed=totals["failed"], skipped=totals["skipped"], reason=top_reason)
    with _build_lock, Session(engine) as db:
        zb.refresh_now(db)
    return {"reasons": reasons, "instruments": len(ids), "top": len(top), "tail": len(tail), "first_of_day": first_of_day, **totals, "bid_ask": depth, "fetch_seconds": round(fetched, 1), "total_seconds": round(_time.monotonic() - t0, 1)}


def _log_skip() -> None:
    """A pass that found no Dhan data login used to end silently; say so in the log, at most every 10 minutes."""
    global _last_skip_log
    if _time.monotonic() - _last_skip_log >= 600:
        _last_skip_log = _time.monotonic()
        logger.warning("zone_live_skipped reason=no_dhan_data_user")


async def zone_live_refresh_loop() -> None:
    first_done: date | None = None
    while True:
        wait = 30.0
        try:
            now = datetime.now(timezone.utc)
            if in_session(now):
                today = now.astimezone(IST).date()
                result = await asyncio.to_thread(run_cycle, now, first_done != today, True)
                if result is not None:
                    first_done = today
                    logger.warning("zone_live_cycle %s", result)
                else:
                    _log_skip()
                wait = seconds_to_next_pass(datetime.now(timezone.utc))
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - retried at the next pass; the board shows its own freshness state meanwhile
            _note_pass(datetime.now(timezone.utc), stored=0, failed=0, skipped=0, reason=f"the pass stopped with {type(error).__name__}")
            logger.warning("zone_live_error error_class=%s error=%s", type(error).__name__, str(error)[:200])
        await asyncio.sleep(wait)


_build_lock = threading.Lock()          # one board build at a time in this process: the 2-minute pass and the minute rebuild never build together


def seconds_to_next_minute_build(now: datetime) -> float:
    """Seconds until BOARD_DELAY_SECONDS past the next minute boundary (at least one second)."""
    into = now.second + now.microsecond / 1e6
    wait = BOARD_DELAY_SECONDS - into if into < BOARD_DELAY_SECONDS else 60 - into + BOARD_DELAY_SECONDS
    return max(1.0, wait)


def rebuild_from_feed(now: datetime | None = None) -> dict[str, Any] | None:
    """Rebuilds the stored board from what is stored now (Dhan's candles plus the minutes the live feed just finished), with no Dhan request. Skipped (None)
    while the feed is not writing or another build is running."""
    from app.db import engine
    from app.services import zone_board as zb
    from app.zone_feed import feed_current
    now = now or datetime.now(timezone.utc)
    with Session(engine) as db:
        if not feed_current(db, now):
            return None
    if not _build_lock.acquire(blocking=False):
        return None
    try:
        t0 = _time.monotonic()
        with Session(engine) as db:
            board = zb.refresh_now(db)
        return {"stocks": len(board.get("stocks", {})), "hidden": len(board.get("hidden", [])), "build_seconds": round(_time.monotonic() - t0, 1)}
    finally:
        _build_lock.release()


async def zone_board_minute_loop() -> None:
    """Session hours: the board is rebuilt a few seconds after every minute from the feed's finished minutes, so a zone shows within about a minute of its
    candle closing instead of waiting for the next 2-minute candle pass."""
    while True:
        try:
            now = datetime.now(timezone.utc)
            if in_session(now):
                result = await asyncio.to_thread(rebuild_from_feed, now)
                if result is not None:
                    logger.warning("zone_board_minute %s", result)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the next minute tries again; the 2-minute pass still rebuilds the board
            logger.warning("zone_board_minute_error error_class=%s", type(error).__name__)
        await asyncio.sleep(seconds_to_next_minute_build(datetime.now(timezone.utc)))
