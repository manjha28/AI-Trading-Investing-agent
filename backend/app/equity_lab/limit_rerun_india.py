"""India strategies of the last week, re-run with the limit-order model in app.equity_lab.limit_exec. Research only: stored candles, no broker, no orders.
Run from backend/:  PYTHONPATH=.:../diagnostics/research_lab/.pylibs python -m app.equity_lab.limit_rerun_india [step ...]
"""
from __future__ import annotations

import json
import pickle
import sys
import traceback
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from app.equity_lab import index_options_common as c
from app.equity_lab import limit_exec as L
from app.equity_lab import shortlist_india as SI

OUT = c.ROOT / "data" / "limit_rerun"
RESULTS: list = []
EOD = c.slot("15:15")


def stamp(d: date) -> int:
    """Epoch seconds of 09:15 IST."""
    return int(datetime(d.year, d.month, d.day, 3, 45, tzinfo=timezone.utc).timestamp())


def epoch_day(d: date) -> int:
    return (d - date(1970, 1, 1)).days


def record(strategy: str, variant: str, unit: str, rows: dict, previous: list, cut: date, own_limit: bool = False, note: str = "") -> None:
    """previous: [(day, net in the report's unit)] under the old cost model; cut: first day of the final check."""
    old = [x for d, x in previous if d >= cut]
    RESULTS.append({"strategy": strategy, "variant": variant, "market": "india", "unit": unit, "cut": float(epoch_day(cut) * 86400 - 19800),
                    "previous": float(np.mean(old)) if old else None, "previous_n": len(old), "rows": rows["a"], "rows_b": rows["b"], "own_limit": own_limit, "note": note})
    scale = 1e4 if unit == "bps" else 1 if unit == "Rs per lot" else 100
    final = [r for r in rows["a"] if r["day"] >= epoch_day(cut) and r["filled"]]
    print(strategy, variant, "| prev", round(float(np.mean(old)), 2) if old else None, "| new B", round(float(np.mean([r["net_B"] for r in final])) * scale, 2) if final else None,
          "n", len(final), flush=True)


# ───────────────────────── option legs and index futures ─────────────────────────
def option_bars(cube: dict, d: date, side: str, strike: float, underlying: str, index: np.ndarray, iv_hint: float | None = None) -> L.Bars | None:
    """One strike's minutes. A minute with no print is ESTIMATED from the index with the strike's last implied volatility, as the original studies did: never frozen
    at an old price and never dropped (that would hide the large moves). `index` is that day's [minute, ohlc]; `iv_hint` (a fraction) is used when the strike has no row."""
    col = int(np.searchsorted(cube["strikes"], strike))
    years = c.years_to_expiry(underlying, d, c.slot("12:00"))
    spot = pd.Series(index[:, 3]).ffill().bfill().to_numpy()
    if col < len(cube["strikes"]) and cube["strikes"][col] == strike:
        o, h, low, close, _ = c.priced(cube[side], col, 0, c.MINUTES - 1, spot, float(strike), years, side == "CE")
    elif iv_hint is not None:
        o = h = low = close = np.maximum(c.bs_price(spot, float(strike), np.full(c.MINUTES, iv_hint), years, side == "CE"), 0.05)
    else:
        return None
    return L.Bars(stamp(d) + 60 * np.arange(c.MINUTES), o, h, low, close, 0.05, 60)


def iv_at(cube: dict, side: str, strike: float, minute: int) -> float:
    col = int(np.searchsorted(cube["strikes"], strike))
    iv = float(cube[side]["iv"][minute, col]) / 100 if col < len(cube["strikes"]) else float("nan")
    return iv if iv > 0 else 0.15


def minute_bars(d: date, m: np.ndarray, tick: float = 0.05) -> L.Bars:
    return L.Bars(stamp(d) + 60 * np.arange(len(m)), m[:, 0], m[:, 1], m[:, 2], m[:, 3], tick, 60)


def option_costs(underlying: str, d: date):
    lot = c.lot_size(underlying, d)

    def costs(b, it, entry, fills):
        orders = [(it.side, entry, lot)] + [(-it.side, price, share * lot) for _, price, share, _ in fills]
        base = c.charges(underlying, d, orders) / (it.price * lot)
        return {"A": base, "B": base + 2 * L.INDIA_SLIP_RS / it.price, "Bbps": base + 2 * it.extra["reliance_bps"] / 1e4}

    return costs


