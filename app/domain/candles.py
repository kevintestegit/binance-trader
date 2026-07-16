"""Candle (OHLCV) domain models.

All price and volume fields use :class:`~decimal.Decimal` — never ``float``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Sequence


class Timeframe(str, Enum):
    """Supported Binance Spot kline intervals."""

    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"

    @classmethod
    def from_str(cls, value: str) -> Timeframe:
        for member in cls:
            if member.value == value:
                return member
        raise ValueError(f"Unsupported timeframe: {value!r}")


def _as_decimal(value: object) -> Decimal:
    """Convert exchange strings / numbers to Decimal without float."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        raise TypeError("float is not allowed for candle prices; pass str or Decimal")
    return Decimal(str(value))


@dataclass(frozen=True, slots=True)
class Candle:
    """Immutable OHLCV bar for Binance Spot.

    Invariants (validated on construction):
    - ``high >= low``
    - open/high/low/close/volume/quote_volume are non-negative
    - open_time and close_time are timezone-aware (UTC if naive)
    """

    symbol: str
    interval: Timeframe
    open_time: datetime
    close_time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    quote_volume: Decimal
    trades: int
    is_closed: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.upper())

        # Timezone-aware UTC
        if self.open_time.tzinfo is None:
            object.__setattr__(
                self, "open_time", self.open_time.replace(tzinfo=timezone.utc)
            )
        if self.close_time.tzinfo is None:
            object.__setattr__(
                self, "close_time", self.close_time.replace(tzinfo=timezone.utc)
            )

        for name in ("open", "high", "low", "close", "volume", "quote_volume"):
            value = getattr(self, name)
            if not isinstance(value, Decimal):
                object.__setattr__(self, name, _as_decimal(value))
                value = getattr(self, name)
            if value < 0:
                raise ValueError(f"Candle.{name} must be non-negative, got {value}")

        if self.high < self.low:
            raise ValueError(
                f"Candle high ({self.high}) must be >= low ({self.low})"
            )
        if self.trades < 0:
            raise ValueError("Candle.trades must be non-negative")

    @classmethod
    def from_binance_kline(
        cls,
        symbol: str,
        interval: Timeframe | str,
        row: Sequence[Any],
        *,
        is_closed: bool = True,
    ) -> Candle:
        """Build a :class:`Candle` from a raw Binance kline array.

        Binance layout::

            [
              open_time_ms, open, high, low, close, volume,
              close_time_ms, quote_volume, trades, ...
            ]

        Price/volume strings are converted with ``Decimal(str(...))`` only.
        """
        if len(row) < 9:
            raise ValueError(f"Invalid Binance kline row (len={len(row)})")

        tf = interval if isinstance(interval, Timeframe) else Timeframe.from_str(interval)
        open_ms = int(row[0])
        close_ms = int(row[6])

        return cls(
            symbol=symbol.upper(),
            interval=tf,
            open_time=datetime.fromtimestamp(open_ms / 1000, tz=timezone.utc),
            close_time=datetime.fromtimestamp(close_ms / 1000, tz=timezone.utc),
            open=_as_decimal(row[1]),
            high=_as_decimal(row[2]),
            low=_as_decimal(row[3]),
            close=_as_decimal(row[4]),
            volume=_as_decimal(row[5]),
            quote_volume=_as_decimal(row[7]),
            trades=int(row[8]),
            is_closed=is_closed,
        )

    @property
    def is_bullish(self) -> bool:
        return self.close >= self.open

    def age_seconds(self, now: datetime | None = None) -> float:
        """Seconds elapsed since ``close_time`` (educational staleness check)."""
        ref = now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        return max(0.0, (ref - self.close_time).total_seconds())

    def to_dict(self) -> dict[str, str | int | bool]:
        return {
            "symbol": self.symbol,
            "interval": self.interval.value,
            "open_time": self.open_time.isoformat(),
            "close_time": self.close_time.isoformat(),
            "open": str(self.open),
            "high": str(self.high),
            "low": str(self.low),
            "close": str(self.close),
            "volume": str(self.volume),
            "quote_volume": str(self.quote_volume),
            "trades": self.trades,
            "is_closed": self.is_closed,
        }
