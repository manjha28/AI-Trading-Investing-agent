"""Fill the delivery_percentages table for the stocks the app tracks from the delivery files that scripts/build_engine_history_nse.py already downloaded (no new requests),
so the 0.3 wider model has today's 20 and 120 session delivery readings from the first day. Adds only days and stocks not already stored.
Run from backend/:  python scripts/load_delivery_from_cache.py --cache /work/raw [--days 200]"""
import argparse
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, ".")
import pandas as pd  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import delivery_ingest as di  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--cache", required=True)
ap.add_argument("--days", type=int, default=200, help="calendar days back from today")
a = ap.parse_args()
since = date.today() - timedelta(days=a.days)
files = sorted(p for p in (Path(a.cache) / "deliv").glob("*.csv") if datetime.strptime(p.stem, "%Y%m%d").date() >= since)
stored = 0
with Session(engine) as db:
    syms = di.tracked_symbols(db)
    for p in files:
        df = pd.read_csv(p, dtype={"symbol": str, "series": str}).dropna(subset=["deliv_per"])
        rows = [(r.symbol, r.series, Decimal(str(round(float(r.deliv_per), 2)))) for r in df.itertuples()]
        stored += di.store(db, datetime.strptime(p.stem, "%Y%m%d").date(), rows, syms)
print(f"delivery: {len(files)} days read from the cache, {stored} new rows stored for tracked stocks", flush=True)
