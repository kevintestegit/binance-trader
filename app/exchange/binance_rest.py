"""Binance Spot public REST client.

Only public endpoints are used. No API keys, no signed requests,
no order endpoints — by design.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx

from app.config.logging import get_logger
from app.domain.candles import Candle, Timeframe
from app.exchange.base import ExchangeClient

logger = get_logger(__name__)


class BinanceRestClient(ExchangeClient):
    """HTTP client for Binance Spot public market data only.

    Alias: :class:`BinancePublicClient` (same class — no signed trading).
    """

    def __init__(
        self,
        base_url: str = "https://api.binance.com",
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers={"User-Agent": "binance-trader-edu/0.1.0"},
        )

    async def ping(self) -> bool:
        response = await self._client.get("/api/v3/ping")
        response.raise_for_status()
        return response.status_code == 200

    async def get_server_time(self) -> int:
        response = await self._client.get("/api/v3/time")
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        return int(data["serverTime"])

    async def get_ticker_price(self, symbol: str) -> Decimal:
        response = await self._client.get(
            "/api/v3/ticker/price",
            params={"symbol": symbol.upper()},
        )
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        return Decimal(str(data["price"]))

    async def get_all_ticker_prices(self) -> dict[str, Decimal]:
        """Last price for every Spot symbol (one public request)."""
        response = await self._client.get("/api/v3/ticker/price")
        response.raise_for_status()
        rows: list[dict[str, Any]] = response.json()
        out: dict[str, Decimal] = {}
        for row in rows:
            sym = str(row.get("symbol") or "").upper()
            if not sym:
                continue
            out[sym] = Decimal(str(row["price"]))
        return out

    async def get_ticker_24hr(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """24h ticker stats. Pass symbol for one pair, or None for all."""
        params: dict[str, str] = {}
        if symbol:
            params["symbol"] = symbol.upper()
        response = await self._client.get("/api/v3/ticker/24hr", params=params or None)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            return [data]
        return list(data)

    async def get_spot_symbols(self, *, trading_only: bool = True) -> list[dict[str, str]]:
        """List Spot pairs from exchangeInfo (base/quote/status)."""
        response = await self._client.get("/api/v3/exchangeInfo")
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        symbols: list[dict[str, str]] = []
        for item in data.get("symbols") or []:
            if item.get("isSpotTradingAllowed") is False:
                continue
            status = str(item.get("status") or "")
            if trading_only and status != "TRADING":
                continue
            # Spot only — skip leverage tokens / non-spot if flagged
            permissions = item.get("permissions") or []
            if permissions and "SPOT" not in permissions:
                continue
            symbols.append(
                {
                    "symbol": str(item.get("symbol") or "").upper(),
                    "base": str(item.get("baseAsset") or "").upper(),
                    "quote": str(item.get("quoteAsset") or "").upper(),
                    "status": status,
                }
            )
        symbols.sort(key=lambda s: s["symbol"])
        return symbols

    async def get_klines(
        self,
        symbol: str,
        interval: Timeframe | str,
        limit: int = 500,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> list[Candle]:
        if isinstance(interval, Timeframe):
            interval_str = interval.value
            tf = interval
        else:
            interval_str = interval
            tf = Timeframe.from_str(interval)

        params: dict[str, Any] = {
            "symbol": symbol.upper(),
            "interval": interval_str,
            "limit": min(max(limit, 1), 1000),
        }
        if start_time_ms is not None:
            params["startTime"] = start_time_ms
        if end_time_ms is not None:
            params["endTime"] = end_time_ms

        response = await self._client.get("/api/v3/klines", params=params)
        response.raise_for_status()
        raw: list[list[Any]] = response.json()
        return [self._parse_kline(symbol.upper(), tf, row) for row in raw]

    @staticmethod
    def _parse_kline(symbol: str, interval: Timeframe, row: list[Any]) -> Candle:
        # Domain owns Decimal conversion via Candle.from_binance_kline
        return Candle.from_binance_kline(symbol, interval, row, is_closed=True)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


# Educational alias — public market data only, never authenticated trading
BinancePublicClient = BinanceRestClient
