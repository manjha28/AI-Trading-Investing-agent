"""One limit-order execution model for re-running earlier strategies (owner's brief of 27 Nov 2026). Research only; nothing here can reach an order.

A strategy supplies `Intent`s (its own signals and levels); this module decides what would have filled. Floats: research statistics, not account money.

Entry: a limit at the signal price (the last trade stands in for bid/ask). One attempt per bar (30-second bars where the data allows). A later attempt is re-priced one tick
below the current price (buy) or above it (sell); up to REQUOTES re-prices, then the trade is missed. A limit fills only if the bar trades STRICTLY through it.
Target: a resting limit at the target. Time or rule exit: a limit at the current price, re-priced every bar until it fills.
Stop (a, primary): once touched, a limit at the stop price from the next bar; if unfilled it is chased the same way, so a gap grows the loss.
Stop (b): stop-market at the stop (at the open if the bar gapped past it), charged the taker rate.
Inside the fill bar only the stop can act; when stop and target are both reachable in a bar, the stop is taken.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from app.equity_lab import index_options_common as c

REQUOTES = 4
CRYPTO_MAKER = 0.0002 * 1.18
CRYPTO_TAKER = 0.0005 * 1.18
INDIA_SLIP_RS = 0.50
SCENARIOS = ("A", "B", "Bbps")


@dataclass
class Bars:
    t: np.ndarray                  # bar start, epoch seconds
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    tick: float
    seconds: int
    funding_t: np.ndarray = field(default_factory=lambda: np.empty(0))
    funding_r: np.ndarray = field(default_factory=lambda: np.empty(0))     # a long pays a positive rate


@dataclass
class Intent:
    t: int                         # the first moment an order can be placed
    side: int                      # +1 buy first, -1 sell first
    price: float                   # the signal price
    stop: float | None = None
    targets: tuple = ()            # ((price, share), ...) shares of the position; the rest runs to the stop or time exit
    t_exit: int | None = None      # time (or rule) exit
    stop_steps: tuple = ()         # ((from time, level), ...) a trailing stop, tightening
    rest_until: int | None = None  # the strategy's own resting limit at `price`: no re-pricing, cancelled at this time
    day: int = 0                   # epoch day, for the interval
    extra: dict = field(default_factory=dict)


@lru_cache(maxsize=1)
def reliance() -> tuple[np.ndarray, np.ndarray]:
    """(epoch day, Reliance's last price that day) from the downloaded Dhan 5-minute bars."""
    import pandas as pd

    f = pd.read_pickle(c.ROOT / "data" / "spot_constituents" / "RELIANCE.pkl.gz").sort_values("ts")
    last = f.groupby((f.ts + 19800) // 86400).close.last()
    return last.index.to_numpy(), last.to_numpy(float)


def reliance_price(day: int) -> float:
    days, price = reliance()
    return float(price[max(0, np.searchsorted(days, day, side="right") - 1)])


def first(mask: np.ndarray) -> int | None:
    if not mask.size:
        return None
    i = int(np.argmax(mask))
    return i if mask[i] else None


def chase(b: Bars, start: int, side: int, first_limit: float) -> tuple[int, float]:
    """An exit that must happen: `side` is the position's (+1 long, sell to close). Returns (bar, price)."""
    limit = first_limit
    n = len(b.t)
    for j in range(start, n):
        if (b.h[j] > limit) if side > 0 else (b.l[j] < limit):
            return j, limit
        limit = b.c[j] + side * b.tick
    return n - 1, float(b.c[n - 1])


def enter(b: Bars, it: Intent, k: int) -> tuple[int, float, int] | None:
    """(bar, fill price, attempt number from 0), or None if never filled."""
    n = len(b.t)
    if it.rest_until is not None:
        end = int(np.searchsorted(b.t, it.rest_until))
        for j in range(k, min(end, n)):
            if (b.l[j] < it.price) if it.side > 0 else (b.h[j] > it.price):
                return j, it.price, 0
            if it.stop is not None and ((b.l[j] <= it.stop) if it.side > 0 else (b.h[j] >= it.stop)):
                return None
        return None
    limit = it.price
    for attempt in range(REQUOTES + 1):
        j = k + attempt
        if j >= n:
            return None
        if attempt:
            limit = b.c[j - 1] - it.side * b.tick
        if (b.l[j] < limit) if it.side > 0 else (b.h[j] > limit):
            return j, float(limit), attempt
    return None


def exits(b: Bars, it: Intent, j: int, stop_mode: str) -> list[tuple[int, float, float, bool]]:
    """[(bar, price, share, taker)] closing the whole position opened in bar j."""
    n, side = len(b.t), it.side
    time_bar = n - 1 if it.t_exit is None else min(n - 1, max(j + 1, int(np.searchsorted(b.t, it.t_exit))))
    window = slice(j, time_bar)
    low, high = b.l[window], b.h[window]
    stop_at, level = None, None
    steps = [(0, it.stop)] if it.stop is not None else []
    steps += list(it.stop_steps)
    if steps:
        levels = np.full(time_bar - j, np.nan)
        for since, value in steps:
            a = max(0, int(np.searchsorted(b.t, since)) - j) if since else 0
            levels[a:] = value
        with np.errstate(invalid="ignore"):
            hit = first(low <= levels) if side > 0 else first(high >= levels)
        if hit is not None:
            stop_at, level = j + hit, float(levels[hit])
    out, left = [], 1.0
    for price, share in sorted(it.targets, key=lambda x: x[0] * side):
        if price is None:
            continue
        a = j + 1
        got = first((b.h[a:time_bar] > price) if side > 0 else (b.l[a:time_bar] < price))
        if got is not None and (stop_at is None or a + got < stop_at):
            take = min(share, left)
            if take > 1e-9:
                out.append((a + got, float(price), take, False))
                left -= take
    if left > 1e-9:
        if stop_at is not None:
            if stop_mode == "b":
                gap = min(level, b.o[stop_at]) if side > 0 else max(level, b.o[stop_at])
                out.append((stop_at, float(gap if stop_at > j else level), left, True))
            else:
                x, price = chase(b, stop_at + 1, side, level) if stop_at + 1 < n else (n - 1, float(b.c[-1]))
                out.append((x, price, left, False))
        else:
            ref = float(b.c[time_bar - 1])
            x, price = chase(b, time_bar, side, ref)
            out.append((x, price, left, False))
    return out


def funding_cost(b: Bars, side: int, a: int, z: int) -> float:
    """Fraction of notional paid (negative: received) between two times."""
    if not len(b.funding_t):
        return 0.0
    lo, hi = np.searchsorted(b.funding_t, [a, z], side="right")
    return side * float(b.funding_r[lo:hi].sum())


# ───────────────────────── charges: fraction of the SIGNAL notional ─────────────────────────
def crypto_costs(b: Bars, it: Intent, entry: float, fills: list) -> dict[str, float]:
    fee = CRYPTO_MAKER * entry + sum(share * price * (CRYPTO_TAKER if taker else CRYPTO_MAKER) for _, price, share, taker in fills)
    base = fee / it.price
    tick = 2 * b.tick / it.price                    # one tick on the way in and one on the way out
    return {"A": base, "B": base + tick, "Bbps": base + 2 * it.extra["reliance_bps"] / 1e4}


def india_equity_costs(b: Bars, it: Intent, entry: float, fills: list) -> dict[str, float]:
    """Intraday MIS on Rs 50,000: brokerage min(20, 0.03%) an order, STT 0.025% on sells, exchange 0.0030699%, SEBI 0.0001%, stamp 0.003% on buys, GST 18%."""
    qty = 50_000.0 / it.price
    orders = [(it.side, entry, 1.0)] + [(-it.side, price, share) for _, price, share, _ in fills]
    total = 0.0
    for side, price, share in orders:
        value = price * qty * share
        service = min(20.0, 0.0003 * value) + value * (0.000030699 + 0.000001)
        total += service * 1.18 + value * (0.00025 if side < 0 else 0.00003)
    base = total / 50_000.0
    return {"A": base, "B": base + 2 * INDIA_SLIP_RS / it.price, "Bbps": base + 2 * it.extra["reliance_bps"] / 1e4}


def run(b: Bars, intents: list[Intent], costs, stop_mode: str = "a", one_at_a_time: bool = True) -> list[dict]:
    """One row per signal. `net_*` are fractions of the signal notional, measured from the actual fill; `drift` is what waiting cost against the signal price."""
    rows, busy = [], -1
    for it in sorted(intents, key=lambda x: x.t):
        k = int(np.searchsorted(b.t, it.t))
        if k >= len(b.t) - 1 or (one_at_a_time and it.t <= busy) or b.t[k] - it.t > 3 * b.seconds:
            continue
        it.extra.setdefault("reliance_bps", INDIA_SLIP_RS / reliance_price(it.day or int(it.t // 86400)) * 1e4)
        got = enter(b, it, k)
        row = {"day": it.day or int(it.t // 86400), "t": it.t, "reliance_bps": it.extra["reliance_bps"], "filled": got is not None, "has_stop": it.stop is not None}
        if got is None:
            fills = exits(b, it, k, stop_mode)                          # what it would have made at the signal price
            entry, j = it.price, k
        else:
            j, entry, row["attempt"] = got
            fills = exits(b, it, j, stop_mode)
            row["delay_min"] = (int(b.t[j]) - it.t) / 60.0
            row["drift_bps"] = it.side * (entry - it.price) / it.price * 1e4
        gross = it.side * (sum(share * price for _, price, share, _ in fills) - entry) / it.price
        last = max(x for x, *_ in fills)
        funding = funding_cost(b, it.side, int(b.t[j]), int(b.t[last])) * entry / it.price
        charged = costs(b, it, entry, fills)
        key = "net" if got is not None else "missed"
        for name in SCENARIOS:
            row[f"{key}_{name}"] = float(gross - charged[name] - funding)
        rows.append(row)
        busy = int(b.t[last]) if got is not None else int(b.t[min(len(b.t) - 1, k + REQUOTES)])
    return rows
