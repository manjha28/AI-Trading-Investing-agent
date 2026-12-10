"""Persist a compact history of what the Zone Board showed, not just its live state (explicit user request).

Standalone and read-only against zone_board itself: calls the existing app.services.zone_board.get_board(db) (same
cache/build path everything else uses, so this never duplicates zone-detection computation) and writes one row per
listed zone into a new, additive-only table. Never touches zone_board.py.

Run from backend/:  python scripts/snapshot_zone_board.py        (loops every 5 minutes during market hours)
                     python scripts/snapshot_zone_board.py --once  (single snapshot, for testing)
"""
from __future__ import annotations

import sys
import time
from datetime import datetime, time as dtime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import settings  # noqa: E402
from app.services import zone_board as zb  # noqa: E402
from app.services.trading_calendar import TRADING, classify_day  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
CYCLE_SECONDS = 300

DDL = """
CREATE TABLE IF NOT EXISTS zone_board_snapshots (
    id BIGSERIAL PRIMARY KEY,
    taken_at TIMESTAMPTZ NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    lo NUMERIC(20,4),
    hi NUMERIC(20,4),
    status TEXT,
    impulse_time TIMESTAMPTZ,
    distance_pct NUMERIC(10,4),
    checks_passed INTEGER,
    last_price NUMERIC(20,4)
);
CREATE INDEX IF NOT EXISTS ix_zone_board_snapshots_taken_at ON zone_board_snapshots (taken_at);
CREATE INDEX IF NOT EXISTS ix_zone_board_snapshots_symbol ON zone_board_snapshots (symbol, taken_at);
"""


def market_open_now(now: datetime) -> bool:
    ist = now.astimezone(IST)
    return classify_day(ist.date(), "equity_in") == TRADING and dtime(9, 15) <= ist.time() < dtime(15, 30)


def ensure_table(eng) -> None:
    with eng.begin() as conn:
        conn.execute(text(DDL))


def snapshot_once(db: Session, now: datetime) -> int:
    board = zb.get_board(db, now)
    rows = []
    for s in board["stocks"].values():
        for direction, z in s["zones"].items():
            rows.append({
                "taken_at": now, "symbol": s["symbol"], "direction": direction,
                "lo": z.get("lo"), "hi": z.get("hi"), "status": z.get("status"),
                "impulse_time": z.get("impulse_time"), "distance_pct": z.get("distance_pct"),
                "checks_passed": z.get("passed"), "last_price": s.get("last"),
            })
    if rows:
        db.execute(text("""INSERT INTO zone_board_snapshots (taken_at, symbol, direction, lo, hi, status, impulse_time, distance_pct, checks_passed, last_price)
                            VALUES (:taken_at, :symbol, :direction, :lo, :hi, :status, :impulse_time, :distance_pct, :checks_passed, :last_price)"""), rows)
        db.commit()
    return len(rows)


def main() -> None:
    once = "--once" in sys.argv
    eng = create_engine(settings.database_url)
    ensure_table(eng)
    print("zone_board_snapshots table ready", flush=True)
    while True:
        now = datetime.now(timezone.utc)
        if once or market_open_now(now):
            try:
                with Session(eng) as db:
                    n = snapshot_once(db, now)
                print(f"{datetime.now(IST):%H:%M:%S} snapshot: {n} zone rows", flush=True)
            except Exception as e:  # noqa: BLE001 - one bad cycle must never kill the loop
                print(f"{datetime.now(IST):%H:%M:%S} snapshot FAILED: {type(e).__name__}: {e}", flush=True)
            if once:
                return
        else:
            print(f"{datetime.now(IST):%H:%M:%S} market closed, sleeping", flush=True)
        time.sleep(CYCLE_SECONDS if market_open_now(now) else 120)


if __name__ == "__main__":
    main()
