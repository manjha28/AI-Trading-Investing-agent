"""Literature shortlist, India: B1 (stocks-in-play ORB), B2 (noise area), B3 (last half hour), B5 (overnight premium selling), C1-C3 (option buying).

Research only: reads candles already downloaded; nothing here can reach a broker. Index futures are proxied by the index itself (expired futures minutes are not
available). Run from backend/:  python -m app.equity_lab.shortlist_india
"""
from __future__ import annotations

import csv
import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from app.equity_lab import index_options_common as c
from app.equity_lab import index_scalp as scalp
from app.equity_lab import shortlist_common as S
from app.equity_lab.spot_features import breadth
from app.equity_lab.spot_study import futures_cost_pct

HALF = S.COSTS["india_option_half_spread"]
CASE = ("pct", HALF)


def index_days(underlying: str) -> tuple[list[date], np.ndarray]:
    """(days, [day, minute, ohlc]) for full sessions."""
    x = c.index_minutes(underlying)
    days = sorted(x.day.unique())
    pos = {d: i for i, d in enumerate(days)}
    m = np.full((len(days), c.MINUTES, 4), np.nan)
    m[x.day.map(pos).to_numpy(), x.slot.to_numpy()] = x[["open", "high", "low", "close"]].to_numpy()
    full = np.isfinite(m[..., 3]).sum(axis=1) >= 300
    m = m[full]
    for i in range(len(m)):
        close = pd.Series(m[i, :, 3]).ffill().bfill().to_numpy()
        for k in range(4):
            m[i, :, k] = np.where(np.isfinite(m[i, :, k]), m[i, :, k], close)
    return [d for d, ok in zip(days, full) if ok], m


def cubes_of(underlying: str, max_offset: int) -> dict:
    out = {}
    for month in c.months_available(underlying):
        out.update(c.option_month(underlying, month, max_offset))
    return out


# ───────────────────────── B2, B3 ─────────────────────────
def noise_area(results: list) -> None:
    for underlying in ("NIFTY", "BANKNIFTY"):
        days, m = index_days(underlying)
        value, _, _ = breadth(underlying, days)                              # constituent traded value per 5-minute bar, the volume proxy for VWAP
        weight = np.repeat(np.nan_to_num(value), 5, axis=1)
        typical = (m[..., 1] + m[..., 2] + m[..., 3]) / 3
        with np.errstate(invalid="ignore"):
            vwap = np.cumsum(typical * weight, axis=1) / np.cumsum(weight, axis=1)
        move = pd.DataFrame(np.abs(m[..., 3] / m[:, :1, 0] - 1))
        sigma = move.rolling(14, min_periods=14).mean().shift(1).to_numpy()
        checks = [k for k in range(15, c.MINUTES) if (k + 555) % 30 == 0]    # 09:30, 10:00, ... 15:00
        for stop in ("band or VWAP", "band only"):
            trades, gross_all, traded_days = [], [], 0
            for i in range(15, len(days)):
                upper = max(m[i, 0, 0], m[i - 1, -1, 3]) * (1 + sigma[i])
                lower = min(m[i, 0, 0], m[i - 1, -1, 3]) * (1 - sigma[i])
                side, entry = 0, 0.0

                def close_trade(price: float) -> None:
                    gross = side * (price / entry - 1) * 100
                    gross_all.append(gross)
                    trades.append((str(days[i]), (gross - futures_cost_pct(days[i])) * 100))

                for k in checks:
                    seen, fill = m[i, k - 1, 3], m[i, k, 0]
                    if side:
                        line = upper[k - 1] if side > 0 else lower[k - 1]
                        if stop == "band or VWAP" and np.isfinite(vwap[i, k - 1]):
                            line = max(line, vwap[i, k - 1]) if side > 0 else min(line, vwap[i, k - 1])
                        if (seen - line) * side < 0:
                            close_trade(fill)
                            side = 0
                    if not side:
                        new = 1 if seen > upper[k - 1] else -1 if seen < lower[k - 1] else 0
                        if new:
                            side, entry = new, fill
                if side:
                    close_trade(m[i, -1, 3])
                traded_days += 1
            note = (f"{len(trades) / traded_days:.2f} trades a day; average gross move {np.mean(gross_all) * 100:.2f} bps against an average cost of "
                    f"{np.mean([futures_cost_pct(d) for d in days]) * 100:.2f} bps.")
            results.append(S.Result("B2", f"B2 {underlying}", f"{underlying} noise-area breakout, stop at {stop}", "india", "bps of notional", trades, None, note))


