"""Crypto (Delta Exchange India perpetuals) research API: candles, strategies, backtests.

Self-contained and separate from the Indian-equity system. Research only: nothing here places an
order. Backtest results are hypothetical, stored per owner, and never mixed with portfolio P&L.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import get_active_session, require_csrf
from app.config import settings
from app.crypto_delta.five_ema_backtest import run_five_ema_backtest
from app.crypto_delta.rule_strategies import RULE_STRATEGIES, run_rule_backtest
from app.crypto_delta.scanner_strategies import SCANNER_STRATEGIES, funding_context
from app.crypto_delta.backtest import MAX_BARS, ContractSpec, _plain, run_backtest
from app.crypto_delta.candles import (
    MAX_SYNC_DAYS, RESOLUTION_SECONDS, SYMBOL_PATTERN, CandleDataError, find_gaps, load_candles, sync_candles,
)
from app.crypto_delta import forward as crypto_forward
from app.delta_research.collector import delta_research_manager, feed_wanted, set_feed_wanted
from app.crypto_delta.strategies import STRATEGIES, ParamError, resolve_params
from app.db import get_db
from app.delta_research.store import DeltaResearchStore
from app.models import UserSession
from app.models.crypto_delta import CryptoBacktestRun, CryptoForwardTest

STRATEGIES.update(SCANNER_STRATEGIES)      # the Delta scanner's strategies are backtestable here too
STRATEGIES.update(RULE_STRATEGIES)         # rule strategies with their own exits (breakeven, trailing, time stop)
router = APIRouter(prefix="/crypto-delta", tags=["crypto-delta"])
DISCLAIMER = "Decision support, not investment advice. Backtests are hypothetical."
Resolution = str


def require_verified_session(active_session: UserSession = Depends(get_active_session)) -> UserSession:
    if not active_session.user.email_verified:
        raise HTTPException(
            status_code=403,
            detail={"code": "email_verification_required", "message": "Verify your email address first."},
        )
    return active_session


def _decimal(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _contract_spec(symbol: str) -> ContractSpec:
    """Exchange-published contract data from the stored Delta product list. Fails closed."""
    if not SYMBOL_PATTERN.match(symbol):
        raise HTTPException(status_code=422, detail="Invalid contract symbol.")
    if not settings.delta_research_enabled or not settings.delta_research_db_path:
        raise HTTPException(status_code=503, detail="Delta product data is not available (research store disabled).")
    try:
        with DeltaResearchStore(settings.delta_research_db_path, read_only=True) as store:
            product_id = store.product_id_for_symbol(symbol)
            detail = store.product_detail(product_id, 1) if product_id else None
    except Exception:
        raise HTTPException(status_code=503, detail="Delta product data is unavailable.") from None
    if detail is None:
        raise HTTPException(status_code=404, detail=f"{symbol} is not a known Delta contract.")
    meta = detail["product"].get("metadata") or {}
    quoting = (meta.get("quoting_asset") or {}).get("symbol") if isinstance(meta.get("quoting_asset"), dict) else None
    contract_value, taker, maker = (_decimal(meta.get(k)) for k in ("contract_value", "taker_commission_rate", "maker_commission_rate"))
    if detail["product"].get("contract_type") != "perpetual_futures":
        raise HTTPException(status_code=422, detail=f"{symbol} is not a perpetual contract.")
    if quoting != "USD":
        raise HTTPException(status_code=409, detail="Only USD-quoted contracts are supported; no FX conversion is applied.")
    if contract_value is None or contract_value <= 0 or taker is None or taker < 0 or maker is None:
        raise HTTPException(status_code=409, detail="Contract value or fee rates are unavailable; refusing to assume them.")
    initial_margin, maintenance_margin = _decimal(meta.get("initial_margin")), _decimal(meta.get("maintenance_margin"))
    if initial_margin is None or initial_margin <= 0 or maintenance_margin is None or not 0 < maintenance_margin < initial_margin:
        raise HTTPException(status_code=409, detail="Margin data (initial/maintenance margin) is unavailable for this contract; refusing to assume it.")
    limit = _decimal(meta.get("position_size_limit"))
    return ContractSpec(
        symbol, contract_value, _decimal(meta.get("tick_size")), taker, maker,
        initial_margin_pct=initial_margin, maintenance_margin_pct=maintenance_margin, default_leverage=_decimal(meta.get("default_leverage")),
        liquidation_penalty_factor=_decimal(meta.get("liquidation_penalty_factor")),
        position_size_limit=int(limit) if limit is not None and limit > 0 else None,
    )


def _spec_json(spec: ContractSpec) -> dict[str, Any]:
    return {
        "symbol": spec.symbol, "contract_value": str(spec.contract_value),
        "tick_size": str(spec.tick_size) if spec.tick_size else None,
        "taker_fee_rate": str(spec.taker_fee), "maker_fee_rate": str(spec.maker_fee), "quote_currency": "USD",
        "units_per_contract": str(spec.contract_value),
        "initial_margin_pct": str(spec.initial_margin_pct) if spec.initial_margin_pct is not None else None,
        "maintenance_margin_pct": str(spec.maintenance_margin_pct) if spec.maintenance_margin_pct is not None else None,
        "max_leverage": _plain(spec.max_leverage) if spec.max_leverage else None,
        "default_leverage": _plain(spec.default_leverage) if spec.default_leverage else None,
        "liquidation_penalty_factor": str(spec.liquidation_penalty_factor) if spec.liquidation_penalty_factor is not None else None,
        "position_size_limit": spec.position_size_limit,
        "source": "Delta Exchange product data",
    }


def _resolution(value: str) -> str:
    if value not in RESOLUTION_SECONDS:
        raise HTTPException(status_code=422, detail=f"resolution must be one of {', '.join(RESOLUTION_SECONDS)}")
    return value


def _window(resolution: str, days: int) -> tuple[datetime, datetime]:
    if not 1 <= days <= MAX_SYNC_DAYS[resolution]:
        raise HTTPException(status_code=422, detail=f"days must be 1 to {MAX_SYNC_DAYS[resolution]} for {resolution} candles.")
    step = RESOLUTION_SECONDS[resolution]
    end = datetime.fromtimestamp(int(datetime.now(timezone.utc).timestamp()) // step * step, timezone.utc)
    return end - timedelta(days=days), end


class _Numbers(BaseModel):
    @field_validator("*", mode="before")
    @classmethod
    def no_floats(cls, value: Any) -> Any:
        if isinstance(value, float):
            raise ValueError("send numbers as strings or integers, never floats")
        return value


class SyncRequest(_Numbers):
    model_config = ConfigDict(extra="forbid")
    symbol: str
    resolution: Resolution
    days: int | None = Field(default=None, ge=1, le=1460)
    start: datetime | None = None  # with end: re-download exactly this window (e.g. a stored backtest's)
    end: datetime | None = None


class BacktestRequest(_Numbers):
    model_config = ConfigDict(extra="forbid")
    strategy_id: str
    symbol: str
    resolution: Resolution
    days: int = Field(ge=1, le=1460)
    params: dict[str, Any] = Field(default_factory=dict)
    contracts: Decimal = Field(default=Decimal("10"), gt=0, le=Decimal("1000000"))
    initial_capital: Decimal = Field(default=Decimal("1000"), ge=Decimal("1"), le=Decimal("10000000"))
    slippage_bps: Decimal = Field(default=Decimal("0"), ge=0, le=Decimal("100"))
    leverage: Decimal | None = Field(default=None, ge=1, le=1000)          # default: min(10x, the contract's maximum)
    sizing_mode: Literal["contracts", "notional_usd", "risk_pct", "margin_pct"] = "contracts"
    notional_usd: Decimal | None = Field(default=None, gt=0, le=Decimal("100000000"))
    risk_pct: Decimal | None = Field(default=None, gt=0, le=100)
    margin_pct: Decimal | None = Field(default=None, gt=0, le=100)    # margin per trade as % of current equity (size = that x leverage)
    include_gst: bool = True                                          # Delta India charges 18% GST on trading fees
    include_funding: bool = True                                      # Delta's hourly funding series, when reachable
    window_end: datetime | None = None                       # pin the window end (a timezone-aware bar boundary) to reproduce a run exactly; default: the latest completed candle


def _quality(candles: list, resolution: str, start: datetime, end: datetime, extra: dict[str, Any]) -> dict[str, Any]:
    step = RESOLUTION_SECONDS[resolution]
    expected = int((end - start).total_seconds() // step)
    gaps = find_gaps(candles, resolution)
    return {
        "source": "Delta Exchange India public history (completed candles)",
        "bars": len(candles), "expected_bars": expected,
        "coverage_pct": str((Decimal(len(candles)) * 100 / expected).quantize(Decimal("0.1"))) if expected else None,
        "first_bar": candles[0].open_time.isoformat() if candles else None,
        "last_bar": candles[-1].open_time.isoformat() if candles else None,
        "gaps": len(gaps), "missing_bars": sum(g[2] for g in gaps),
        "largest_gap_bars": max((g[2] for g in gaps), default=0), **extra,
    }


def _run_json(row: CryptoBacktestRun, *, full: bool) -> dict[str, Any]:
    body = {
        "id": str(row.id), "created_at": row.created_at.isoformat(), "strategy_id": row.strategy_id,
        "strategy_name": STRATEGIES[row.strategy_id].name if row.strategy_id in STRATEGIES else row.strategy_id,
        "symbol": row.symbol, "resolution": row.resolution, "window_start": row.window_start.isoformat(),
        "window_end": row.window_end.isoformat(), "bars_used": row.bars_used, "status": row.status,
        "hypothetical": row.hypothetical, "metrics": row.metrics, "disclaimer": DISCLAIMER,
    }
    if full:
        body |= {"params": {k: str(v) for k, v in row.params.items()}, "assumptions": row.assumptions,
                 "data_quality": row.data_quality, "trades": row.trades, "equity": row.equity,
                 "label": "Hypothetical backtest on historical candles. Not a position, an order, or real P&L."}
    return body


@router.get("/strategies")
def list_strategies(_: UserSession = Depends(require_verified_session)) -> dict[str, Any]:
    return {
        "resolutions": list(RESOLUTION_SECONDS),
        "max_days": MAX_SYNC_DAYS,
        "strategies": [
            {
                "id": s.id, "name": s.name, "description": s.description,
                "params": [
                    {"key": p.key, "label": p.label, "kind": p.kind, "default": str(p.default).lower() if p.kind == "bool" else str(p.default),
                     "minimum": None if p.minimum is None else str(p.minimum), "maximum": None if p.maximum is None else str(p.maximum)}
                    for p in s.params
                ],
            }
            for s in STRATEGIES.values()
        ],
        "disclaimer": DISCLAIMER,
    }


@router.get("/contracts/{symbol}")
def contract_info(symbol: str, _: UserSession = Depends(require_verified_session)) -> dict[str, Any]:
    return _spec_json(_contract_spec(symbol.upper()))


@router.get("/candles")
def stored_candles(
    response: Response,
    symbol: str = Query(max_length=32),
    resolution: str = Query(default="15m"),
    limit: int = Query(default=500, ge=10, le=5000),
    start: datetime | None = Query(default=None, description="With end: return this exact window (e.g. a backtest's)."),
    end: datetime | None = Query(default=None),
    _: UserSession = Depends(require_verified_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    symbol = symbol.upper()
    _resolution(resolution)
    if not SYMBOL_PATTERN.match(symbol):
        raise HTTPException(status_code=422, detail="Invalid contract symbol.")
    now = datetime.now(timezone.utc)
    if (start is None) != (end is None):
        raise HTTPException(status_code=422, detail="Provide both start and end, or neither.")
    if start is not None and end is not None:
        if start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise HTTPException(status_code=422, detail="start and end must be timezone-aware with start before end.")
        candles = load_candles(db, symbol, resolution, start, end, now=now)[:limit]
    else:
        horizon = now - timedelta(seconds=RESOLUTION_SECONDS[resolution] * limit * 3)
        candles = load_candles(db, symbol, resolution, horizon, now + timedelta(seconds=1), now=now)[-limit:]
    return {
        "symbol": symbol, "resolution": resolution, "source": "delta_rest_history", "count": len(candles),
        "candles": [
            {"timestamp": c.open_time.isoformat(), "open": str(c.open), "high": str(c.high), "low": str(c.low),
             "close": str(c.close), "volume": str(c.volume)} for c in candles
        ],
        "gaps": len(find_gaps(candles, resolution)),
    }


@router.post("/candles/sync")
def sync(
    payload: SyncRequest,
    _: UserSession = Depends(require_verified_session),
    __: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    symbol = payload.symbol.upper()
    _contract_spec(symbol)  # must be a known USD perpetual
    resolution = _resolution(payload.resolution)
    if payload.days is not None and (payload.start is not None or payload.end is not None):
        raise HTTPException(status_code=422, detail="Provide days, or both start and end, not both.")
    if payload.start is not None and payload.end is not None:
        start, end = payload.start, payload.end
        if start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise HTTPException(status_code=422, detail="start and end must be timezone-aware with start before end.")
        if (end - start) > timedelta(days=MAX_SYNC_DAYS[resolution]):
            raise HTTPException(status_code=422, detail=f"At most {MAX_SYNC_DAYS[resolution]} days of {resolution} candles per download.")
    elif payload.days is not None and payload.start is None and payload.end is None:
        start, end = _window(resolution, payload.days)
    else:
        raise HTTPException(status_code=422, detail="Provide days, or both start and end.")
    try:
        report = sync_candles(db, symbol, resolution, start, end)
    except CandleDataError as error:
        raise HTTPException(status_code=502, detail=str(error)) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Delta public candle service is unreachable.") from None
    return {"symbol": symbol, "resolution": resolution, "window_start": start.isoformat(), "window_end": end.isoformat(), **report}


DEDUPE_SECONDS = 60


def _recent_identical_run(db: Session, user_id: Any, strategy_id: str, symbol: str, resolution: str, params: dict[str, Any], days: int, assumptions: dict[str, Any], now: datetime) -> Any:
    """The same owner's completed run with the same strategy, symbol, resolution, parameters, window length and sizing within the last 60 seconds (one click used to create three runs, and a moving window
    end made near-identical runs differ). Pass ``window_end`` to pin the window instead."""
    since = now - timedelta(seconds=DEDUPE_SECONDS)
    want = {k: str(v) for k, v in params.items()}
    span = timedelta(days=days)
    for row in db.scalars(select(CryptoBacktestRun).where(CryptoBacktestRun.user_id == user_id, CryptoBacktestRun.strategy_id == strategy_id, CryptoBacktestRun.symbol == symbol,
                                                           CryptoBacktestRun.resolution == resolution, CryptoBacktestRun.created_at >= since, CryptoBacktestRun.status == "completed").order_by(CryptoBacktestRun.created_at.desc())):
        if row.params == want and abs((row.window_end - row.window_start) - span) < timedelta(seconds=1) and row.assumptions == assumptions:       # same sizing, leverage, slippage and capital
            return row
    return None


@router.post("/backtests")
def create_backtest(
    payload: BacktestRequest,
    active_session: UserSession = Depends(require_verified_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    strategy = STRATEGIES.get(payload.strategy_id)
    if strategy is None:
        raise HTTPException(status_code=404, detail="Unknown strategy.")
    symbol = payload.symbol.upper()
    spec = _contract_spec(symbol)
    resolution = _resolution(payload.resolution)
    try:
        params = resolve_params(strategy, payload.params)
    except ParamError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    start, end = _window(resolution, payload.days)
    if payload.window_end is not None:
        if payload.window_end.tzinfo is None:
            raise HTTPException(status_code=422, detail="window_end must be timezone-aware.")
        step = RESOLUTION_SECONDS[resolution]
        end = datetime.fromtimestamp(int(payload.window_end.timestamp()) // step * step, timezone.utc)
        start = end - timedelta(days=payload.days)
    now = datetime.now(timezone.utc)
    expected = int((end - start).total_seconds() // RESOLUTION_SECONDS[resolution])
    if expected > MAX_BARS:
        raise HTTPException(status_code=422, detail=f"That window is {expected} bars; the limit is {MAX_BARS}. Use a coarser resolution or fewer days.")
    candles = load_candles(db, symbol, resolution, start, end, now=now)
    extra: dict[str, Any] = {"downloaded": False}
    if len(candles) < expected * 0.9:
        try:
            extra["download"] = sync_candles(db, symbol, resolution, start, end, now=now)
            extra["downloaded"] = True
        except Exception as error:  # use what is stored; the shortfall is reported, never hidden
            extra["download_error"] = str(error) if isinstance(error, CandleDataError) else "Delta public candle service is unreachable."
        candles = load_candles(db, symbol, resolution, start, end, now=now)
    minimum = strategy.warmup(params) + 30
    quality = _quality(candles, resolution, start, end, extra)
    base = dict(
        user_id=active_session.user_id, created_at=now, strategy_id=strategy.id, symbol=symbol, resolution=resolution,
        window_start=start, window_end=end, bars_used=len(candles), hypothetical=True, params={k: str(v) for k, v in params.items()},
        data_quality=quality,
    )
    if len(candles) < minimum:
        row = CryptoBacktestRun(**base, status="no_data", assumptions={}, metrics={}, trades=[], equity=[])
        db.add(row)
        db.commit()
        raise HTTPException(status_code=409, detail=f"Only {len(candles)} completed candles are available; this strategy needs at least {minimum}.")
    sizing_value = {"contracts": None, "notional_usd": payload.notional_usd, "risk_pct": payload.risk_pct, "margin_pct": payload.margin_pct}[payload.sizing_mode]
    if payload.sizing_mode != "contracts" and sizing_value is None:
        raise HTTPException(status_code=422, detail=f"sizing_mode {payload.sizing_mode} needs {payload.sizing_mode} to be set.")
    if payload.sizing_mode == "contracts" and spec.position_size_limit and payload.contracts > spec.position_size_limit:
        raise HTTPException(status_code=422, detail=f"{symbol} allows at most {spec.position_size_limit} contracts per position.")
    fd = None
    if payload.include_funding or strategy.id == "funding_extreme":
        try:
            from app.delta_lab import data as lab_data
            fd = lab_data.fetch_candles(f"FUNDING:{symbol}", "1h", int((start - timedelta(days=60)).timestamp()), int(end.timestamp()))
        except Exception:
            if strategy.id == "funding_extreme":
                raise HTTPException(status_code=502, detail="Delta funding history is unreachable; the funding strategy cannot run without it.") from None
            quality["funding_error"] = "Delta funding history was unreachable, so this run has no funding payments."
    if strategy.id == "funding_extreme":
        if fd is None or len(fd) < 24 * 30:
            raise HTTPException(status_code=409, detail="Funding history for this contract is too short for the funding strategy.")
        funding_context.set(fd[["time", "close"]])
    funding = None
    if payload.include_funding and fd is not None and len(fd):
        funding = {int(t): Decimal(str(c)) / Decimal(100) for t, c in zip(fd["time"], fd["close"]) if str(c) not in ("nan", "None")}
    fee_multiplier = Decimal("1.18") if payload.include_gst else Decimal(1)
    try:
        if strategy.runner == "five_ema":
            if payload.sizing_mode != "contracts":
                raise ValueError("This strategy trades a fixed number of contracts (as the forward test does); set position size to contracts. Leverage is not applied.")
            result = run_five_ema_backtest(candles, resolution, params, spec, initial_capital=payload.initial_capital, contracts=payload.contracts, slippage_bps=payload.slippage_bps)
        elif strategy.runner == "rules":
            result = run_rule_backtest(
                candles, resolution, strategy, params, spec,
                initial_capital=payload.initial_capital, contracts=payload.contracts, slippage_bps=payload.slippage_bps,
                leverage=payload.leverage, sizing_mode=payload.sizing_mode, sizing_value=sizing_value,
                funding=funding, fee_multiplier=fee_multiplier,
            )
        else:
            result = run_backtest(
                candles, resolution, strategy, params, spec,
                initial_capital=payload.initial_capital, contracts=payload.contracts, slippage_bps=payload.slippage_bps,
                leverage=payload.leverage, sizing_mode=payload.sizing_mode, sizing_value=sizing_value,
                funding=funding, fee_multiplier=fee_multiplier,
            )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    duplicate = _recent_identical_run(db, active_session.user_id, strategy.id, symbol, resolution, params, payload.days, result["assumptions"], now)
    if duplicate is not None:        # a double click or a retry: the identical run from the last 60 seconds is returned, no second row
        return {**_run_json(duplicate, full=True), "deduplicated": True}
    row = CryptoBacktestRun(**base, status="completed", assumptions=result["assumptions"], metrics=result["metrics"],
                            trades=result["trades"], equity=result["equity"])
    db.add(row)
    db.commit()
    db.refresh(row)
    return _run_json(row, full=True)


@router.get("/backtests")
def list_backtests(
    limit: int = Query(default=30, ge=1, le=100),
    active_session: UserSession = Depends(require_verified_session),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(CryptoBacktestRun).where(CryptoBacktestRun.user_id == active_session.user_id)
        .order_by(CryptoBacktestRun.created_at.desc()).limit(limit)
    ).all()
    return [_run_json(row, full=False) for row in rows]


@router.delete("/backtests/{run_id}", status_code=204)
def delete_backtest(
    run_id: UUID,
    active_session: UserSession = Depends(require_verified_session),
    _: UserSession = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Response:
    """Delete one of the caller's stored (hypothetical) backtest runs. Owner-scoped; nothing else is touched."""
    row = db.scalar(select(CryptoBacktestRun).where(CryptoBacktestRun.id == run_id, CryptoBacktestRun.user_id == active_session.user_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Backtest not found.")
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.get("/backtests/{run_id}")
def get_backtest(
    run_id: UUID,
    active_session: UserSession = Depends(require_verified_session),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = db.scalar(select(CryptoBacktestRun).where(
        CryptoBacktestRun.id == run_id, CryptoBacktestRun.user_id == active_session.user_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Backtest not found.")
    return _run_json(row, full=True)


# ───────────────────────── paper forward tests (5 EMA alert candle) ─────────────────────────
class ForwardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(min_length=2, max_length=32)
    resolution: Literal["5m", "15m", "30m", "1h", "4h"] = "15m"
    name: str | None = Field(default=None, max_length=80)
    # A Crypto Lab rule strategy instead of the 5 EMA rule (paper only; it can never run live):
    strategy_id: str | None = Field(default=None, max_length=32)
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    sizing_mode: Literal["contracts", "notional_usd", "risk_pct", "margin_pct"] = "contracts"
    sizing_value: Decimal | None = Field(default=None, gt=0, le=Decimal("100000000"))
    leverage: Decimal | None = Field(default=None, ge=1, le=1000)
    initial_capital: Decimal = Field(default=Decimal("1000"), ge=Decimal("1"), le=Decimal("10000000"))
    ema: int = Field(default=5, ge=2, le=50)
    rr: Decimal = Field(default=Decimal(3), ge=Decimal(1), le=Decimal(6))
    direction: Literal[-1, 0, 1] = -1
    stop_buffer_pct: Decimal = Field(default=Decimal(0), ge=Decimal(0), le=Decimal(2))
    contracts: int = Field(default=1, ge=1, le=1000)
    slippage_bps: Decimal = Field(default=Decimal(5), ge=Decimal(0), le=Decimal(100))


def _forward_json(ft: CryptoForwardTest, *, full: bool) -> dict[str, Any]:
    snap = ft.snapshot or {}
    out: dict[str, Any] = {
        "id": str(ft.id), "name": ft.name, "symbol": ft.symbol, "resolution": ft.resolution, "status": ft.status, "contracts": ft.contracts, "execute_live": ft.execute_live,
        "params": ft.params, "slippage_bps": str(ft.slippage_bps), "start_time": ft.start_time.isoformat(), "last_run_at": ft.last_run_at.isoformat() if ft.last_run_at else None,
        "last_error": ft.last_error, "paper_only": True, "label": crypto_forward.LABEL, "summary": snap.get("summary"), "open_positions": snap.get("open_positions", []),
    }
    if full:
        out.update(trades=snap.get("trades", []), assumptions=snap.get("assumptions"), last_candle_close=snap.get("last_candle_close"), bars=snap.get("bars"))
    return out


def _owned_forward(db: Session, user_id: Any, ft_id: UUID) -> CryptoForwardTest:
    row = db.scalar(select(CryptoForwardTest).where(CryptoForwardTest.id == ft_id, CryptoForwardTest.user_id == user_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Forward test not found.")
    return row


@router.get("/forward-tests")
def list_forward_tests(active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.scalars(select(CryptoForwardTest).where(CryptoForwardTest.user_id == active_session.user_id).order_by(CryptoForwardTest.created_at.desc())).all()
    return {"tests": [_forward_json(r, full=False) for r in rows], "disclaimer": DISCLAIMER}


@router.post("/forward-tests", status_code=201)
def create_forward_test(
    body: ForwardCreate, active_session: UserSession = Depends(require_verified_session), _: UserSession = Depends(require_csrf), db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Register a paper test that starts now. It never places an order; it replays completed public candles."""
    symbol = body.symbol.upper()
    try:
        crypto_forward.fetch_spec(symbol)                 # a known USD perpetual with published fees, or refuse
    except CandleDataError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    except Exception:
        raise HTTPException(status_code=502, detail="Delta public contract service is unreachable.") from None
    now = datetime.now(timezone.utc)
    if body.strategy_id is not None:
        rule = RULE_STRATEGIES.get(body.strategy_id)
        if rule is None:
            raise HTTPException(status_code=422, detail="Paper tests take the 5 EMA rule or one of the Crypto Lab rule strategies.")
        if body.resolution not in crypto_forward.RULE_RESOLUTIONS:
            raise HTTPException(status_code=422, detail=f"Rule strategy paper tests run on {', '.join(crypto_forward.RULE_RESOLUTIONS)} candles.")
        if body.sizing_mode != "contracts" and body.sizing_value is None:
            raise HTTPException(status_code=422, detail="This position size needs a value.")
        try:
            resolved = resolve_params(rule, body.strategy_params)
        except ParamError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        short = rule.name.split(" (")[0].replace(" proxy", "")
        row = CryptoForwardTest(
            user_id=active_session.user_id, name=(body.name or f"{short} {symbol} {body.resolution}").strip()[:80], symbol=symbol, resolution=body.resolution,
            params={"strategy": rule.id, "strategy_name": rule.name, "strategy_params": {k: v if isinstance(v, (bool, int)) else str(v) for k, v in resolved.items()},
                    "sizing_mode": body.sizing_mode, "sizing_value": str(body.sizing_value) if body.sizing_value is not None else None,
                    "leverage": str(body.leverage) if body.leverage is not None else None, "initial_capital": str(body.initial_capital)},
            contracts=body.contracts, slippage_bps=body.slippage_bps, start_time=now, status="active", created_at=now, updated_at=now,
        )
        db.add(row)
        db.commit()
        crypto_forward.run_once(db, row, now)
        return _forward_json(row, full=True)
    if body.resolution not in crypto_forward.RESOLUTIONS:
        raise HTTPException(status_code=422, detail=f"The 5 EMA paper test runs on {', '.join(crypto_forward.RESOLUTIONS)} candles.")
    row = CryptoForwardTest(
        user_id=active_session.user_id, name=(body.name or f"5 EMA {symbol} {body.resolution}").strip(), symbol=symbol, resolution=body.resolution,
        params={"ema": body.ema, "rr": str(body.rr), "direction": body.direction, "stop_buffer_pct": str(body.stop_buffer_pct)},
        contracts=body.contracts, slippage_bps=body.slippage_bps, start_time=now, status="active", created_at=now, updated_at=now,
    )
    db.add(row)
    db.commit()
    crypto_forward.run_once(db, row, now)
    return _forward_json(row, full=True)


@router.get("/forward-tests/{ft_id}")
def get_forward_test(ft_id: UUID, active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _forward_json(_owned_forward(db, active_session.user_id, ft_id), full=True)


@router.post("/forward-tests/{ft_id}/refresh")
def refresh_forward_test(
    ft_id: UUID, active_session: UserSession = Depends(require_verified_session), _: UserSession = Depends(require_csrf), db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = _owned_forward(db, active_session.user_id, ft_id)
    crypto_forward.run_once(db, row)
    return _forward_json(row, full=True)


@router.post("/forward-tests/{ft_id}/{action}")
def set_forward_status(
    ft_id: UUID, action: Literal["pause", "resume"], active_session: UserSession = Depends(require_verified_session),
    _: UserSession = Depends(require_csrf), db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = _owned_forward(db, active_session.user_id, ft_id)
    row.status = "paused" if action == "pause" else "active"
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return _forward_json(row, full=False)


@router.delete("/forward-tests/{ft_id}", status_code=204)
def delete_forward_test(
    ft_id: UUID, active_session: UserSession = Depends(require_verified_session), _: UserSession = Depends(require_csrf), db: Session = Depends(get_db),
) -> Response:
    db.delete(_owned_forward(db, active_session.user_id, ft_id))
    db.commit()
    return Response(status_code=204)


# ───────────────────────── public feed on/off (saves hosting cost) ─────────────────────────

class FeedSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def _feed_view() -> dict[str, Any]:
    status = delta_research_manager.status()
    return {"available": bool(settings.delta_research_enabled and settings.delta_research_db_path), "wanted": feed_wanted() is not False, "state": status.get("state"),
            "connected": status.get("connected"), "last_event_at": status.get("last_event_at")}


@router.get("/feed")
def feed_state(response: Response, _: UserSession = Depends(require_verified_session)) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return _feed_view()


@router.put("/feed")
def feed_switch(body: FeedSwitch, response: Response, _: UserSession = Depends(require_verified_session), __: UserSession = Depends(require_csrf)) -> dict[str, Any]:
    """Pause or resume the public Delta feed (saves CPU and network on the host). The choice survives restarts; stored data stays readable."""
    response.headers["Cache-Control"] = "no-store"
    set_feed_wanted(body.enabled)
    return _feed_view() | {"note": "Applies within about ten seconds."}


_lab_cache: dict[str, Any] = {"at": None, "data": None}


@router.get("/r3-paper")
def r3_paper_status(active_session: UserSession = Depends(require_verified_session)) -> dict[str, Any]:
    """The frozen R3 paper test that runs on the separate lab machine. Read over Fly's private network; if the lab can't be reached the last copy
    is returned marked stale, with the reason. Paper only: hypothetical trades, never real P&L."""
    import httpx
    now = datetime.now(timezone.utc)
    try:
        with httpx.Client(timeout=4.0) as client:
            reply = client.get(settings.delta_lab_status_url)
        reply.raise_for_status()
        data = reply.json()
        _lab_cache.update(at=now, data=data)
        return {**data, "stale": False, "error": None, "fetched_at": now.isoformat()}
    except (httpx.HTTPError, ValueError) as error:
        last = _lab_cache["data"]
        reason = f"the lab machine could not be reached ({type(error).__name__})"
        if last is None:
            return {"stale": True, "error": reason, "fetched_at": None}
        return {**last, "stale": True, "error": reason, "fetched_at": _lab_cache["at"].isoformat()}


@router.get("/five-ema-frozen")
def five_ema_frozen_view(active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The frozen 5 EMA short paper test: summaries and the latest signals. Read only; hypothetical."""
    from app.crypto_delta import five_ema_frozen as frozen
    from app.models.five_ema_paper import FiveEmaFrozenSignal

    rows = list(db.scalars(select(FiveEmaFrozenSignal).where(FiveEmaFrozenSignal.user_id == active_session.user_id).order_by(FiveEmaFrozenSignal.signal_time.desc())))
    text = lambda v: None if v is None else format(v.normalize(), "f")
    latest = [{"variant": r.variant, "signal_time": r.signal_time.isoformat(), "status": r.status, "entry_level": text(r.entry_level), "fill": text(r.fill_price), "stop": text(r.stop_price),
               "target": text(r.target_price), "exit_reason": r.exit_reason, "gross_bps": text(r.gross_bps), "net_bps_1": text(r.net_bps_1), "r": text(r.r_multiple)} for r in rows[:20]]
    return {"label": frozen.LABEL, "code_hash": frozen.code_hash(), "frozen_on": frozen.FROZEN_ON, "symbol": frozen.SYMBOL, "resolution": "5m", "paper_only": True,
            "min_trades": frozen.MIN_TRADES, "review_at": frozen.REVIEW_AT, "rule": frozen.RULE,
            "variants": [{"variant": f"{rr}R"} | frozen.summarise([r for r in rows if r.variant == f"{rr}R"]) for rr in frozen.TARGETS], "latest": latest,
            "disclaimer": "Hypothetical paper results. Decision support, not investment advice. This test cannot send an order."}


@router.get("/failed-breakout-paper")
def failed_breakout_view(active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The frozen failed-breakout short paper test. Read only; hypothetical."""
    from app.crypto_delta import failed_breakout_paper as paper
    from app.models.crypto_paper import CryptoPaperSignal

    mine = select(CryptoPaperSignal).where(CryptoPaperSignal.user_id == active_session.user_id, CryptoPaperSignal.strategy == paper.STRATEGY)
    rows = list(db.scalars(mine.order_by(CryptoPaperSignal.signal_time.desc())))
    text = lambda v: None if v is None else format(v.normalize(), "f")
    latest = [{"symbol": r.symbol, "signal_time": r.signal_time.isoformat(), "status": r.status, "fill": text(r.fill_price), "stop": text(r.stop_price), "target": text(r.target_price),
               "exit_reason": r.exit_reason, "gross_bps": text(r.gross_bps), "net_bps": text(r.net_bps)} for r in [x for x in rows if x.status in ("open", "closed")][:20]]
    return {"label": paper.LABEL, "code_hash": paper.code_hash(), "frozen_on": paper.FROZEN_ON, "starts": paper.START.isoformat(), "paper_only": True, "min_trades": paper.MIN_TRADES,
            "review_at": paper.REVIEW_AT, "rule": paper.RULE, "summary": paper.summarise(rows), "latest": latest,
            "disclaimer": "Hypothetical paper results. Decision support, not investment advice. This test cannot send an order."}


@router.get("/epes-paper")
def epes_view(active_session: UserSession = Depends(require_verified_session), db: Session = Depends(get_db)) -> dict[str, Any]:
    """EPES version A on paper. Read only; hypothetical; no research verdict yet."""
    from app.crypto_delta import epes_paper as paper
    from app.models.crypto_paper import CryptoPaperSignal

    rows = list(db.scalars(select(CryptoPaperSignal).where(CryptoPaperSignal.user_id == active_session.user_id, CryptoPaperSignal.strategy.startswith(paper.PREFIX))))
    return {"label": paper.LABEL, "code_hash": paper.code_hash(), "frozen_on": paper.FROZEN_ON, "starts": paper.START.isoformat(), "paper_only": True, "rule": paper.RULE,
            "summary": paper.summarise(rows), "disclaimer": "Hypothetical paper results. Decision support, not investment advice. This test cannot send an order."}
