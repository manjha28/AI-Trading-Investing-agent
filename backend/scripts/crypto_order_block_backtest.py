"""Pre-registered crypto order-block day-trading backtest.

Frozen rules: ``reports/2026-12-10-crypto-order-block-backtest-rules.md`` (committed before this
script ran; do not edit that file after reading results from this one). This is the crypto-market
counterpart of ``backend/app/research/order_block_day`` (NSE equities, see
``reports/2026-12-10-order-block-day-trading.md``) — NOT a copy of it: no session, no IST clock, a
rolling hold-bar cap instead of a 15:15 flatten, Delta's own fee schedule instead of Dhan's.

Reuses ``app.services.zone_board.find_zones`` (asset-agnostic numpy in/out, same function the live
Crypto Zone Board calls) and the exact ``CryptoZoneConfig`` impulse/break/back-bar values from
``app.services.crypto_zone_board``. Fetches fresh 5m history directly from Delta's public,
unauthenticated REST API (the same endpoint ``app.crypto_delta.candles.fetch_range`` already calls
in production) because the app's own stored ``crypto_candles`` table only holds a rolling 3-day
window per the live board's ``LOOKBACK_DAYS`` — checked directly, logged in the frozen rules file.
Nothing here writes to the database or touches any live/cached table.

No LLM calls. No look-ahead: every decision at bar k uses only bars <= k; a trade's first possible
fill is the bar strictly after the signal bar.

Run: python scripts/crypto_order_block_backtest.py
"""
from __future__ import annotations

import json
import random
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.crypto_delta.candles import fetch_range  # noqa: E402
from app.services.crypto_zone_board import CFG as CRYPTO_CFG  # noqa: E402
from app.services.zone_board import find_zones  # noqa: E402

SYMBOLS = ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "DOGEUSD", "ADAUSD", "AVAXUSD", "LINKUSD",
           "LTCUSD", "BCHUSD", "AAVEUSD", "ARBUSD", "APTUSD", "NEARUSD", "DOTUSD"]
RESOLUTION = "5m"
LOOKBACK_DAYS = 370           # a little over a year, matching what was confirmed available for every symbol
RETEST_WAIT_BARS = 12         # 1 hour of 5m bars, same as the equity main rule
HOLD_CAP_BARS = 288           # 24 hours of 5m bars - crypto's own "flatten", no session close to anchor to
MIN_R_PCT, MAX_R_PCT = 0.15, 4.0   # wider ceiling than equity's 1.5%: matches CryptoZoneConfig.max_distance_pct=4.0
ROUND_TRIP_COST_PCT = CRYPTO_CFG.round_trip_cost_pct   # 0.118%, Delta India taker+GST, both sides - from the live service, not re-derived
TARGET_MULTS = {"1R": 1.0, "1.5R": 1.5, "2R": 2.0, "3R": 3.0}
MAIN_TARGET = "2R"            # chosen before running, mirrors the equity main rule
TRAIN_FRACTION = 0.70
RANDOM_DRAWS_PER_TRADE = 20
SEED = 20261210               # frozen, matches the date of the rules file - not tuned after seeing results

OUT_DIR = BACKEND.parent / "reports" / "2026-12-10-crypto-order-block-backtest-results.json"


@dataclass
class Candle:
    t: datetime
    o: float
    h: float
    l: float
    c: float
    v: float


def fetch_symbol(symbol: str, now: datetime) -> list[Candle]:
    start = now - timedelta(days=LOOKBACK_DAYS)
    rows, rejected = fetch_range(symbol, RESOLUTION, start, now)
    if rejected:
        print(f"  {symbol}: {rejected} rejected rows from Delta")
    return [Candle(r.open_time, float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)) for r in rows]


def find_gaps(candles: list[Candle]) -> int:
    step = timedelta(minutes=5)
    return sum(1 for a, b in zip(candles, candles[1:]) if b.t - a.t > step)


def zones_for(candles: list[Candle]) -> list[dict[str, Any]]:
    o = np.array([c.o for c in candles]); h = np.array([c.h for c in candles])
    l = np.array([c.l for c in candles]); c = np.array([c.c for c in candles]); v = np.array([c.v for c in candles])
    start = CRYPTO_CFG.break_bars + 1
    out = []
    for d in (1, -1):
        out.extend(find_zones(o, h, l, c, v, d, start, CRYPTO_CFG))
    return out