def futures_costs(d: date):
    stt = 0.000125 if d < date(2024, 10, 1) else 0.0002 if d < date(2026, 4, 1) else 0.0005

    def costs(b, it, entry, fills):
        total = 0.0
        for side, price, share in [(it.side, entry, 1.0)] + [(-it.side, p, s) for _, p, s, _ in fills]:
            value = price * 75 * share                                    # brokerage is capped at Rs 20 on a lot of any size used here
            service = min(20.0, 0.0003 * value) + value * (0.0000225 + 0.000001)
            total += service * 1.18 + value * (stt if side < 0 else 0.00002)
        base = total / (it.price * 75)
        return {"A": base, "B": base + 2 * L.INDIA_SLIP_RS / it.price, "Bbps": base + 2 * it.extra["reliance_bps"] / 1e4}

    return costs


def one_leg(bars: L.Bars, d: date, minute: int, side: int, costs, t_exit_minute: int | None = None, stop=None, targets=(), exit_bars: L.Bars | None = None,
            price: float | None = None) -> dict | None:
    """Both stop versions of one leg. `exit_bars` appends a second day (an overnight hold)."""
    if exit_bars is not None:
        bars = L.Bars(*(np.concatenate([getattr(bars, k), getattr(exit_bars, k)]) for k in ("t", "o", "h", "l", "c")), bars.tick, 60)
    price = float(bars.c[minute - 1]) if price is None else price
    if not price > 0:
        return None
    at = int(bars.t[minute])
    t_exit = None if t_exit_minute is None else int(bars.t[min(t_exit_minute, len(bars.t) - 1)])
    out = {}
    for mode in ("a", "b"):
        it = L.Intent(at, side, price, stop, targets, t_exit, day=epoch_day(d))
        got = L.run(bars, [it], costs, mode, one_at_a_time=False)
        if not got:
            return None
        out[mode] = got[0]
    return out


def combine(legs: list[tuple[dict, float]]) -> dict:
    """One trade from several legs, each weighted by its share of the base amount. Filled only if every leg filled."""
    out = {}
    for mode in ("a", "b"):
        rows = [(leg[mode], w) for leg, w in legs]
        filled = all(r["filled"] for r, _ in rows)
        key = "net" if filled else "missed"
        total = {"day": rows[0][0]["day"], "t": rows[0][0]["t"], "filled": filled, "has_stop": rows[0][0]["has_stop"], "reliance_bps": rows[0][0]["reliance_bps"]}
        for name in L.SCENARIOS:
            total[f"{key}_{name}"] = float(sum(w * r.get(f"net_{name}", r.get(f"missed_{name}")) for r, w in rows))
        if filled:
            total["attempt"] = max(r["attempt"] for r, _ in rows)
            total["delay_min"] = max(r["delay_min"] for r, _ in rows)
            total["drift_bps"] = float(np.mean([r["drift_bps"] for r, _ in rows]))
        out[mode] = total
    return out


def collect(trades: list[dict]) -> dict:
    return {mode: [t[mode] for t in trades] for mode in ("a", "b")}


