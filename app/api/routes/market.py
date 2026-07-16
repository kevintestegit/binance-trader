"""Market data endpoints — public Spot only."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.dependencies import ExchangeDep, SessionDep, SettingsDep
from app.domain.candles import Timeframe
from app.market.collector import CandleCollector
from app.market.indicators import add_ema_columns, compute_ema
from app.market.repository import CandleRepository

router = APIRouter()


class CollectRequest(BaseModel):
    symbol: str = "BTCUSDT"
    interval: str = "1h"
    limit: int = Field(default=500, ge=1, le=1000)


@router.get("/status")
async def market_status(
    settings: SettingsDep,
    exchange: ExchangeDep,
) -> dict[str, object]:
    """Connectivity check against Binance public API."""
    try:
        ok = await exchange.ping()
        server_time = await exchange.get_server_time() if ok else None
        return {
            "status": "ok" if ok else "error",
            "binance_reachable": ok,
            "server_time_ms": server_time,
            "base_url": settings.binance_base_url,
            "note": "Public endpoints only — no trading API keys",
        }
    except Exception as exc:
        return {
            "status": "error",
            "binance_reachable": False,
            "error": str(exc),
            "base_url": settings.binance_base_url,
        }


@router.get("/price/{symbol}")
async def get_price(symbol: str, exchange: ExchangeDep) -> dict[str, str]:
    try:
        price = await exchange.get_ticker_price(symbol)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance error: {exc}") from exc
    return {"symbol": symbol.upper(), "price": str(price)}


@router.get("/candles/{symbol}")
async def get_candles(
    symbol: str,
    session: SessionDep,
    interval: str = Query(default="1h"),
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict[str, object]:
    try:
        tf = Timeframe.from_str(interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    repo = CandleRepository(session)
    candles = await repo.get_candles(symbol, tf, limit=limit)
    return {
        "symbol": symbol.upper(),
        "interval": tf.value,
        "count": len(candles),
        "candles": [c.to_dict() for c in candles],
    }


@router.post("/collect")
async def collect_candles(
    body: CollectRequest,
    session: SessionDep,
    exchange: ExchangeDep,
) -> dict[str, object]:
    """Collect public klines and persist to SQLite/PostgreSQL."""
    try:
        tf = Timeframe.from_str(body.interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    repo = CandleRepository(session)
    collector = CandleCollector(exchange, repo)
    try:
        candles = await collector.collect(body.symbol, tf, limit=body.limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Collect failed: {exc}") from exc

    return {
        "symbol": body.symbol.upper(),
        "interval": tf.value,
        "collected": len(candles),
        "latest": candles[-1].to_dict() if candles else None,
    }


@router.get("/indicators/{symbol}")
async def get_indicators(
    symbol: str,
    session: SessionDep,
    settings: SettingsDep,
    interval: str = Query(default="1h"),
    limit: int = Query(default=100, ge=10, le=1000),
    fast: int | None = None,
    slow: int | None = None,
) -> dict[str, object]:
    try:
        tf = Timeframe.from_str(interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    fast_p = fast or settings.bot_ema_fast
    slow_p = slow or settings.bot_ema_slow
    repo = CandleRepository(session)
    candles = await repo.get_candles(symbol, tf, limit=limit)
    if not candles:
        raise HTTPException(status_code=404, detail="No candles — collect first")

    ema_fast = compute_ema(candles, fast_p)
    ema_slow = compute_ema(candles, slow_p)
    series = add_ema_columns(candles, fast_p, slow_p)

    return {
        "symbol": symbol.upper(),
        "interval": tf.value,
        "fast_period": fast_p,
        "slow_period": slow_p,
        "latest": {
            "close": str(candles[-1].close),
            "ema_fast": str(ema_fast[-1]) if ema_fast[-1] is not None else None,
            "ema_slow": str(ema_slow[-1]) if ema_slow[-1] is not None else None,
        },
        "series_tail": series[-20:],
    }
