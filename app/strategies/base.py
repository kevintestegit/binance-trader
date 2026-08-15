"""Strategy interface — pure signal generation only.

Strategies must never access brokers, risk, settings, databases, or network.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

from app.domain.candles import Candle
from app.domain.signals import Signal


class Strategy(ABC):
    """Abstract pure strategy.

    Implementations receive candle history and return a :class:`Signal`
    (or ``None`` when not enough data). No side effects allowed.
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Stable strategy identifier (e.g. ``ema_cross_9_21``)."""

    @abstractmethod
    def generate(self, candles: Sequence[Candle]) -> Signal | None:
        """Generate the latest signal from candles (oldest → newest).

        Returns
        -------
        Signal | None
            ``None`` when there is insufficient data for a decision.
        """

    def generate_signal(self, candles: Sequence[Candle]) -> Signal | None:
        """Alias for :meth:`generate` (legacy call sites / backtest engine)."""
        return self.generate(candles)

    def generate_signals_series(self, candles: Sequence[Candle]) -> list[Signal]:
        """Generate a signal for each bar after warm-up (skips ``None``)."""
        signals: list[Signal] = []
        for i in range(1, len(candles) + 1):
            window = list(candles[:i])
            sig = self.generate(window)
            if sig is not None:
                signals.append(sig)
        return signals

    @property
    def min_bars(self) -> int:
        """Minimum closed bars required before a non-None signal."""
        return 2

    def params(self) -> dict[str, Any]:
        return {"name": self.name}
