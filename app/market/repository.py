"""Candle persistence repository (SQLite + PostgreSQL compatible)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.candles import Candle, Timeframe
from app.storage.models import CandleModel


class CandleRepository:
    """CRUD helpers for candle bars."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert_many(self, candles: list[Candle]) -> int:
        """Insert candles, skipping duplicates on (symbol, interval, open_time)."""
        if not candles:
            return 0

        inserted = 0
        for candle in candles:
            existing = await self._session.execute(
                select(CandleModel.id).where(
                    CandleModel.symbol == candle.symbol,
                    CandleModel.interval == candle.interval.value,
                    CandleModel.open_time == candle.open_time,
                )
            )
            if existing.scalar_one_or_none() is not None:
                continue

            self._session.add(
                CandleModel(
                    symbol=candle.symbol,
                    interval=candle.interval.value,
                    open_time=candle.open_time,
                    close_time=candle.close_time,
                    open=candle.open,
                    high=candle.high,
                    low=candle.low,
                    close=candle.close,
                    volume=candle.volume,
                    quote_volume=candle.quote_volume,
                    trades=candle.trades,
                    is_closed=getattr(candle, "is_closed", True),
                )
            )
            inserted += 1

        await self._session.flush()
        return inserted

    async def get_candles(
        self,
        symbol: str,
        interval: Timeframe | str,
        limit: int = 500,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Candle]:
        interval_str = interval.value if isinstance(interval, Timeframe) else interval
        q = select(CandleModel).where(
            CandleModel.symbol == symbol.upper(),
            CandleModel.interval == interval_str,
        )
        if start is not None:
            q = q.where(CandleModel.open_time >= start)
        if end is not None:
            q = q.where(CandleModel.open_time <= end)

        q = q.order_by(CandleModel.open_time.desc()).limit(limit)
        result = await self._session.execute(q)
        rows = list(reversed(result.scalars().all()))
        return [self._to_domain(r) for r in rows]

    async def count(self, symbol: str, interval: str) -> int:
        from sqlalchemy import func

        result = await self._session.execute(
            select(func.count())
            .select_from(CandleModel)
            .where(
                CandleModel.symbol == symbol.upper(),
                CandleModel.interval == interval,
            )
        )
        return int(result.scalar_one())

    @staticmethod
    def _to_domain(row: CandleModel) -> Candle:
        return Candle(
            symbol=row.symbol,
            interval=Timeframe.from_str(row.interval),
            open_time=row.open_time,
            close_time=row.close_time,
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            volume=row.volume,
            quote_volume=row.quote_volume,
            trades=row.trades,
            is_closed=bool(getattr(row, "is_closed", True)),
        )