# ───────────────────────── 26 Nov equity set ─────────────────────────
def daytrade() -> None:
    from app.equity_lab import daytrade as dt

    original = dt._exit

    def spy(d, i0, side, entry, stop, target):
        px, why = original(d, i0, side, entry, stop, target)
        return px, {"i0": i0, "side": side, "entry": entry, "stop": stop, "target": target}

    data = dt.load_all()
    universe = dt.universe(data)
    trades: dict = {}
    dt._exit = spy
    try:
        made = {s: dt.run_symbol(s, d, universe) for s, d in data.items()}
    finally:
        dt._exit = original
    for symbol, by_name in made.items():
        for name, rows in by_name.items():
            trades.setdefault(name, []).extend(rows)
    days = sorted({r["day"] for rows in trades.values() for r in rows})
    c2 = date.fromisoformat(days[int(len(days) * 0.75)])
    by_day: dict = {}
    for symbol, d in data.items():
        for a, b in dt.day_groups(d):
            by_day[(symbol, str(d.day.iloc[a]))] = (a, b)
    cache: dict = {}
    for name, rows in sorted(trades.items()):
        breakout = name.startswith(("ORB", "NR7", "PDHL")) or "break" in name
        got = {"a": [], "b": []}
        previous = []
        for row in rows:
            symbol, day = row["symbol"], date.fromisoformat(row["day"])
            previous.append((day, row["bps"]))
            if day < c2:
                continue                                                  # the verdict and every column use the final check only
            key = (symbol, row["day"])
            if key not in cache:
                a, b = by_day[key]
                d = data[symbol].iloc[a:b]
                cache[key] = (a, L.Bars(d.t.to_numpy(np.int64), *(d[k].to_numpy(float) for k in ("o", "h", "l", "c")), 0.05, 300), d.mins.to_numpy())
            a, bars, mins = cache[key]
            call = row["why"]
            i0, side = call["i0"] - a, call["side"]
            slip = 1 + side * 2e-4
            price = float(call["entry"] / slip)
            at_index = i0 + 1 if breakout else i0                          # a breakout is only known once the bar has traded through the level
            if at_index >= len(bars.t) - 1:
                continue
            square = int(np.searchsorted(mins, dt.SQ))
            t_exit = int(bars.t[min(square, len(bars.t) - 1)])
            targets = () if call["target"] is None else ((float(call["target"]), 1.0),)
            for mode in got:
                it = L.Intent(int(bars.t[at_index]), side, price, float(call["stop"]), targets, t_exit, day=epoch_day(day))
                got[mode] += L.run(bars, [it], L.india_equity_costs, mode, one_at_a_time=False)
        record("equity day trades (26 Nov)", name, "bps", got, previous, c2, note="5-minute bars")


# ───────────────────────── index option scalp, and its expiry-day slice ─────────────────────────
def index_scalp() -> None:
    from app.equity_lab import index_scalp as s

    variants = {"chosen: vol3x RSI14 55/45, VWAP stop, index targets, to 15:15": (("options", 3.0, 20, 14, "55/45"), ("vwap", "index 0.15/0.30/0.50%", 0)),
                "same entry, 30% stop, 20/40/80%, 30 min": (("options", 3.0, 20, 14, "55/45"), ("30%", "20/40/80", 30)),
                "original idea: vol2x RSI14 50, 30% stop, 20/40/80%, 30 min": (("options", 2.0, 20, 14, "50"), ("30%", "20/40/80", 30))}
    trades = {name: [] for name in variants} | {"chosen, expiry days only (C3)": []}
    previous = {name: [] for name in trades}
    all_days: set = set()
    made = []
    for underlying in c.UNDERLYINGS:
        bars, cubes = s.collect(underlying)
        all_days.update(cubes)
        expiry = c.expiry_days(underlying, sorted(cubes))
        day_rows = {d: g for d, g in bars.groupby("day")}
        for name, (key, exit_key) in variants.items():
            sig = s.signals(bars, *key)
            count, free = {}, {}
            for i in np.flatnonzero(sig):
                d, end, direction = bars.day.iat[i], int(bars.end.iat[i]), int(sig[i])
                if end > s.LAST_ENTRY or end < free.get(d, 0) or count.get(d, 0) >= 3:
                    continue
                g = day_rows[d]
                after = g[g.end > end]
                back = after[(after.close - after["vwap_options"]) * direction < 0]
                vwap_slot = int(back.end.iat[0]) if len(back) else None
                t = s.simulate(cubes[d], end, direction, {"slot": vwap_slot} if vwap_slot else {})
                if t is None:
                    continue
                _, old_pct, minutes = s.net_of(underlying, d, t, exit_key, ("pct", 0.005))
                count[d], free[d] = count.get(d, 0) + 1, end + minutes + 1
                option = option_bars(cubes[d], d, "CE" if direction > 0 else "PE", t["strike"], underlying, cubes[d]["index"])
                if option is None:
                    continue
                price = float(option.c[end - 1])
                hold = exit_key[2]
                limit = min(end + hold, EOD) if hold else EOD
                stop = None
                if exit_key[0] == "vwap":
                    if vwap_slot:
                        limit = min(limit, vwap_slot)
                else:
                    stop = price * (1 - int(exit_key[0][:-1]) / 100)
                legs = []
                if exit_key[1].startswith("index"):
                    spot = pd.Series(cubes[d]["index"][end:EOD + 1, 3]).ffill().to_numpy()
                    move = direction * (spot - cubes[d]["index"][end, 0]) / cubes[d]["index"][end, 0]
                    for level in (0.0015, 0.0030, 0.0050):
                        hit = L.first(move >= level)
                        when = limit if hit is None else min(limit, end + hit + 1)
                        legs.append(one_leg(option, d, end, 1, option_costs(underlying, d), when, stop))
                    trade = combine([(x, 1 / 3) for x in legs]) if all(legs) else None
                else:
                    targets = tuple((price * (1 + x), 1 / 3) for x in (0.20, 0.40, 0.80))
                    leg = one_leg(option, d, end, 1, option_costs(underlying, d), limit, stop, targets)
                    trade = combine([(leg, 1.0)]) if leg else None
                if trade is None:
                    continue
                made.append((name, d, trade, old_pct))
                if name.startswith("chosen") and d in expiry:
                    made.append(("chosen, expiry days only (C3)", d, trade, old_pct))
    _, val_end = c.splits(sorted(all_days))
    cut = val_end + timedelta(days=1)
    for name, d, trade, old in made:
        trades[name].append(trade)
        previous[name].append((d, old))
    for name in trades:
        record("index option scalp", name, "% of premium", collect(trades[name]), previous[name], cut, note="1-minute option candles; index-target tranches exit on the minute the index target prints")


