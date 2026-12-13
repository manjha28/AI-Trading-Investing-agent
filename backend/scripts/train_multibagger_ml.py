"""Train and test the ML multibagger scanner, then write app/research/multibagger_ml/model.json (only with --write).

Run from backend/:
    python scripts/train_multibagger_ml.py --csv /path/to/history          # files from a long-history source (see app/research/multibagger_ml/history.py for the columns)
    python scripts/train_multibagger_ml.py --db                             # the app's own stored data (3-4 years today: reports that it is too shallow)
    add --write to save the model file the app reads; --horizon 5 --multiple 5 to test 5x in 5 years instead of the default 3x in 3 years.

Read-only on the database. Makes no network call. The pass criteria are fixed in config.py before the run; the model counts as 'passed' only if every one holds."""
import argparse
import json
import sys
from dataclasses import replace

sys.path.insert(0, ".")
from app.research.multibagger_ml import scanner  # noqa: E402
from app.research.multibagger_ml.config import DEFAULT  # noqa: E402
from app.research.multibagger_ml.history import load_csv, load_db  # noqa: E402

ap = argparse.ArgumentParser()
src = ap.add_mutually_exclusive_group(required=True)
src.add_argument("--csv", help="folder with fundamentals.csv, prices.csv and the optional splits / delistings / benchmark files")
src.add_argument("--db", action="store_true", help="use the app's stored data")
ap.add_argument("--horizon", type=int, default=DEFAULT.label.horizon_years)
ap.add_argument("--multiple", type=float, default=DEFAULT.label.multiple)
ap.add_argument("--write", action="store_true", help="save model.json for the app to read")
ap.add_argument("--out", default="", help="with --write: save the model here instead (the server's var folder, which the app reads first)")
a = ap.parse_args()

cfg = replace(DEFAULT, label=replace(DEFAULT.label, horizon_years=a.horizon, multiple=a.multiple))
if a.csv:
    hist = load_csv(a.csv)
else:
    from sqlalchemy.orm import Session

    from app.db import engine
    with Session(engine) as db:
        hist = load_db(db)
print(f"source: {hist.source}; stocks with prices: {len(hist.prices)}; statement rows: {len(hist.fundamentals)}; data end: {hist.data_end}", flush=True)
doc = scanner.train(hist, cfg)
s = doc["validation"]["summary"]
print(json.dumps({k: doc.get(k) for k in ("state", "reason", "rows", "labelled_rows", "labelled_cohorts", "positives")}, indent=1))
print("statement coverage of priced stocks:", doc["coverage"].get("statement_coverage"), "| delisting records:", doc["coverage"].get("has_delisting_records"))
for c in doc["validation"]["cohorts"]:
    print(f"  {c['t0']}  n={c['n']:5d}  base={c['base_rate']:.3f}  auc={c['auc']}  top-decile hit={c['top_hit_rate']:.3f}  lift={c['lift']}  baseline lift={c['baseline_lift']}"
          f"  wipeouts top/all={c['top_wipeout_rate']:.3f}/{c['all_wipeout_rate']:.3f}")
print(json.dumps(s, indent=1))
if a.write:
    from pathlib import Path
    target = Path(a.out) if a.out else scanner.MODEL_PATH
    scanner.save(doc, target)
    print("wrote", target)
