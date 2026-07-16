"""Market data endpoints — public Spot only."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.dependencies import ExchangeDep, SessionDep, SettingsDep
from app.domain.candles import Timeframe
from app.market.collector import CandleCollector
from app.market.indicators import add_ema_columns, compute_ema
from app.market.repository import CandleRepository

router = APIRouter()

# In-process cache for heavy public endpoints (exchangeInfo / full tickers)
_symbols_cache: dict[str, Any] = {"ts": 0.0, "data": []}
_tickers_cache: dict[str, Any] = {"ts": 0.0, "data": {}}
_SYMBOLS_TTL_SEC = 300.0  # 5 min
_TICKERS_TTL_SEC = 2.0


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


@router.get("/symbols")
async def list_symbols(
    exchange: ExchangeDep,
    quote: str = Query(
        default="ALL",
        description="Filter by quote asset: ALL, USDT, BRL, FDUSD, USDC, BTC, …",
    ),
    search: str = Query(default="", description="Filter by base or full symbol"),
    trading_only: bool = Query(default=True),
) -> dict[str, object]:
    """All Spot pairs from Binance exchangeInfo (USDT, BRL, FDUSD, …)."""
    now = time.monotonic()
    if not _symbols_cache["data"] or (now - float(_symbols_cache["ts"])) > _SYMBOLS_TTL_SEC:
        try:
            _symbols_cache["data"] = await exchange.get_spot_symbols(
                trading_only=trading_only
            )
            _symbols_cache["ts"] = now
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=f"exchangeInfo failed: {exc}"
            ) from exc

    symbols: list[dict[str, str]] = list(_symbols_cache["data"])
    quote_u = (quote or "ALL").upper().strip()
    search_u = (search or "").upper().strip()

    if quote_u and quote_u != "ALL":
        symbols = [s for s in symbols if s.get("quote") == quote_u]
    if search_u:
        symbols = [
            s
            for s in symbols
            if search_u in s.get("symbol", "")
            or search_u in s.get("base", "")
            or search_u in s.get("quote", "")
        ]

    quotes = sorted({s.get("quote", "") for s in _symbols_cache["data"] if s.get("quote")})
    return {
        "count": len(symbols),
        "total_spot": len(_symbols_cache["data"]),
        "quote_filter": quote_u,
        "search": search_u,
        "quotes": quotes,
        "symbols": symbols,
        "source": "binance_exchangeInfo",
        "cached_seconds": round(now - float(_symbols_cache["ts"]), 2),
    }


@router.get("/tickers")
async def list_tickers(
    exchange: ExchangeDep,
    quote: str = Query(default="ALL"),
    search: str = Query(default=""),
    limit: int = Query(default=500, ge=1, le=5000),
) -> dict[str, object]:
    """Last prices for Spot pairs (merged with base/quote from exchangeInfo)."""
    now = time.monotonic()
    if not _tickers_cache["data"] or (now - float(_tickers_cache["ts"])) > _TICKERS_TTL_SEC:
        try:
            prices = await exchange.get_all_ticker_prices()
            _tickers_cache["data"] = {k: str(v) for k, v in prices.items()}
            _tickers_cache["ts"] = now
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=f"ticker/price failed: {exc}"
            ) from exc

    # Ensure symbol meta is available
    if not _symbols_cache["data"] or (now - float(_symbols_cache["ts"])) > _SYMBOLS_TTL_SEC:
        try:
            _symbols_cache["data"] = await exchange.get_spot_symbols(trading_only=True)
            _symbols_cache["ts"] = now
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=f"exchangeInfo failed: {exc}"
            ) from exc

    quote_u = (quote or "ALL").upper().strip()
    search_u = (search or "").upper().strip()
    prices_map: dict[str, str] = _tickers_cache["data"]
    rows: list[dict[str, str]] = []

    for meta in _symbols_cache["data"]:
        sym = meta.get("symbol", "")
        if quote_u != "ALL" and meta.get("quote") != quote_u:
            continue
        if search_u and not (
            search_u in sym
            or search_u in meta.get("base", "")
            or search_u in meta.get("quote", "")
        ):
            continue
        price = prices_map.get(sym)
        if price is None:
            continue
        rows.append(
            {
                "symbol": sym,
                "base": meta.get("base", ""),
                "quote": meta.get("quote", ""),
                "price": price,
            }
        )

    # Popular bases first so BTC/ETH appear at top of each quote (not 0GUSDT…)
    base_rank = {
        "BTC": 0,
        "ETH": 1,
        "BNB": 2,
        "SOL": 3,
        "XRP": 4,
        "DOGE": 5,
        "ADA": 6,
        "AVAX": 7,
        "LINK": 8,
        "DOT": 9,
        "MATIC": 10,
        "POL": 10,
        "LTC": 11,
        "TRX": 12,
        "SHIB": 13,
        "PEPE": 14,
        "TON": 15,
        "SUI": 16,
        "NEAR": 17,
        "UNI": 18,
        "ATOM": 19,
    }
    quote_rank = {
        "USDT": 0,
        "BRL": 1,
        "FDUSD": 2,
        "USDC": 3,
        "USD": 4,
        "BTC": 5,
        "ETH": 6,
        "BNB": 7,
    }
    rows.sort(
        key=lambda r: (
            quote_rank.get(r["quote"], 50),
            base_rank.get(r["base"], 100),
            r["symbol"],
        )
    )
    truncated = rows[:limit]
    return {
        "count": len(truncated),
        "matched": len(rows),
        "quote_filter": quote_u,
        "search": search_u,
        "tickers": truncated,
        "source": "binance_ticker_price",
    }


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
        "source": "db",
    }


@router.get("/candles/{symbol}/live")
async def get_live_candles(
    symbol: str,
    exchange: ExchangeDep,
    interval: str = Query(default="1h"),
    limit: int = Query(default=300, ge=10, le=1000),
) -> dict[str, object]:
    """Fetch OHLCV klines directly from Binance public API (no auth).

    Used by the dashboard for ~1s chart refresh. Does not require prior collect.
    """
    try:
        tf = Timeframe.from_str(interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        candles = await exchange.get_klines(symbol, tf, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Binance klines error: {exc}") from exc

    candles = sorted(candles, key=lambda c: c.open_time)
    return {
        "symbol": symbol.upper(),
        "interval": tf.value,
        "count": len(candles),
        "candles": [c.to_dict() for c in candles],
        "source": "binance_live",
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