# ───────────────────────── spot-driven index model ─────────────────────────
def spot_model() -> None:
    from app.equity_lab import spot_study as st
    from app.equity_lab.spot_features import build

    data, features, _ = build()
    hurdles = st.breakeven(data)
    book = st.Book(data, hurdles)
    importance = pd.read_csv(c.REPORTS / "delta_runs" / "spot_importance.csv")
    kept = importance[(importance.model == "boosting") & (importance.target == "big move") & (importance.horizon == 60) & importance.kept].feature
    cols = [features.index(f) for f in kept]
    key = st.month_key(book.day)
    months = sorted(set(key[book.split == 2]))
    x = data[features].to_numpy(dtype="float32")[:, cols]
    score, cut_by, _, _ = st.walk_forward(book, x, "boosting", "big move", 60, months, key)
    direction = np.where(book.split == 2, st.signal_from(score, cut_by[0.02]), 0.0)
    idx = np.flatnonzero((direction != 0) & np.isfinite(book.ret[60]))
    idx = st.non_overlapping(idx, book.group, book.bar, 60)
    cut = st.VALID_END + timedelta(days=1)
    trades = {"index (futures proxy)": [], "ATM option bought": []}
    previous = {name: [] for name in trades}
    for underlying in c.UNDERLYINGS:
        mine = [i for i in idx if data.underlying.iat[i] == underlying]
        days, m = SI.index_days(underlying)
        at = {d: i for i, d in enumerate(days)}
        cubes = SI.cubes_of(underlying, 10 if underlying != "BANKNIFTY" else 2)
        for i in mine:
            d, minute, side = data.day.iat[i], int(data.bar.iat[i]) * 5 + 5, int(direction[i])
            if d not in at or minute + 61 >= c.MINUTES:
                continue
            leg = one_leg(minute_bars(d, m[at[d]]), d, minute, side, futures_costs(d), minute + 60)
            if leg:
                trades["index (futures proxy)"].append(combine([(leg, 1.0)]))
                previous["index (futures proxy)"].append((d, (side * float(book.ret[60][i]) - st.futures_cost_pct(d)) * 100))
            cube = cubes.get(d)
            option_side = "CE" if side > 0 else "PE"
            if cube is None or not np.isfinite(cube["atm"][option_side][minute]):
                continue
            option = option_bars(cube, d, option_side, float(cube["atm"][option_side][minute]), underlying, m[at[d]])
            if option is None:
                continue
            leg = one_leg(option, d, minute, 1, option_costs(underlying, d), minute + 60)
            old = data[f"atm_{option_side}_60_lo"].iat[i]
            if leg:
                trades["ATM option bought"].append(combine([(leg, 1.0)]))
                if np.isfinite(old):
                    previous["ATM option bought"].append((d, 100 * float(old) / float(option.c[minute - 1])))
    for name in trades:
        record("spot-driven index model (60 min)", name, "bps" if name.startswith("index") else "% of premium", collect(trades[name]), previous[name], cut, note="final check only")


