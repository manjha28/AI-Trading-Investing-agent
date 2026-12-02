"""Backtest of the 5 EMA alert-candle strategy, the same rule the Delta forward test runs (`forward.replay`), over stored historical candles.

There is one implementation of the rule: this module calls `forward.replay` and only reshapes its trades into the backtest result format.
Alert, stop-order entry, stop at the alert candle's far extreme (plus the buffer), target at `rr` times the stop distance, a bar touching both
counts as stopped, adverse slippage and the taker fee on both legs. Completed candles only. Fixed whole contracts per trade.
NOT modelled: funding, margin and liquidation, cross margin, order-book depth. Results are hypothetical and never real P&L.
"""
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from app.crypto_delta.backtest import CENT, EQUITY_POINTS, ZERO, ContractSpec, _money, _plain
from app.crypto_delta.candles import RESOLUTION_SECONDS, Candle
from app.crypto_delta.forward import FiveEmaParams, Spec, _trade, replay

LABEL = "Hypothetical backtest on historical candles. Not a position, an order, or real P&L."


def run_five_ema_backtest(candles: list[Candle], resolution: str, params: dict[str, Any], spec: ContractSpec, *,
                          initial_capital: Decimal, contracts: Decimal, slippage_bps: Decimal) -> dict[str, Any]:
    if contracts != contracts.to_integral_value() or contracts < 1:
        raise ValueError("The 5 EMA backtest trades a whole number of contracts (at least 1).")
    qty = int(contracts)
    step = timedelta(seconds=RESOLUTION_SECONDS[resolution])
    fp = FiveEmaParams(ema=params["ema"], rr=params["rr"], direction=params["direction"], stop_buffer_pct=params["stop_buffer_pct"])
    fspec = Spec(spec.symbol, spec.contract_value, spec.taker_fee, spec.tick_size)
    start = candles[0].open_time + step * (fp.ema * 3) if candles else datetime.min
    out = replay(candles, spec.symbol, fp, fspec, qty, slippage_bps, start)
    index_of = {c.open_time: i for i, c in enumerate(candles)}

    def tick(price: Decimal) -> str:
        if not spec.tick_size or spec.tick_size <= 0:
            return str(price)
        return str((price / spec.tick_size).quantize(Decimal(1), rounding=ROUND_HALF_EVEN) * spec.tick_size)

    raw = list(out["trades"])
    if out["open_positions"] and candles:        # a position still open at the end of the data is marked at the last close, as the engine does
        pos, last = out["open_positions"][0], candles[-1]
        sell = pos["side"] == "sell"
        entry_fill, entry_time = Decimal(pos["entry_fill"]), datetime.fromisoformat(pos["entry_time"])
        slip = slippage_bps / Decimal(10000)
        exit_fill = last.close * (Decimal(1) + slip if sell else Decimal(1) - slip)
        entry_raw = entry_fill / (Decimal(1) - slip if sell else Decimal(1) + slip)
        raw.append(_trade(pos["side"], spec.symbol, qty, fspec, entry_time, entry_time, last.open_time + step, entry_raw, entry_fill, last.close, exit_fill,
                          Decimal(pos["stop_initial"]), Decimal(pos["target"]), "end_of_data"))
    trades, nets, equity, realized = [], [], [], ZERO
    if candles:
        equity.append((candles[0].open_time, initial_capital))
    for t in raw:
        entry_time, exit_time = datetime.fromisoformat(t["entry_time"]), datetime.fromisoformat(t["exit_time"])
        net = Decimal(t["net_pnl"])
        realized += net
        nets.append(net)
        equity.append((exit_time, initial_capital + realized))
        notional = Decimal(qty) * spec.contract_value * Decimal(t["entry_fill"])
        trades.append({
            "side": "long" if t["side"] == "buy" else "short", "contracts": str(qty), "notional_usd": _money(notional), "margin_used": None, "leverage": None,
            "entry_time": t["entry_time"], "exit_time": t["exit_time"], "entry_price": tick(Decimal(t["entry_fill"])), "exit_price": tick(Decimal(t["exit_fill"])),
            "gross_pnl": _money(Decimal(t["gross_pnl"]) - Decimal(t["slippage_cost"])), "fees": _money(Decimal(t["fees"])), "net_pnl": _money(net),
            "exit_reason": t["exit_reason"], "bars_held": max(index_of.get(exit_time, index_of.get(entry_time, 0)) - index_of.get(entry_time, 0), 0),
            "stop": t["stop_initial"], "target": t["target"], "signal_time": t["signal_time"],
        })
    if candles:
        equity.append((candles[-1].open_time, initial_capital + realized))
    wins, losses = [x for x in nets if x > 0], [x for x in nets if x < 0]
    peak, max_dd = initial_capital, ZERO
    for _, value in equity:
        peak = max(peak, value)
        max_dd = max(max_dd, peak - value)
    net_total = sum(nets, ZERO)
    gross_profit, gross_loss = sum(wins, ZERO), -sum(losses, ZERO)
    n = len(candles)
    held = sum(t["bars_held"] for t in trades)
    metrics = {
        "closed_trades": len(trades), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": str((Decimal(len(wins)) * 100 / len(nets)).quantize(CENT)) if nets else None,
        "net_pnl": _money(net_total) if nets else None,
        "return_pct": str((net_total * 100 / initial_capital).quantize(CENT)) if nets else None,
        "gross_profit": _money(gross_profit), "gross_loss": _money(gross_loss),
        "profit_factor": str((gross_profit / gross_loss).quantize(CENT)) if gross_loss > 0 else None,
        "expectancy": _money(net_total / len(nets)) if nets else None,
        "avg_win": _money(gross_profit / len(wins)) if wins else None,
        "avg_loss": _money(-gross_loss / len(losses)) if losses else None,
        "max_drawdown": _money(max_dd), "max_drawdown_pct": str((max_dd * 100 / peak).quantize(CENT)) if peak > 0 else None,
        "exposure_pct": str((Decimal(held) * 100 / n).quantize(CENT)) if n else None,
        "total_fees": _money(sum((Decimal(t["fees"]) for t in trades), ZERO)),
        "skipped_entries_no_atr": 0, "data_gap_exits": 0, "liquidations": 0, "skipped_entries_margin": 0, "skipped_entries_size": 0,
        "max_notional_usd": _money(max((Decimal(t["notional_usd"]) for t in trades), default=ZERO)), "max_margin_used": None,
    }
    stride = max(1, len(equity) // EQUITY_POINTS)
    sampled = equity[::stride]
    if equity and sampled[-1][0] != equity[-1][0]:
        sampled.append(equity[-1])
    return {
        "hypothetical": True, "label": LABEL, "metrics": metrics, "trades": trades,
        "equity": [{"time": when.isoformat(), "equity": _money(value)} for when, value in sampled],
        "assumptions": {
            "venue": "Delta Exchange India, linear USD perpetual", "contract_value": str(spec.contract_value),
            "tick_size": str(spec.tick_size) if spec.tick_size else None, "fee_rate_per_fill": str(spec.taker_fee),
            "fee_source": "exchange product data (taker rate applied to every fill)", "slippage_bps": str(slippage_bps),
            "contracts_per_trade": _plain(contracts), "sizing_mode": "contracts", "sizing_value": _plain(contracts),
            "units_per_contract": str(spec.contract_value), "initial_capital_usd": str(initial_capital),
            "margin": {"model": "none (fixed contracts per trade, as in the forward test)", "leverage": None, "max_leverage": _plain(spec.max_leverage) if spec.max_leverage else None,
                       "source": "Delta Exchange product data"},
            "fill_model": "stop-order entry at the alert level (a gap fills at the open); stop at the alert candle's far extreme; stop before target inside a bar",
            "rule_source": "same function as the forward test (crypto_delta.forward.replay)",
            "not_modelled": ["funding payments", "margin and liquidation", "cross margin", "order-book depth"],
        },
    }
