"""Picks the locked-call settings per horizon (entry window, part booking at the first target, rest after a losing call) from the stored daily bars. Run on the server:

    python -m app.services.call_calibration [--stocks 80] [--years 4] [--dry-run]

It replays the engine's own buy cards on the owner's stocks (completed daily bars only), plays every card through ``call_book.play`` one call at a time per stock (a new call
only after the last one ended and rested), and compares each setting on the earlier part of the history; a setting replaces the defaults only when it also does at least as
well on the later, unseen part. It also measures, from the stored nightly verdicts, how often a buy call flipped within a few nights. The results go to the server log and the
``call_book_settings`` table only: nothing of this is shown in the app. Reads the database; writes only ``call_book_settings`` (not with --dry-run); calls no broker."""
from __future__ import annotations

import argparse
import itertools
import logging
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.call_book import DEFAULTS, HORIZONS, play, realised_pct

logger = logging.getLogger(__name__)

COST_PCT = 0.2                     # round trip, in % of the entry price
MIN_TRADES = 40                    # fewer traded calls than this in either part: the defaults stay
TRAIN_SHARE = 0.6
STEP = 5                           # a card every 5 sessions, as the engine's own backtest does
WARMUP = {"swing": 260, "positional": 700, "long_term": 1100}
GRID = {
    "swing": {"entry_window": (3, 5, 8), "part_book": (False, True), "cool_after_loss": (0, 3, 5, 10)},
    "positional": {"entry_window": (5, 10, 15), "part_book": (False, True), "cool_after_loss": (0, 5, 10, 20)},
    "long_term": {"entry_window": (10, 20, 30), "part_book": (False, True), "cool_after_loss": (0, 10, 20, 40)},
}


def collect_cards(df: Any, horizon: str, *, step: int = STEP, start: int | None = None) -> list[dict[str, Any]]:
    """The engine's bullish buy cards on this stock, one look every ``step`` sessions (index = the bar the card was made on, levels from that bar and before only)."""
    from app.services import technical_engine as te
    cfg = te.EngineConfig()
    out = []
    t = max(WARMUP[horizon], start or 0)
    while t < len(df) - 2:
        hist = df.iloc[: t + 1]
        try:
            res = te.analyze_horizon(horizon, hist, None, cfg, hist.index[-1])
        except Exception:  # noqa: BLE001 - one bad look never stops the replay
            res = {}
        if res.get("status") == "available" and res.get("direction") in ("BULLISH", "STRONG_BULLISH") and res.get("entry") and res.get("stop_loss") and res.get("targets"):
            tg = [float(x["price"]) for x in res["targets"]]
            planned, stop = float(res["entry"]["planned_price"]), float(res["stop_loss"]["price"])
            if stop < planned < tg[0]:
                out.append({"t": t, "status": res.get("entry_status") or "WAIT_FOR_ENTRY", "planned": planned, "stop": stop, "t1": tg[0], "t2": tg[1] if len(tg) > 1 and tg[1] > tg[0] else None})
        t += step
    return out


