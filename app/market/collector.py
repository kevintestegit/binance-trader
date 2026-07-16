"""Public market data collector — Binance Spot klines only.

Uses the public exchange client (no API keys, no trading endpoints).
Candles are converted via :meth:`Candle.from_binance_kline` at the client layer
and de-duplicated on persist by the repository.
"""

from __future__ import annotations

from app.config.logging import get_logger
from app.domain.candles import Candle, Timeframe
from app.exchange.base import ExchangeClient
from app.market.repository import CandleRepository

logger = get_logger(__name__)


class CandleCollector:
    """Fetch public candles and optionally persist them.

    Works for:
    - Manual scripts (``scripts/collect_candles.py``)
    - API (``POST /api/market/collect``)
    - Trading loop iterations
    """

    def __init__(
        self,
        exchange: ExchangeClient,
        repository: CandleRepository | None = None,
    ) -> None:
        self._exchange = exchange
        self._repository = repository

    async def fetch(
        self,
        symbol: str,
        interval: Timeframe | str,
        limit: int = 500,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> list[Candle]:
        """Download klines without writing to the database."""
        tf = interval if isinstance(interval, Timeframe) else Timeframe.from_str(interval)
        logger.info(
            "Fetching %s %s (limit=%s)",
            symbol.upper(),
            tf.value,
            limit,
        )
        candles = await self._exchange.get_klines(
            symbol=symbol,
            interval=tf,
            limit=limit,
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
        )
        # Ensure chronological order
        candles = sorted(candles, key=lambda c: c.open_time)
        logger.info("Fetched %s bars for %s", len(candles), symbol.upper())
        return candles

    async def collect(
        self,
        symbol: str,
        interval: Timeframe | str,
        limit: int = 500,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> list[Candle]:
        """Fetch klines and upsert into storage (when a repository is bound)."""
        candles = await self.fetch(
            symbol,
            interval,
            limit=limit,
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
        )
        if self._repository is not None:
            saved = await self._repository.upsert_many(candles)
            logger.info(
                "Upserted ~%s new rows (skipped duplicates)",
                saved,
            )
        return candles

    async def collect_and_return_stored(
        self,
        symbol: str,
        interval: Timeframe | str,
        limit: int = 500,
    ) -> list[Candle]:
        """Collect from exchange then return candles from repository."""
        await self.collect(symbol, interval, limit=limit)
        if self._repository is None:
            return await self.fetch(symbol, interval, limit=limit)
        return await self._repository.get_candles(symbol, interval, limit=limit)