def simulate(z: dict[str, Any], candles: list[Candle]) -> dict[str, Any] | None:
    """One OB zone -> at most one trade record, or None if it never qualifies for a trade. Retest entry
    only (frozen rules); stop = far edge minus 0.1xATR; targets are fixed R-multiples; hold cap substitutes
    for equity's session flatten. No lookahead: entry_bar is strictly after the impulse bar."""
    n = len(candles)
    i, d = z["impulse"], z["direction"]
    lo, hi, atr = z["lo"], z["hi"], z["atr"]
    if not atr or atr <= 0:
        return None
    far_edge = lo if d > 0 else hi
    stop = far_edge - 0.1 * atr * d

    entry_bar = entry_price = None
    for m in range(i + 1, min(n, i + 1 + RETEST_WAIT_BARS)):
        cm = candles[m]
        mitigated = (cm.c < lo) if d > 0 else (cm.c > hi)
        if mitigated:
            break
        retested = (cm.l <= hi) if d > 0 else (cm.h >= lo)
        if retested:
            edge = hi if d > 0 else lo
            gapped = (cm.o < edge) if d > 0 else (cm.o > edge)
            entry_bar, entry_price = m, (cm.o if gapped else edge)
            break
    if entry_bar is None or entry_price is None or entry_price <= 0:
        return None

    risk = abs(entry_price - stop)
    r_pct = risk / entry_price * 100
    if r_pct < MIN_R_PCT or r_pct > MAX_R_PCT:
        return None

    targets = {k: entry_price + mult * risk * d for k, mult in TARGET_MULTS.items()}
    cap_bar = min(n - 1, entry_bar + HOLD_CAP_BARS)

    outcomes: dict[str, tuple[str, int, float]] = {}
    board_exit = None  # board's own rule: close of first candle closing beyond the far edge, from entry_bar
    for m in range(entry_bar, cap_bar + 1):
        cm = candles[m]
        if board_exit is None:
            closed_through = (cm.c < lo) if d > 0 else (cm.c > hi)
            if closed_through:
                board_exit = (m, cm.c)
        hit_stop = (cm.l <= stop) if d > 0 else (cm.h >= stop)
        for tk, tp in targets.items():
            if tk in outcomes:
                continue
            hit_t = (cm.h >= tp) if d > 0 else (cm.l <= tp)
            if hit_stop:
                outcomes[tk] = ("loss", m, stop)
            elif hit_t:
                outcomes[tk] = ("win", m, tp)
        if len(outcomes) == len(targets):
            break
    for tk in targets:
        if tk not in outcomes:
            outcomes[tk] = ("scratch", cap_bar, candles[cap_bar].c)
    if board_exit is None:
        board_exit = (cap_bar, candles[cap_bar].c)

    row: dict[str, Any] = {"direction": d, "impulse_bar": i, "entry_bar": entry_bar, "entry_price": entry_price,
                           "risk_pct": r_pct, "entry_time": candles[entry_bar].t.isoformat()}
    for tk, (outc, bar, px) in outcomes.items():
        r_mult = (px - entry_price) / risk * d
        net_pct = r_mult_to_net_pct(d, entry_price, px)
        row[f"{tk}_outcome"] = outc
        row[f"{tk}_r_mult"] = r_mult
        row[f"{tk}_net_pct"] = net_pct
    br_r_mult = (board_exit[1] - entry_price) / risk * d
    row["board_rule_net_pct"] = r_mult_to_net_pct(d, entry_price, board_exit[1])
    row["board_rule_r_mult"] = br_r_mult
    return row


def r_mult_to_net_pct(direction: int, entry: float, exit_: float) -> float:
    gross_pct = (exit_ - entry) / entry * 100 * direction
    return gross_pct - ROUND_TRIP_COST_PCT


def random_control(candles: list[Candle], direction: int, risk_pct: float, hold_bars: int, rng: random.Random) -> float | None:
    """One random-entry trade: same symbol, same direction, same stop/target distance (in % of entry price),
    same hold cap as the real trade it is matched to. Returns net pct, or None if the draw is unusable
    (too close to either end of the series to evaluate the full hold window)."""
    n = len(candles)
    if n < hold_bars + 2:
        return None
    m = rng.randint(0, n - hold_bars - 2)
    entry = candles[m].o
    if entry <= 0:
        return None
    risk = entry * risk_pct / 100
    stop = entry - risk * direction
    targets = {k: entry + mult * risk * direction for k, mult in TARGET_MULTS.items()}
    tp = targets[MAIN_TARGET]
    exit_price = candles[min(n - 1, m + hold_bars)].c
    for k in range(m, min(n, m + hold_bars + 1)):
        ck = candles[k]
        hit_stop = (ck.l <= stop) if direction > 0 else (ck.h >= stop)
        hit_t = (ck.h >= tp) if direction > 0 else (ck.l <= tp)
        if hit_stop:
            exit_price = stop
            break
        if hit_t:
            exit_price = tp
            break
    return r_mult_to_net_pct(direction, entry, exit_price)


def summarize(rows: list[dict[str, Any]], target: str) -> dict[str, Any]:
    outc_key, r_key, net_key = f"{target}_outcome", f"{target}_r_mult", f"{target}_net_pct"
    n = len(rows)
    if n == 0:
        return {"n": 0}
    wins = sum(1 for r in rows if r[outc_key] == "win")
    gross_r = [r[r_key] for r in rows]
    net_pct = [r[net_key] for r in rows]
    gains = sum(x for x in net_pct if x > 0)
    losses = -sum(x for x in net_pct if x < 0)
    pf = (gains / losses) if losses > 0 else float("inf")
    return {
        "n": n, "win_pct": round(100 * wins / n, 1),
        "avg_r_gross": round(float(np.mean(gross_r)), 3),
        "expectancy_bps_net": round(float(np.mean(net_pct)) * 100, 2),
        "profit_factor_net": round(pf, 3) if pf != float("inf") else None,
    }


