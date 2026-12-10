"""Run the PM Selector pipeline for today and append one dated entry per stock to the forward
pick log. Reads from one-off CSV pulls (local Postgres is unreachable in this environment; see
docs/pm-selector-methodology.md and the pipeline module's HONESTY NOTE). Forward-only: this
script must never be pointed at historical data to manufacture a backtest for this methodology.

Run: python run_today.py <csv_dir> <output_jsonl_path> [--date YYYY-MM-DD]
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipeline import rank_universe  # noqa: E402
import nse_disclosures as nd  # noqa: E402


def _load_disclosure_cache() -> dict[str, dict]:
    out = {}
    if not nd.CACHE_DIR.exists():
        return out
    for f in nd.CACHE_DIR.glob("*.json"):
        out[f.stem] = json.loads(f.read_text())
    return out


def _parse_extra(v):
    if pd.isna(v) or v in (None, "", "null"):
        return None
    if isinstance(v, dict):
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return None


def main():
    csv_dir = Path(sys.argv[1])
    out_path = Path(sys.argv[2])
    run_date = sys.argv[4] if len(sys.argv) > 4 and sys.argv[3] == "--date" else date.today().isoformat()

    instruments = pd.read_csv(csv_dir / "pm_instruments.csv")
    fund = pd.read_csv(csv_dir / "pm_fundamentals.csv")
    fund["extra_metrics"] = fund["extra_metrics"].apply(_parse_extra)
    snaps = pd.read_csv(csv_dir / "pm_snapshots.csv")
    liq = pd.read_csv(csv_dir / "pm_liquidity.csv")

    disclosures = _load_disclosure_cache()
    out = rank_universe(instruments, fund, snaps, liq, disclosures)
    print(f"Disclosure cache covers {len(disclosures)} of {len(instruments)} instruments "
          f"(promoter-trend + auditor checks only screened for these; rest unscreened)")
    out.to_csv(csv_dir / f"pm_selector_full_{run_date}.csv", index=False)

    now = datetime.now(timezone.utc).isoformat()
    n_written = 0
    with open(out_path, "a") as fh:
        for _, r in out.iterrows():
            entry = {
                "date": run_date, "logged_at": now, "symbol": r["symbol"], "instrument_id": r["instrument_id"],
                "tier": r["tier"], "sector": r.get("sector"), "vetoed": bool(r["vetoed"]),
                "veto_reasons": r["veto_reasons"], "unscreened_checks": r["unscreened_checks"],
                "sleeves": {
                    "quality_pct_universe": r.get("quality_pct_universe"), "quality_pct_sector": r.get("quality_pct_sector"),
                    "valuation_pct_universe": r.get("valuation_pct_universe"), "valuation_pct_sector": r.get("valuation_pct_sector"),
                    "sue_pct_universe": r.get("sue_pct_universe"), "sue_pct_sector": r.get("sue_pct_sector"),
                },
                "position_worthiness": r.get("position"),
                "price_at_pick": r.get("price_at_pick"),
                "price_at_pick_basis": "market_cap / latest annual shares_outstanding (not a live quote)",
            }
            fh.write(json.dumps(entry, default=str) + "\n")
            n_written += 1

    core = out[out["tier"] == "core_candidate"].sort_values("_tier_rank_only", ascending=False)
    print(f"Logged {n_written} rows for {run_date} to {out_path}")
    print(f"Universe: {len(instruments)}  Veto-excluded: {int(out['vetoed'].sum())}  "
          f"Core candidates: {len(core)}  Watch: {(out['tier']=='watch').sum()}")
    print("\nTop core candidates:")
    print(core[["symbol", "sector", "quality_pct_universe", "valuation_pct_universe", "sue_pct_universe"]].head(15).to_string(index=False))


if __name__ == "__main__":
    main()