def gamma_negative(cube: dict, spot: float, years: float) -> bool | None:
    """Our proxy (not a published one): sum of Black-Scholes gamma x OI over the downloaded strikes at 14:59, calls minus puts, is below zero."""
    minute = c.slot("14:59")
    total, seen = 0.0, False
    for side, sign in (("CE", 1), ("PE", -1)):
        for col, strike in enumerate(cube["strikes"]):
            oi, iv = float(cube[side]["oi"][minute, col]), float(cube[side]["iv"][minute, col]) / 100
            if oi > 0 and iv > 0:
                sq = iv * math.sqrt(years)
                d1 = (math.log(spot / strike) + 0.5 * sq * sq) / sq
                total += sign * oi * math.exp(-0.5 * d1 * d1) / (spot * sq)
                seen = True
    return total < 0 if seen else None


def last_half_hour(results: list) -> None:
    a, b, first = c.slot("15:00"), c.slot("15:29"), c.slot("09:44")
    for underlying in ("NIFTY", "BANKNIFTY"):
        days, m = index_days(underlying)
        cubes = cubes_of(underlying, 10 if underlying == "NIFTY" else 2)
        expiry = c.expiry_days(underlying, days)
        negative = {d: gamma_negative(cubes[d], m[i, c.slot("14:59"), 3], c.years_to_expiry(underlying, d, c.slot("14:59")))
                    for i, d in enumerate(days) if d in expiry and d in cubes}
        signals = {"09:15-09:45 return": lambda i: np.sign(m[i, first, 3] / m[i, 0, 0] - 1), "overnight return": lambda i: np.sign(m[i, 0, 0] / m[i - 1, -1, 3] - 1),
                   "previous close to 09:45": lambda i: np.sign(m[i, first, 3] / m[i - 1, -1, 3] - 1),
                   "both agree": lambda i: np.sign(m[i, first, 3] / m[i, 0, 0] - 1) if np.sign(m[i, first, 3] / m[i, 0, 0] - 1) == np.sign(m[i, 0, 0] / m[i - 1, -1, 3] - 1) else 0}

        def run(signal, keep=lambda d: True, cost=futures_cost_pct) -> list:
            out = []
            for i in range(1, len(days)):
                side = signal(i)
                if side and keep(days[i]):
                    out.append((str(days[i]), (side * (m[i, b, 3] / m[i, a, 0] - 1) * 100 - cost(days[i])) * 100))
            return out

        for name, signal in signals.items():
            results.append(S.Result("B3", f"B3 {underlying}", f"{underlying} 15:00-15:30 on {name}", "india", "bps of notional", run(signal), None,
                                    f"Mean before any cost, 2025 on: {np.mean([x for d, x in run(signal, cost=lambda d: 0) if d >= '2025']):.2f} bps."))
        results.append(S.Result("B3", f"B3 {underlying} gamma", f"{underlying} on 09:15-09:45 return, expiry days with negative gamma proxy only", "india",
                                "bps of notional", run(signals["09:15-09:45 return"], lambda d: bool(negative.get(d))), None,
                                f"{sum(1 for v in negative.values() if v)} of {len(negative)} expiry days had a negative proxy."))


# ───────────────────────── option helpers ─────────────────────────
def price_at(cube: dict, side: str, strike: float, minute: int, field: str = "open") -> float:
    col = int(np.searchsorted(cube["strikes"], strike))
    if col >= len(cube["strikes"]) or cube["strikes"][col] != strike:
        return math.nan
    return float(cube[side][field][minute, col])


def round_trip(underlying: str, day: date, lot: int, legs: list[tuple[int, float, float]]) -> float:
    """Rupees for legs of (+1 long / -1 short, entry price, exit price) on one lot, with half-spread and all charges."""
    fills, gross = [], 0.0
    for sign, entry, leave in legs:
        buy_in, out = c.slipped(entry, sign, CASE), c.slipped(leave, -sign, CASE)
        gross += sign * (out - buy_in) * lot
        fills += [(sign, buy_in, lot), (-sign, out, lot)]
    return gross - c.charges(underlying, day, fills)


