"""Backtest API endpoints."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.dependencies import SessionDep, SettingsDep
from app.backtesting.engine import BacktestEngine
from app.domain.candles import Timeframe
from app.market.repository import CandleRepository
from app.storage.models import BacktestRunModel
from app.strategies.ema_cross import EmaCrossStrategy

router = APIRouter()


class BacktestRequest(BaseModel):
    symbol: str = "BTCUSDT"
    interval: str = "1h"
    limit: int = Field(default=500, ge=50, le=2000)
    fast: int = Field(default=9, ge=2)
    slow: int = Field(default=21, ge=3)
    initial_capital: Decimal = Field(default=Decimal("10000"))
    position_pct: Decimal = Field(default=Decimal("0.10"))


@router.post("/run")
async def run_backtest(
    body: BacktestRequest,
    session: SessionDep,
    settings: SettingsDep,
) -> dict[str, object]:
    try:
        tf = Timeframe.from_str(body.interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if body.fast >= body.slow:
        raise HTTPException(status_code=400, detail="fast must be < slow")

    repo = CandleRepository(session)
    candles = await repo.get_candles(body.symbol, tf, limit=body.limit)
    if len(candles) < body.slow + 5:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Not enough candles ({len(candles)}). "
                "Collect via POST /api/market/collect first."
            ),
        )

    from pathlib import Path

    strategy = EmaCrossStrategy(fast_period=body.fast, slow_period=body.slow)
    engine = BacktestEngine(
        strategy=strategy,
        initial_capital=body.initial_capital,
        position_pct=body.position_pct,
        settings=settings,
    )
    output_dir = Path("data/output")
    result = engine.run(candles, export_dir=output_dir)

    session.add(
        BacktestRunModel(
            run_id=result.run_id,
            symbol=result.symbol,
            interval=body.interval,
            strategy=result.strategy,
            params=result.params,
            metrics=result.metrics,
        )
    )

    payload = result.to_dict()
    if len(payload["equity_curve"]) > 200:
        step = max(len(payload["equity_curve"]) // 200, 1)
        payload["equity_curve"] = payload["equity_curve"][::step]
    # Keep API payload lighter
    payload.pop("operations", None)
    return payload


@router.get("/latest")
async def latest_backtest(session: SessionDep) -> dict[str, object]:
    """Return the most recent backtest run, if any."""
    result = await session.execute(
        select(BacktestRunModel).order_by(BacktestRunModel.created_at.desc()).limit(1)
    )
    row = result.scalar_one_or_none()
    if row is None:
        return {"run": None, "message": "No backtests yet"}
    return {
        "run": {
            "run_id": row.run_id,
            "symbol": row.symbol,
            "interval": row.interval,
            "strategy": row.strategy,
            "params": row.params,
            "metrics": row.metrics,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
    }


@router.get("/history")
async def backtest_history(
    session: SessionDep,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, object]:
    result = await session.execute(
        select(BacktestRunModel).order_by(BacktestRunModel.created_at.desc()).limit(limit)
    )
    rows = result.scalars().all()
    return {
        "count": len(rows),
        "runs": [
            {
                "run_id": r.run_id,
                "symbol": r.symbol,
                "interval": r.interval,
                "strategy": r.strategy,
                "params": r.params,
                "metrics": r.metrics,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }
