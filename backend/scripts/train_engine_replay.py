"""Test and train the wider engine model 0.3 on the engine replay (scripts/build_engine_replay.py), then save it where the app reads it.

Run from backend/ (deploy/vm/build-engine-replay.sh runs it on the server):
    python scripts/train_engine_replay.py --replay /work/replay [--experiments] [--out /out/engine_v4_wide_model.json]

--experiments prints, for each horizon and for both questions (beats the day's median; the card's plan reaches T1 before the stop), the walk-forward score as each kind of input
is added, and each kind alone, on the same rows and test years. --out writes the model file; without it nothing is saved. Reads only files."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, ".")
from app.research.engine_replay import model as M  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--replay", required=True)
ap.add_argument("--out", default="")
ap.add_argument("--experiments", action="store_true")
a = ap.parse_args()

df = M.load_rows(a.replay)
if df.empty:
    sys.exit("No replayed rows found: run scripts/build_engine_replay.py first.")
print(f"{len(df)} rows, {df['symbol'].nunique()} stocks, {df['d'].min().date()} to {df['d'].max().date()}", flush=True)

if a.experiments:
    for key, rows in M.experiments(df).items():
        h, kind = key.split("/")
        print(f"\n{h}, {'beats the median stock' if kind == 'beat' else 'card plan reaches T1 before the stop'} (bar: AUC 0.58)", flush=True)
        for r in rows:
            extra = ""
            if r.get("top_decile_win_rate") is not None:
                extra = f"  top 10% win {r['top_decile_win_rate']:.3f} vs {r['base_rate_tested']:.3f}"
            if r.get("avg_r_top_decile") is not None:
                extra += f"  avg R top 10% {r['avg_r_top_decile']:+.2f} vs all {r['avg_r_all']:+.2f}"
            print(f"  {r['step']:<48} inputs {r['inputs']:>3}  AUC {r['auc'] if r['auc'] is not None else '-':<6} {'passes' if r.get('passed') else ''}{extra}"
                  f"{'  ' + r['note'] if r.get('note') else ''}", flush=True)

if a.out:
    model = M.train(df, datetime.now(timezone.utc).isoformat(), sample={"rows": int(len(df)), "stocks": int(df["symbol"].nunique()),
                                                                        "first": str(df["d"].min().date()), "last": str(df["d"].max().date()),
                                                                        "universe": "the 500 most traded NSE stocks on each replayed date since 2012, delisted companies included"})
    Path(a.out).write_text(json.dumps(model))
    print("\nsaved", a.out, flush=True)
    for h, hz in model["horizons"].items():
        v, c = hz["validation"], hz["card"]["validation"]
        print(f"  {h}: beats the median AUC {v.get('auc')} {'passes' if v.get('passed') else 'below the bar'}; card plan AUC {c.get('auc')}"
              f" {'passes' if c.get('passed') else 'below the bar'}", flush=True)