def har_forecast(days: list[date], target: np.ndarray, features: np.ndarray) -> np.ndarray:
    """Walk-forward least squares: each month is predicted from the previous 250 days' fit. target[i] is the thing that happens after features[i] is known."""
    out = np.full(len(days), np.nan)
    month = np.array([d.year * 12 + d.month for d in days])
    x = np.column_stack([np.ones(len(days)), features])
    ok = np.isfinite(x).all(axis=1) & np.isfinite(target)
    for key in np.unique(month):
        test = np.flatnonzero(month == key)
        train = np.flatnonzero(ok[:test[0] - 1])[-250:]                     # the day before the month is left out: its target is not known yet
        if len(train) >= 100:
            beta, *_ = np.linalg.lstsq(x[train], target[train], rcond=None)
            out[test] = x[test] @ beta
    return out


# ───────────────────────── B5 ─────────────────────────
def overnight_selling(results: list) -> None:
    open_at, close_at = c.slot("09:20"), c.slot("15:20")
    for underlying in ("NIFTY", "SENSEX"):
        days, m = index_days(underlying)
        cubes = cubes_of(underlying, 10)
        expiry = c.expiry_days(underlying, days)
        absolute = pd.Series(np.concatenate([[np.nan], np.abs(m[1:, -1, 3] / m[:-1, -1, 3] - 1)]))
        # features at day i use returns up to day i-1 (today's close is not known at 09:20 or 15:20); the target is the day after
        features = np.column_stack([absolute.rolling(n).mean().shift(1) for n in (1, 5, 22)])
        forecast = {"intraday": har_forecast(days, absolute.to_numpy(), features), "overnight": har_forecast(days, absolute.shift(-1).to_numpy(), features)}
        for leg in ("overnight", "intraday"):
            rows, estimated, gross = [], 0, []
            for i, d in enumerate(days):
                if d not in cubes:
                    continue
                if leg == "overnight":
                    if d in expiry or i + 1 >= len(days) or days[i + 1] not in cubes or (days[i + 1] - d).days > 5:
                        continue
                    entry_minute, exit_cube, exit_minute, exit_index = close_at, cubes[days[i + 1]], open_at, i + 1
                else:
                    entry_minute, exit_cube, exit_minute, exit_index = open_at, cubes[d], close_at, i
                cube = cubes[d]
                strike = cube["atm"]["CE"][entry_minute]
                if not np.isfinite(strike):
                    continue
                legs, premium = [], 0.0
                for side in ("CE", "PE"):
                    entry = price_at(cube, side, strike, entry_minute)
                    leave = price_at(exit_cube, side, strike, exit_minute)
                    if not math.isfinite(entry) or entry < 1:
                        break
                    if not math.isfinite(leave):                          # strike out of the downloaded range: estimate from the index and entry IV
                        iv = price_at(cube, side, strike, entry_minute, "iv") / 100
                        years = c.years_to_expiry(underlying, days[exit_index], exit_minute)
                        leave = float(c.bs_price(np.array([m[exit_index, exit_minute, 0]]), float(strike), np.array([iv if iv > 0 else 0.15]), years, side == "CE")[0])
                        estimated += 1
                    legs.append((-1, entry, max(leave, 0.05)))
                    premium += entry
                if len(legs) != 2:
                    continue
                left = c.years_to_expiry(underlying, d, entry_minute) * 252          # trading days to expiry
                priced = premium / m[i, entry_minute, 0] * math.sqrt(1 / max(left, 1))
                ratio = forecast[leg][i] / priced
                lot = c.lot_size(underlying, d)
                rows.append((str(d), round_trip(underlying, d, lot, legs), ratio))
                gross.append((d, sum(sign * (leave - entry) * lot for sign, entry, leave in legs)))
            known = [r for *_, r in rows if math.isfinite(r)]
            note = f"Forecast/priced ratio: median {np.median(known):.2f}, below 0.9 on {np.mean(np.array(known) < 0.9) * 100:.0f}% of days. {estimated} exit legs estimated."
            note += f" Mean before any cost, 2025 on: Rs {np.mean([g for d, g in gross if d.year >= 2025]):.0f} a lot."
            for name, keep in (("every day", lambda r: True), ("forecast/priced < 0.9", lambda r: r < 0.9), ("inverse: >= 0.9", lambda r: r >= 0.9)):
                results.append(S.Result("B5", f"B5 {underlying} {leg}", f"{underlying} sell ATM straddle, {leg}, {name}", "india", "Rs per lot",
                                        [(d, round(v, 1)) for d, v, r in rows if keep(r)], None, note))