def robustness_drop_best(rows: list[dict[str, Any]], target: str, k: int = 10) -> dict[str, Any]:
    net_key = f"{target}_net_pct"
    if len(rows) <= k:
        return {"n": len(rows), "note": "fewer trades than k, skipped"}
    sorted_rows = sorted(rows, key=lambda r: -r[net_key])
    remaining = sorted_rows[k:]
    return {"mean_net_pct_with_all": round(float(np.mean([r[net_key] for r in rows])), 4),
            "mean_net_pct_drop_best_10": round(float(np.mean([r[net_key] for r in remaining])), 4)}


def main() -> None:
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    print(f"Fetching {len(SYMBOLS)} symbols, {LOOKBACK_DAYS} days, {RESOLUTION} candles, as of {now.isoformat()}")
    per_symbol: dict[str, list[Candle]] = {}
    coverage: dict[str, Any] = {}
    for sym in SYMBOLS:
        candles = fetch_symbol(sym, now)
        gaps = find_gaps(candles)
        coverage[sym] = {"bars": len(candles), "gaps_gt_5m": gaps, "start": candles[0].t.isoformat() if candles else None, "end": candles[-1].t.isoformat() if candles else None}
        per_symbol[sym] = candles
        print(f"  {sym}: {len(candles)} bars, {gaps} gaps, {candles[0].t.date() if candles else '-'} .. {candles[-1].t.date() if candles else '-'}")

    rng = random.Random(SEED)
    all_rows: list[dict[str, Any]] = []
    control_rows: list[float] = []
    for sym, candles in per_symbol.items():
        if len(candles) < CRYPTO_CFG.min_candles + CRYPTO_CFG.atr_len + 50:
            print(f"  skipping {sym}: too few bars for a meaningful walk-forward split")
            continue
        split = int(len(candles) * TRAIN_FRACTION)
        zones = zones_for(candles)
        for z in zones:
            row = simulate(z, candles)
            if row is None:
                continue
            row["symbol"] = sym
            row["split"] = "in_sample" if row["entry_bar"] < split else "out_of_sample"
            all_rows.append(row)
            for _ in range(RANDOM_DRAWS_PER_TRADE):
                c = random_control(candles, row["direction"], row["risk_pct"], HOLD_CAP_BARS, rng)
                if c is not None:
                    control_rows.append(c)

    print(f"\nTotal qualifying trades: {len(all_rows)}")
    in_rows = [r for r in all_rows if r["split"] == "in_sample"]
    out_rows = [r for r in all_rows if r["split"] == "out_of_sample"]
    long_out = [r for r in out_rows if r["direction"] > 0]
    short_out = [r for r in out_rows if r["direction"] < 0]

    main_table = {
        "in_sample_combined": summarize(in_rows, MAIN_TARGET),
        "out_of_sample_combined": summarize(out_rows, MAIN_TARGET),
        "out_of_sample_long": summarize(long_out, MAIN_TARGET),
        "out_of_sample_short": summarize(short_out, MAIN_TARGET),
        "out_of_sample_board_rule": {
            "n": len(out_rows),
            "expectancy_bps_net": round(float(np.mean([r["board_rule_net_pct"] for r in out_rows])) * 100, 2) if out_rows else None,
        },
    }
    variants = {t: summarize(out_rows, t) for t in TARGET_MULTS}
    control_mean_net_pct = round(float(np.mean(control_rows)), 4) if control_rows else None
    control_win_pct = round(100 * sum(1 for x in control_rows if x > 0) / len(control_rows), 1) if control_rows else None
    real_mean_net_pct = round(float(np.mean([r[f"{MAIN_TARGET}_net_pct"] for r in out_rows])), 4) if out_rows else None
    real_win_pct = round(100 * sum(1 for r in out_rows if r[f"{MAIN_TARGET}_outcome"] == "win") / len(out_rows), 1) if out_rows else None
    robustness = robustness_drop_best(out_rows, MAIN_TARGET)

    result = {
        "frozen_rules": "reports/2026-12-10-crypto-order-block-backtest-rules.md",
        "generated_at": now.isoformat(), "symbols": SYMBOLS, "lookback_days": LOOKBACK_DAYS,
        "round_trip_cost_pct": ROUND_TRIP_COST_PCT, "coverage": coverage,
        "main_table": main_table, "variants_by_target": variants,
        "control": {"n": len(control_rows), "mean_net_pct": control_mean_net_pct, "win_pct": control_win_pct,
                    "real_n": len(out_rows), "real_mean_net_pct": real_mean_net_pct, "real_win_pct": real_win_pct},
        "robustness_drop_best_10": robustness,
    }
    OUT_DIR.parent.mkdir(parents=True, exist_ok=True)
    OUT_DIR.write_text(json.dumps(result, indent=2, default=str))
    print(f"\nWrote {OUT_DIR}")
    print(json.dumps(main_table, indent=2))
    print("\nControl:", result["control"])
    print("\nRobustness:", robustness)


if __name__ == "__main__":
    main()
