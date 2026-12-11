"""Train the engine v4 model layer from the labelled replay setups in win_confidence_model.json and write engine_v4_model.json.
Run from backend/:  python scripts/train_engine_v4.py
Each horizon's model is used by the engine only if it passes its walk-forward test (AUC >= 0.58 and a Brier score better than the base rate)."""
import json
import sys

sys.path.insert(0, ".")
from app.services import engine_v4, win_confidence  # noqa: E402

model = engine_v4.train_model(json.loads(win_confidence.MODEL_PATH.read_text()))
engine_v4.MODEL_PATH.write_text(json.dumps(model, separators=(",", ":")))
for h, hz in model["horizons"].items():
    print(h, hz["n"], hz["validation"])