# ───────────────────────── C1, C3 ─────────────────────────
STARTS = [c.slot(t) for t in ("09:30", "10:30", "11:30", "12:30", "13:30")]


def hour_ratios(underlying: str, days: list[date], m: np.ndarray, cubes: dict) -> dict[tuple[date, int], tuple[float, float, float]]:
    """{(day, start minute): (forecast/priced, ATM strike, step)} for the next hour."""
    out = {}
    daily = pd.Series(np.concatenate([[np.nan], np.abs(m[1:, -1, 3] / m[:-1, -1, 3] - 1)])).shift(1).to_numpy()
    for start in STARTS:
        ahead = np.abs(m[:, start + 59, 3] / m[:, start, 0] - 1)
        behind = np.abs(m[:, start - 1, 3] / m[:, max(start - 60, 0), 0] - 1)
        usual = pd.Series(ahead).rolling(20, min_periods=10).mean().shift(1).to_numpy()
        forecast = har_forecast(days, ahead, np.column_stack([usual, behind, daily]))
        for i, d in enumerate(days):
            cube = cubes.get(d)
            if cube is None or not math.isfinite(forecast[i]):
                continue
            strike = cube["atm"]["CE"][start]
            if not np.isfinite(strike) or len(cube["strikes"]) < 2:
                continue
            premium = price_at(cube, "CE", strike, start) + price_at(cube, "PE", strike, start)
            if not math.isfinite(premium) or premium < 2:
                continue
            left = c.years_to_expiry(underlying, d, start) * 252 * c.MINUTES
            priced = premium / m[i, start, 0] * math.sqrt(60 / max(left, 60))
            out[(d, start)] = (forecast[i] / priced, float(strike), float(np.median(np.diff(cube["strikes"]))))
    return out


def forecast_buying(results: list) -> None:
    for underlying in ("NIFTY", "SENSEX", "BANKNIFTY"):
        days, m = index_days(underlying)
        cubes = cubes_of(underlying, 10 if underlying != "BANKNIFTY" else 2)
        ratios = hour_ratios(underlying, days, m, cubes)
        rows: dict[str, list] = {"ATM straddle": [], "debit spreads both sides (2 steps)": []}
        gross: dict[str, list] = {name: [] for name in rows}
        for (d, start), (ratio, strike, step) in sorted(ratios.items()):
            cube, lot = cubes[d], c.lot_size(underlying, d)
            end = start + 60
            for name in rows:
                legs, paid = [], 0.0
                for side, away in (("CE", 1), ("PE", -1)):
                    wanted = [(1, strike)] + ([(-1, strike + away * 2 * step)] if name.startswith("debit") else [])
                    for sign, k in wanted:
                        entry, leave = price_at(cube, side, k, start), price_at(cube, side, k, end)
                        if math.isfinite(entry) and math.isfinite(leave) and entry >= 0.5:
                            legs.append((sign, entry, leave))
                            paid += sign * entry
                if len(legs) == (4 if name.startswith("debit") else 2) and paid > 1:
                    rows[name].append((str(d), 100 * round_trip(underlying, d, lot, legs) / (paid * lot), ratio))
                    if d.year >= 2025:
                        gross[name].append((100 * sum(sign * (leave - entry) for sign, entry, leave in legs) / paid, ratio))
        share = np.mean([r > 1.1 for r, _, _ in ratios.values()]) * 100
        for name, got in rows.items():
            for label, keep in (("every start (baseline)", lambda r: True), ("forecast/priced > 1.1", lambda r: r > 1.1)):
                results.append(S.Result("C1", f"C1 {underlying} {name}", f"{underlying} buy {name} for 60 min, {label}", "india", "% of premium",
                                        [(d, round(v, 3)) for d, v, r in got if keep(r)], None, f"Ratio above 1.1 on {share:.1f}% of start times. Mean before any cost, 2025 on: "
                                      f"{np.mean([g for g, r in gross[name] if keep(r)]):.2f}% of premium."))


