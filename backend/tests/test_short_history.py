"""A recent listing gets a limited swing and positional read from its daily candles, never an enter-now."""
import numpy as np
import pandas as pd

from app.services import technical_engine as te


def _frame(n: int, drift: float = 0.004, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2026-09-01", periods=n)
    c = 100 * np.cumprod(1 + rng.normal(drift, 0.02, n))
    return pd.DataFrame({"open": c * 0.995, "high": c * 1.01, "low": c * 0.985, "close": c, "volume": rng.integers(100_000, 500_000, n).astype(float)}, index=idx)


def test_new_listing_gets_limited_swing_and_positional_reads():
    out = te.analyze(_frame(34))["horizons"]
    for h in ("swing", "positional"):
        assert out[h]["status"] == "available"
        assert out[h]["primary_timeframe"] == "daily"
        assert out[h]["limited_history"].startswith("Short history: only 34 completed daily candles")
        assert out[h]["entry_status"] != "ENTER_NOW"
    assert out["long_term"]["status"] == "unavailable"


def test_never_enter_now_on_short_history_even_in_a_strong_run():
    for seed in range(8):
        out = te.analyze(_frame(45, drift=0.012, seed=seed))["horizons"]
        for h in ("swing", "positional"):
            if out[h]["status"] == "available":
                assert out[h]["entry_status"] != "ENTER_NOW"
                assert not (out[h].get("v2") or {}).get("ready_to_buy")


def test_too_few_candles_stays_unavailable():
    out = te.analyze(_frame(te.SHORT_MIN_D - 1))["horizons"]
    assert all(v["status"] == "unavailable" for v in out.values())


def test_full_history_is_unchanged():
    out = te.analyze(_frame(400))["horizons"]
    assert out["swing"]["primary_timeframe"] == "daily" and not out["swing"]["limited_history"]
    assert out["positional"]["primary_timeframe"] == "weekly" and not out["positional"]["limited_history"]
