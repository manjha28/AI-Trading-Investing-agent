"""Compare versions of the engine v4 wider model on the server's own stored bars, without changing anything: it prints, per horizon, the walk-forward
score of each step from the 0.1 model to 0.2, so a change is kept only when the data says it helps.
Run on the server (deploy/vm/engine-wide-experiments.sh), from backend/:  python scripts/engine_wide_experiments.py
Read-only: it reads market_bars and instruments and writes nothing. Decision support, not investment advice."""
import sys
import time

sys.path.insert(0, ".")
from sqlalchemy.orm import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import engine_v4_wide as w  # noqa: E402

STEPS = [
    ("0.1: eleven scanner features", w.DESIGN_V1),
    ("+ eight more stock features", {**w.DESIGN_V1, "ranked": w.RANKED}),
    ("+ market-wide interactions", {**w.DESIGN, "tails": None}),
    ("+ train on clearer rows (0.2)", w.DESIGN),
]

t0 = time.time()
with Session(engine) as db:
    bars = w.load_bars(db)
print(f"loaded {len(bars):,} daily bars for {bars['symbol'].nunique()} stocks, {bars['d'].min().date()} .. {bars['d'].max().date()}", flush=True)
feat = w.ranked_features(bars)
print(f"features ready in {time.time() - t0:.0f}s; the mark is AUC >= {w.walk_forward(w.labelled(feat, 'swing').head(0))['min_auc']} and Brier better than "
      "the base rate", flush=True)
for h in w.HORIZON_DAYS:
    rows = w.labelled(feat, h)
    print(f"\n{h} ({len(rows):,} rows with a known outcome, every step tested on the same rows)")
    for name, design in STEPS:
        v = w.walk_forward(rows, design=design)
        beats = None if v.get("brier") is None else v["brier"] < v["brier_base_rate"]
        periods = " ".join(str(p["auc"]) for p in v.get("per_period", []))
        print(f"  {name:32s} AUC {v.get('auc')}  beats base rate {beats}  top-10% win {v.get('top_decile_win_rate')} vs {v.get('base_rate_tested')}  "
              f"periods [{periods}]  {'PASSES' if v.get('passed') else 'below the mark'}", flush=True)
print(f"\ndone in {time.time() - t0:.0f}s")