def expiry_day_scalp(results: list) -> None:
    trades: dict[str, list] = {"all": [], "filtered": []}
    key, exit_key = ("options", 3.0, 20, 14, "55/45"), ("vwap", "index 0.15/0.30/0.50%", 0)
    for underlying in c.UNDERLYINGS:
        days, m = index_days(underlying)
        cubes_all = cubes_of(underlying, 10 if underlying != "BANKNIFTY" else 2)
        ratios = hour_ratios(underlying, days, m, cubes_all)
        bars, cubes = scalp.collect(underlying)
        expiry = c.expiry_days(underlying, sorted(cubes))
        sig = scalp.signals(bars, *key)
        day_rows = {d: g for d, g in bars.groupby("day")}
        for label in trades:
            count: dict = {}
            free: dict = {}
            for i in np.flatnonzero(sig):
                d, end, direction = bars.day.iat[i], int(bars.end.iat[i]), int(sig[i])
                if d not in expiry or end > scalp.LAST_ENTRY or end < free.get(d, 0) or count.get(d, 0) >= 3:
                    continue
                if label == "filtered":
                    known = [s for s in STARTS if s <= end and (d, s) in ratios]
                    if not known or ratios[(d, known[-1])][0] <= 1.1:
                        continue
                g = day_rows[d]
                after = g[g.end > end]
                back = after[(after.close - after["vwap_options"]) * direction < 0]
                t = scalp.simulate(cubes[d], end, direction, {"slot": int(back.end.iat[0])} if len(back) else {})
                if t is None:
                    continue
                _, pct, minutes = scalp.net_of(underlying, d, t, exit_key, CASE)
                count[d], free[d] = count.get(d, 0) + 1, end + minutes + 1
                trades[label].append((str(d), round(pct, 3)))
    for label, name in (("all", "expiry days only"), ("filtered", "expiry days, forecast/priced > 1.1")):
        results.append(S.Result("C3", "C3", f"Index scalp rule, {name} (three indices)", "india", "% of premium", sorted(trades[label])))


# ───────────────────────── C2 ─────────────────────────
def friday_call(results: list) -> None:
    underlying = "BANKNIFTY"
    days, m = index_days(underlying)
    cubes = cubes_of(underlying, 2)
    close = pd.Series(m[:, -1, 3])
    high10 = (close >= close.rolling(10).max()).to_numpy()                  # today's close is the highest of the last ten (judged at 15:25 from the price then)
    entry_minute, exit_minute = c.slot("15:25"), c.slot("15:20")
    expiry = c.expiry_days(underlying, days)
    out, estimated = [], 0
    for i, d in enumerate(days[:-1]):
        nxt = days[i + 1]
        if d.weekday() != 4 or i < 9 or not (high10[i] and m[i, entry_minute - 1, 3] >= close.iloc[i - 9:i].max()) or d in expiry or d not in cubes or nxt not in cubes:
            continue
        strike = cubes[d]["atm"]["CE"][entry_minute]
        entry = price_at(cubes[d], "CE", strike, entry_minute) if np.isfinite(strike) else math.nan
        if not math.isfinite(entry) or entry < 1:
            continue
        leave = price_at(cubes[nxt], "CE", strike, exit_minute)
        if not math.isfinite(leave):
            iv = price_at(cubes[d], "CE", strike, entry_minute, "iv") / 100
            leave = float(c.bs_price(np.array([m[i + 1, exit_minute, 0]]), float(strike), np.array([iv if iv > 0 else 0.15]),
                                     c.years_to_expiry(underlying, nxt, exit_minute), True)[0])
            estimated += 1
        lot = c.lot_size(underlying, d)
        out.append((str(d), round(100 * round_trip(underlying, d, lot, [(1, entry, max(leave, 0.05))]) / (entry * lot), 3)))
    results.append(S.Result("C2", "C2", "BANKNIFTY monthly ATM call, Friday 10-day high, sold next session", "india_c2", "% of premium", out, None,
                            f"{estimated} of {len(out)} exits estimated (strike outside the downloaded ±2)."))