def run_sequence(cards: list[dict[str, Any]], o: Any, h: Any, lo: Any, c: Any, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """One stock: calls one at a time, as the call book makes them (no new call while one is active or resting). Returns each ended call with its R and sessions."""
    out: list[dict[str, Any]] = []
    blocked = -1
    n = len(o)
    for cd in cards:
        t = cd["t"]
        if t <= blocked:
            continue
        s = t + 1
        r = play(cd["status"], cd["planned"], cd["stop"], cd["t1"], cd["t2"], o[s:], h[s:], lo[s:], c[s:], cfg)
        if r["status"] in ("waiting", "open", "book_profit"):
            break                                                         # still running at the end of the data
        end = s + (r["k_out"] if r.get("k_out") is not None else (r.get("k_in") if r.get("k_in") is not None else min(int(cfg["entry_window"]), n - s) - 1))
        pct = realised_pct(r)
        traded = pct is not None and r["status"] != "cancelled"
        rec = {"t": t, "status": r["status"], "traded": traded, "fill_sessions": None if r.get("k_in") is None else r["k_in"] + 1}
        net = (pct or 0.0) - COST_PCT
        if traded:
            risk_pct = 100 * (r["entry"] - cd["stop"]) / r["entry"]
            rec.update(pct=net, r=net / risk_pct if risk_pct > 0 else 0.0, sessions=end - s + 1)
        out.append(rec)
        rest = int(cfg["cool_after_loss"]) if traded and net <= 0 else int(cfg.get("cool_after_win") or 0) if traded else 0
        blocked = end + rest
    return out


def score(trades: list[dict[str, Any]]) -> dict[str, Any]:
    rs = [t["r"] for t in trades if t["traded"]]
    if not rs:
        return {"n": 0, "mean_r": None, "total_r": 0.0, "hit": None, "score": float("-inf")}
    mean = sum(rs) / len(rs)
    return {"n": len(rs), "mean_r": round(mean, 4), "total_r": round(sum(rs), 3), "hit": round(sum(1 for r in rs if r > 0) / len(rs), 4), "score": mean * math.sqrt(len(rs))}


def grid(horizon: str) -> list[dict[str, Any]]:
    g = GRID[horizon]
    keys = list(g)
    return [DEFAULTS[horizon] | dict(zip(keys, vals)) for vals in itertools.product(*(g[k] for k in keys))]


def choose(stocks: list[dict[str, Any]], horizon: str) -> dict[str, Any]:
    """``stocks``: [{cards, o, h, lo, c, split}] where ``split`` is the first bar index of the unseen part. Picks the best setting on the earlier part; keeps it only if the
    unseen part agrees (at least the defaults' result there, enough trades in both parts)."""
    def run(cfg: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        train: list[dict[str, Any]] = []
        test: list[dict[str, Any]] = []
        for s in stocks:
            for t in run_sequence(s["cards"], s["o"], s["h"], s["lo"], s["c"], cfg):
                (train if t["t"] < s["split"] else test).append(t)
        return score(train), score(test)
    default = DEFAULTS[horizon]
    d_train, d_test = run(default)
    best, best_train, best_test = default, d_train, d_test
    for cfg in grid(horizon):
        tr, te_ = run(cfg)
        if tr["n"] >= MIN_TRADES and tr["score"] > best_train["score"]:
            best, best_train, best_test = cfg, tr, te_
    accepted = best is not default and best_test["n"] >= MIN_TRADES and d_test["score"] != float("-inf") and best_test["score"] >= d_test["score"]
    chosen = best if accepted else default
    def plain(d: dict[str, Any]) -> dict[str, Any]:            # the ranking number is not JSON-safe when there were no trades
        return {k: v for k, v in d.items() if k != "score"}
    return {"settings": {k: chosen[k] for k in GRID[horizon]}, "accepted": accepted, "default": {"train": plain(d_train), "test": plain(d_test)},
            "best": {"settings": {k: best[k] for k in GRID[horizon]}, "train": plain(best_train), "test": plain(best_test)}}


def flip_stats(db: Any, user_id: Any, *, nights: int = 3) -> dict[str, Any]:
    """From the stored nightly verdicts: of the buy calls, how many were no longer a buy on one of the next ``nights`` stored nights."""
    from sqlalchemy import select

    from app.models.stock_verdict import StockVerdict
    seq: dict[tuple[Any, str], list[tuple[Any, str]]] = defaultdict(list)
    for iid, h, day, v in db.execute(select(StockVerdict.instrument_id, StockVerdict.horizon, StockVerdict.as_of, StockVerdict.verdict).where(StockVerdict.user_id == user_id)
                                     .order_by(StockVerdict.as_of)):
        seq[(iid, h)].append((day, v))
    out: dict[str, Any] = {}
    for hz in HORIZONS:
        new_buys = flipped = 0
        for (_, h), rows in seq.items():
            if h != hz:
                continue
            for k, (_, v) in enumerate(rows):
                if v in ("buy_now", "buy_on_trigger") and (k == 0 or rows[k - 1][1] not in ("buy_now", "buy_on_trigger")):
                    nxt = rows[k + 1:k + 1 + nights]
                    if len(nxt) == nights:
                        new_buys += 1
                        flipped += any(x[1] not in ("buy_now", "buy_on_trigger") for x in nxt)
        out[hz] = {"new_buys": new_buys, "flipped_within": nights, "flipped": flipped, "flip_pct": round(100 * flipped / new_buys, 1) if new_buys else None}
    return out


def _owner(db: Any) -> Any:
    from sqlalchemy import select

    from app.models import BrokerCredential, User, UserMarketDataSettings
    return db.scalar(select(User.id).join(UserMarketDataSettings, UserMarketDataSettings.user_id == User.id).join(BrokerCredential, BrokerCredential.user_id == User.id)
                     .where(User.email_verified.is_(True), UserMarketDataSettings.selected_provider == "dhan", BrokerCredential.broker == "dhan").order_by(User.created_at).limit(1))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stocks", type=int, default=80, help="how many of the owner's stocks with the longest stored history to replay")
    ap.add_argument("--years", type=float, default=4.0, help="how many recent years of cards to replay (the warm-up bars before them are used too)")
    ap.add_argument("--horizons", default=",".join(HORIZONS))
    ap.add_argument("--dry-run", action="store_true", help="measure and log only; leave call_book_settings unchanged")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    from app.db import engine
    from app.models import MarketBar
    from app.models.stock_call import CallBookSettings
    from app.research_daily import user_universe
    from app.services import research_pipeline as rp
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        user_id = _owner(db)
        if user_id is None:
            logger.error("call_calibration no Dhan owner found")
            return 1
        logger.info("call_calibration flips %s", flip_stats(db, user_id))
        ids = [i.id for i in user_universe(db, user_id)]
        counts = dict(db.execute(select(MarketBar.instrument_id, func.count()).where(MarketBar.instrument_id.in_(ids), MarketBar.interval == "1d", MarketBar.is_synthetic.is_(False))
                                 .group_by(MarketBar.instrument_id)).all())
        pick = sorted((iid for iid in ids if counts.get(iid, 0) >= 600), key=lambda i: (-counts[i], str(i)))[: args.stocks]
        logger.info("call_calibration stocks=%d (of %d with stored history)", len(pick), sum(1 for i in ids if counts.get(i, 0) >= 600))
        frames = {}
        for iid in pick:
            f = rp._daily_frame(db, iid, None, limit=6000)
            if f is not None and len(f) >= 600:
                frames[iid] = f
        for horizon in [h for h in args.horizons.split(",") if h in HORIZONS]:
            stocks = []
            for iid, f in frames.items():
                if len(f) < WARMUP[horizon] + 120:
                    continue
                first = f.index.searchsorted(f.index[-1] - timedelta(days=int(365 * args.years)))
                cards = collect_cards(f, horizon, start=int(first))
                if not cards:
                    continue
                span = range(cards[0]["t"], len(f))
                stocks.append({"cards": cards, "o": f["open"].to_numpy(dtype=float), "h": f["high"].to_numpy(dtype=float), "lo": f["low"].to_numpy(dtype=float),
                               "c": f["close"].to_numpy(dtype=float), "split": span[int(len(span) * TRAIN_SHARE)] if len(span) else len(f)})
            result = choose(stocks, horizon)
            logger.info("call_calibration horizon=%s stocks=%d cards=%d result=%s", horizon, len(stocks), sum(len(s["cards"]) for s in stocks), result)
            fills = [t["fill_sessions"] for s in stocks for t in run_sequence(s["cards"], s["o"], s["h"], s["lo"], s["c"], DEFAULTS[horizon] | result["settings"]) if t["fill_sessions"]]
            if fills:
                fills.sort()
                logger.info("call_calibration horizon=%s fill_sessions median=%s p80=%s", horizon, fills[len(fills) // 2], fills[int(len(fills) * 0.8)])
            if args.dry_run:
                continue
            row = db.scalar(select(CallBookSettings).where(CallBookSettings.horizon == horizon))
            measured = {"result": result, "stocks": len(stocks), "fills": len(fills), "at": now.isoformat()}
            if row is None:
                db.add(CallBookSettings(horizon=horizon, settings=result["settings"], measured=measured, computed_at=now))
            else:
                row.settings, row.measured, row.computed_at = result["settings"], measured, now
            db.commit()
            logger.info("call_calibration horizon=%s saved accepted=%s", horizon, result["accepted"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