# ───────────────────────── literature shortlist, India ─────────────────────────
def old_literature() -> dict:
    return {r["variant"]: [(date.fromisoformat(d), x) for d, x in r["trades"]] for r in json.loads((c.REPORTS / "delta_runs" / "shortlist_india.json").read_text())}


FINAL = date(2025, 1, 1)


def noise_and_half_hour() -> None:
    old = old_literature()
    for underlying in ("NIFTY", "BANKNIFTY"):
        days, m = SI.index_days(underlying)
        value, _, _ = SI.breadth(underlying, days)
        weight = np.repeat(np.nan_to_num(value), 5, axis=1)
        typical = (m[..., 1] + m[..., 2] + m[..., 3]) / 3
        with np.errstate(invalid="ignore"):
            vwap = np.cumsum(typical * weight, axis=1) / np.cumsum(weight, axis=1)
        sigma = pd.DataFrame(np.abs(m[..., 3] / m[:, :1, 0] - 1)).rolling(14, min_periods=14).mean().shift(1).to_numpy()
        checks = [k for k in range(15, c.MINUTES) if (k + 555) % 30 == 0]
        for stop_rule in ("band or VWAP", "band only"):
            trades = []
            for i in range(15, len(days)):
                if days[i] < FINAL:
                    continue
                upper = max(m[i, 0, 0], m[i - 1, -1, 3]) * (1 + sigma[i])
                lower = min(m[i, 0, 0], m[i - 1, -1, 3]) * (1 - sigma[i])
                side, entry_minute, held = 0, 0, []
                for k in checks:
                    seen = m[i, k - 1, 3]
                    if side:
                        line = upper[k - 1] if side > 0 else lower[k - 1]
                        if stop_rule == "band or VWAP" and np.isfinite(vwap[i, k - 1]):
                            line = max(line, vwap[i, k - 1]) if side > 0 else min(line, vwap[i, k - 1])
                        if (seen - line) * side < 0:
                            held.append((entry_minute, k, side))
                            side = 0
                    if not side:
                        new = 1 if seen > upper[k - 1] else -1 if seen < lower[k - 1] else 0
                        if new:
                            side, entry_minute = new, k
                if side:
                    held.append((entry_minute, c.MINUTES - 2, side))
                for a, z, direction in held:
                    leg = one_leg(minute_bars(days[i], m[i]), days[i], a, direction, futures_costs(days[i]), z)
                    if leg:
                        trades.append(combine([(leg, 1.0)]))
            name = f"{underlying} noise-area breakout, stop at {stop_rule}"
            record("literature B2", name, "bps", collect(trades), old[name], FINAL)
        # B3
        a, first = c.slot("15:00"), c.slot("09:44")
        signals = {"09:15-09:45 return": lambda i: np.sign(m[i, first, 3] / m[i, 0, 0] - 1), "overnight return": lambda i: np.sign(m[i, 0, 0] / m[i - 1, -1, 3] - 1),
                   "previous close to 09:45": lambda i: np.sign(m[i, first, 3] / m[i - 1, -1, 3] - 1),
                   "both agree": lambda i: np.sign(m[i, first, 3] / m[i, 0, 0] - 1) if np.sign(m[i, first, 3] / m[i, 0, 0] - 1) == np.sign(m[i, 0, 0] / m[i - 1, -1, 3] - 1) else 0}
        for label, signal in signals.items():
            trades = []
            for i in range(1, len(days)):
                if days[i] >= FINAL and (side := signal(i)):
                    leg = one_leg(minute_bars(days[i], m[i]), days[i], a, int(side), futures_costs(days[i]), c.slot("15:25"))
                    if leg:
                        trades.append(combine([(leg, 1.0)]))
            name = f"{underlying} 15:00-15:30 on {label}"
            record("literature B3", name, "bps", collect(trades), old[name], FINAL, note="exit limit placed at 15:25")