# ───────────────────────── B1 ─────────────────────────
def fno_names() -> set[str]:
    from app.services.dhan_derivatives import fetch_master_lines              # the public instrument list: no token

    return {r["UNDERLYING_SYMBOL"].strip() for r in csv.DictReader(fetch_master_lines()) if r["EXCH_ID"].strip() == "NSE" and r["INSTRUMENT"].strip() == "FUTSTK"}


def stock_sessions(path) -> dict[date, np.ndarray]:
    """{day: [72 or 75, ohlcv]}. The stored timestamps are in thousands of seconds (a known fault in these files): good enough for the date, so bars are taken in order
    and only complete sessions are used (75 bars, or 72 to 15:15 for F&O names from August 2026)."""
    z = np.load(path)
    stamps = [datetime.fromtimestamp(int(t) * 1000, timezone.utc) + timedelta(hours=5, minutes=30) for t in z["t"]]
    day = np.array([s.date() for s in stamps])
    values = np.column_stack([z[k] for k in "ohlcv"]).astype(float)
    starts = np.flatnonzero(np.concatenate([[True], day[1:] != day[:-1]]))
    return {day[a]: values[a:b] for a, b in zip(starts, np.append(starts[1:], len(day))) if b - a in (72, 75)}


def stocks_in_play(results: list) -> None:
    names = fno_names()
    files = [p for p in sorted((c.ROOT / "data" / "equity_5m").glob("*.npz")) if p.stem in names]
    cost = S.COSTS
    fixed = 2 * (cost["equity_brokerage"] + cost["equity_exchange"] + cost["equity_sebi"]) * 1.18 + cost["equity_stt_sell"] + cost["equity_stamp_buy"] + 2 * cost["equity_slippage"]
    candidates: dict[date, list] = {}
    for path in files:
        sessions = stock_sessions(path)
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
    for same_bar in (True, False):
        label = "stop can hit in the entry bar" if same_bar else "stop ignored in the entry bar"
        got: dict[str, list] = {"all F&O stocks (baseline)": [], "top 20 by first-bar relative volume": []}
        for d, rows in sorted(candidates.items()):
            rows.sort(key=lambda r: -r[0])
            for rank, (_, _, side, atr, bars) in enumerate(rows):
                level = bars[0, 1] if side > 0 else bars[0, 2]
                hit = np.flatnonzero((bars[1:72, 1] >= level) if side > 0 else (bars[1:72, 2] <= level))
                if not len(hit):
                    continue
                j = int(hit[0]) + 1
                entry = max(level, bars[j, 0]) if side > 0 else min(level, bars[j, 0])
                stop = entry - side * 0.1 * atr
                leave = bars[71, 3]                                            # the 15:15 price
                for k in range(j if same_bar else j + 1, 72):
                    if (bars[k, 2] <= stop) if side > 0 else (bars[k, 1] >= stop):
                        leave = stop if k == j else (min(stop, bars[k, 0]) if side > 0 else max(stop, bars[k, 0]))
                        break
                net = (side * (leave / entry - 1) - fixed) * 1e4
                got["all F&O stocks (baseline)"].append((str(d), round(float(net), 2)))
                if rank < 20:
                    got["top 20 by first-bar relative volume"].append((str(d), round(float(net), 2)))
        for name, trades in got.items():
            results.append(S.Result("B1", f"B1 {name}", f"Opening-range breakout, {name}, {label}", "india", "bps of notional", trades, None,
                                    f"{len(files)} F&O stocks; {len(candidates)} days. Round-trip cost {fixed * 1e4:.1f} bps."))


def main() -> None:
    results: list = []
    for step in (noise_area, last_half_hour, overnight_selling, forecast_buying, expiry_day_scalp, friday_call, stocks_in_play):
        step(results)
        print("done", step.__name__, flush=True)
    S.save("india", results)


if __name__ == "__main__":
    main()
