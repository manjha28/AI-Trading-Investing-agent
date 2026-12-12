"""Train the engine v4 wider model from the stored daily bars of every tracked stock and write it where the app reads it.
Run on the server (deploy/vm/train-engine-wide.sh does this), from backend/:  python scripts/train_engine_v4_wide.py --out /out/engine_v4_wide_model.json
Read-only against the database: it reads market_bars and instruments and writes only the model file. Each horizon counts in the confidence score only if it
passes its walk-forward test (see app/services/engine_v4_wide.py). Decision support, not investment advice."""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, ".")
from sqlalchemy.orm import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import engine_v4_wide  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--out", default=str(engine_v4_wide.MODEL_PATH))
a = ap.parse_args()
t0 = time.time()
with Session(engine) as db:
    bars = engine_v4_wide.load_bars(db)
print(f"loaded {len(bars):,} daily bars for {bars['symbol'].nunique()} stocks, {bars['d'].min().date()} .. {bars['d'].max().date()}", flush=True)
model = engine_v4_wide.train(bars)
out = Path(a.out)
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(model, separators=(",", ":")))
for h, hz in model["horizons"].items():
    v = hz["validation"]
    print(f"{h:10s} rows {hz['n']:>8,}  AUC {v.get('auc')}  needs {v.get('min_auc')}  beats base rate {None if v.get('brier') is None else v['brier'] < v['brier_base_rate']}  "
          f"top-10% win rate {v.get('top_decile_win_rate')} vs {v.get('base_rate_tested')}  -> {'USED in the score' if v.get('passed') else 'learning, not used'}"
          + (f"  ({v['note']})" if v.get("note") else ""))
print(f"wrote {out} in {time.time() - t0:.0f}s")
