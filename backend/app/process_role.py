"""Which process runs which background job (PROCESS_ROLE). The web process serves the pages and keeps the live market feeds, the zone board, alerts and every
order path; the worker process runs the long, CPU-heavy passes (whole-market research, the IPO watch with its document reading and BSE browser, news, valuations,
candle backfills, and queued backtests and scans), so they no longer hold Python's lock while a page is being answered.

"all" (the default, for tests and a single-process setup) runs everything in one process as before. Each role has its own leader lock, so the web process and the
worker each elect their own loops and never block each other."""
from __future__ import annotations

from app.config import settings

WORKER_LOOPS = frozenset({
    "research_daily", "ipo_watch", "news_ingest", "news_sentiment", "valuation_refresh", "fundamentals", "corporate_actions",
    "master_bars", "minute_completion", "history_tiers", "daily_closes", "jobs",
    "daily_report",         # rebuilds a stale stored Daily report; the web process only serves the stored copy (report_store.serve)
    "zone_live",            # zone board: Dhan candles + the CPU-heavy board build every 2 minutes; the web process reads the stored board (zone_board.get_board)
    "zone_minute_board",    # zone board: rebuilt every minute from the feed's finished minutes (no Dhan request)
})
WEB_LOCK_KEY = 7_201_126_001        # the key every process used before the split, kept for the web process and for "all"
WORKER_LOCK_KEY = 7_201_126_002


def role() -> str:
    r = (settings.process_role or "all").strip().lower()
    return r if r in {"all", "web", "worker"} else "all"


def runs_here(name: str) -> bool:
    r = role()
    if r == "all":
        return True
    return (name in WORKER_LOOPS) == (r == "worker")


def serves_web() -> bool:
    """True where the live feeds, page caches and start-up switches belong (the web process, or the single process of "all")."""
    return role() != "worker"


def lock_key() -> int:
    return WORKER_LOCK_KEY if role() == "worker" else WEB_LOCK_KEY