def straddles() -> None:
    old = old_literature()
    open_at, close_at = c.slot("09:20"), c.slot("15:20")
    for underlying in ("NIFTY", "SENSEX"):
        days, m = SI.index_days(underlying)
        cubes = SI.cubes_of(underlying, 10)
        expiry = c.expiry_days(underlying, days)
        for leg_name in ("overnight", "intraday"):
            trades = []
            for i, d in enumerate(days):
                if d < FINAL or d not in cubes:
                    continue
                if leg_name == "overnight" and (d in expiry or i + 1 >= len(days) or days[i + 1] not in cubes or (days[i + 1] - d).days > 5):
                    continue
                strike = cubes[d]["atm"]["CE"][close_at if leg_name == "overnight" else open_at]
                if not np.isfinite(strike):
                    continue
                lot_value, legs = 0.0, []
                for side in ("CE", "PE"):
                    bars = option_bars(cubes[d], d, side, float(strike), underlying, m[i])
                    if bars is None:
                        break
                    if leg_name == "overnight":
                        nxt = option_bars(cubes[days[i + 1]], days[i + 1], side, float(strike), underlying, m[i + 1], iv_at(cubes[d], side, float(strike), close_at))
                        got = one_leg(bars, d, close_at, -1, option_costs(underlying, d), c.MINUTES + open_at, exit_bars=nxt)
                        price = float(bars.c[close_at - 1])
                    else:
                        got = one_leg(bars, d, open_at, -1, option_costs(underlying, d), close_at)
                        price = float(bars.c[open_at - 1])
                    if got is None:
                        break
                    legs.append((got, price * c.lot_size(underlying, d)))
                    lot_value += price
                if len(legs) == 2:
                    trades.append(combine(legs))                             # weights are rupees of premium: net comes out in rupees a lot
            name = f"{underlying} sell ATM straddle, {leg_name}, every day"
            record("literature B5", name, "Rs per lot", collect(trades), old[name], FINAL, note="minutes with no print are estimated from the index (Black-Scholes), as in the original")


def buying() -> None:
    old = old_literature()
    for underlying in ("NIFTY", "SENSEX", "BANKNIFTY"):
        days, m = SI.index_days(underlying)
        cubes = SI.cubes_of(underlying, 10 if underlying != "BANKNIFTY" else 2)
        ratios = SI.hour_ratios(underlying, days, m, cubes)
        got = {"every start (baseline)": [], "forecast/priced > 1.1": []}
        for (d, start), (ratio, strike, _) in sorted(ratios.items()):
            if d < FINAL:
                continue
            legs, paid = [], 0.0
            for side in ("CE", "PE"):
                bars = option_bars(cubes[d], d, side, strike, underlying, m[days.index(d)])
                leg = None if bars is None else one_leg(bars, d, start, 1, option_costs(underlying, d), start + 60)
                if leg is None:
                    break
                legs.append((leg, float(bars.c[start - 1])))
                paid += float(bars.c[start - 1])
            if len(legs) != 2 or paid <= 1:
                continue
            trade = combine([(leg, price / paid) for leg, price in legs])
            got["every start (baseline)"].append(trade)
            if ratio > 1.1:
                got["forecast/priced > 1.1"].append(trade)
        for label, trades in got.items():
            name = f"{underlying} buy ATM straddle for 60 min, {label}"
            record("literature C1", name, "% of premium", collect(trades), old[name], FINAL, note="ATM straddle only; the debit-spread version was not re-run")
    # C2
    underlying = "BANKNIFTY"
    days, m = SI.index_days(underlying)
    cubes = SI.cubes_of(underlying, 2)
    close = pd.Series(m[:, -1, 3])
    entry_minute, exit_minute = c.slot("15:25"), c.slot("15:20")
    expiry = c.expiry_days(underlying, days)
    trades = []
    for i, d in enumerate(days[:-1]):
        nxt = days[i + 1]
        if i < 9 or d.weekday() != 4 or d < date(2023, 1, 1) or d in expiry or d not in cubes or nxt not in cubes or m[i, entry_minute - 1, 3] < close.iloc[i - 9:i].max():
            continue
        strike = cubes[d]["atm"]["CE"][entry_minute]
        if not np.isfinite(strike):
            continue
        bars = option_bars(cubes[d], d, "CE", float(strike), underlying, m[i])
        after = option_bars(cubes[nxt], nxt, "CE", float(strike), underlying, m[i + 1], iv_at(cubes[d], "CE", float(strike), entry_minute))
        if bars is None or after is None:
            continue
        leg = one_leg(bars, d, entry_minute, 1, option_costs(underlying, d), c.MINUTES + exit_minute, exit_bars=after)
        if leg:
            trades.append(combine([(leg, 1.0)]))
    name = "BANKNIFTY monthly ATM call, Friday 10-day high, sold next session"
    record("literature C2", name, "% of premium", collect(trades), old[name], date(2023, 1, 1), note="exits with no printed strike are estimated, as in the original")


