"""Abstract exchange client for public market data."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal

from app.domain.candles import Candle, Timeframe


class ExchangeClient(ABC):
    """Public market-data interface. No order placement methods exist."""

    @abstractmethod
    async def get_server_time(self) -> int:
        """Return exchange server time in milliseconds."""

    @abstractmethod
    async def get_klines(
        self,
        symbol: str,
        interval: Timeframe | str,
        limit: int = 500,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> list[Candle]:
        """Fetch historical klines/candles."""

    @abstractmethod
    async def get_ticker_price(self, symbol: str) -> Decimal:
        """Fetch last traded price for a symbol."""

    @abstractmethod
    async def ping(self) -> bool:
        """Health check against the exchange API."""

    @abstractmethod
    async def close(self) -> None:
        """Close underlying HTTP resources."""