def stocks_in_play() -> None:
    old = old_literature()
    names = SI.fno_names()
    files = [p for p in sorted((c.ROOT / "data" / "equity_5m").glob("*.npz")) if p.stem in names]
    candidates: dict = {}
    for path in files:
        sessions = SI.stock_sessions(path)
        ordered = sorted(sessions)
        for i in range(15, len(ordered)):
            d = ordered[i]
            past = [sessions[x] for x in ordered[i - 14:i]]
            usual = np.mean([x[0, 4] for x in past])
            previous = [sessions[x][-1, 3] for x in ordered[i - 15:i - 1]]
            atr = np.mean([max(x[:, 1].max(), p) - min(x[:, 2].min(), p) for x, p in zip(past, previous)])
            bars = sessions[d]
            side = np.sign(bars[0, 3] - bars[0, 0])
            if usual > 0 and side and atr > 0:
                candidates.setdefault(d, []).append((bars[0, 4] / usual, path.stem, int(side), float(atr), bars))
    got = {"all F&O stocks (baseline)": {"a": [], "b": []}, "top 20 by first-bar relative volume": {"a": [], "b": []}}
    for d, rows in sorted(candidates.items()):
        rows.sort(key=lambda r: -r[0])
        for rank, (_, _, side, atr, x) in enumerate(rows):
            level = x[0, 1] if side > 0 else x[0, 2]
            hit = np.flatnonzero((x[1:70, 1] >= level) if side > 0 else (x[1:70, 2] <= level))
            if not len(hit):
                continue
            j = int(hit[0]) + 1
            bars = L.Bars(stamp(d) + 300 * np.arange(len(x)), x[:, 0], x[:, 1], x[:, 2], x[:, 3], 0.05, 300)
            for mode in ("a", "b"):
                it = L.Intent(int(bars.t[j + 1]), side, float(level), float(level - side * 0.1 * atr), (), int(bars.t[71]), day=epoch_day(d))
                row = L.run(bars, [it], L.india_equity_costs, mode, one_at_a_time=False)
                got["all F&O stocks (baseline)"][mode] += row
                if rank < 20:
                    got["top 20 by first-bar relative volume"][mode] += row
    for name, rows in got.items():
        key = f"Opening-range breakout, {name}, stop ignored in the entry bar"
        record("literature B1", name, "bps", rows, old[key], date(2025, 1, 1), note="61 F&O stocks, one year, 5-minute bars")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name in sys.argv[1:] or ["noise_and_half_hour", "straddles", "buying", "stocks_in_play", "index_scalp", "spot_model", "daytrade"]:
        RESULTS.clear()
        try:
            globals()[name]()
        except Exception as error:  # noqa: BLE001 - one family failing must not lose the others; the report lists it as not run
            traceback.print_exc()
            print("FAILED", name, error, flush=True)
            continue
        with open(OUT / f"india_{name}.pkl", "wb") as handle:
            pickle.dump(RESULTS, handle)
        print("DONE", name, flush=True)


if __name__ == "__main__":
    main()
