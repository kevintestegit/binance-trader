"""EMA crossover strategy — pure signal generator.

No I/O, no broker, no risk, no settings access. Uses only the candles passed in.
"""

from __future__ import annotations

from typing import Any, Sequence

from app.domain.candles import Candle
from app.domain.signals import Signal, SignalAction, SignalStrength
from app.market.indicators import ema_series
from app.strategies.base import Strategy


class EmaCrossStrategy(Strategy):
    """Classic EMA fast/slow crossover on **closed** candles only.

    Rules
    -----
    - **BUY** when EMA_fast prev ≤ EMA_slow prev **and** EMA_fast now > EMA_slow now
    - **SELL** when EMA_fast prev ≥ EMA_slow prev **and** EMA_fast now < EMA_slow now
    - otherwise **HOLD**

    Default periods 9 / 21 → name ``ema_cross_9_21``.
    """

    def __init__(self, fast_period: int = 9, slow_period: int = 21) -> None:
        if fast_period < 1 or slow_period < 1:
            raise ValueError("EMA periods must be >= 1")
        if fast_period >= slow_period:
            raise ValueError("fast_period must be < slow_period")
        self.fast_period = fast_period
        self.slow_period = slow_period

    @property
    def name(self) -> str:
        return f"ema_cross_{self.fast_period}_{self.slow_period}"

    @property
    def min_bars(self) -> int:
        # Need seed SMA for slow EMA + one extra bar to detect a cross
        return self.slow_period + 1

    def params(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "fast_period": self.fast_period,
            "slow_period": self.slow_period,
        }

    def generate(self, candles: Sequence[Candle]) -> Signal | None:
        """Return a signal or ``None`` if data is insufficient.

        Unclosed candles are ignored. Input list is not mutated.
        """
        closed = [c for c in candles if c.is_closed]
        if len(closed) < self.min_bars:
            return None

        fast = ema_series(closed, self.fast_period)
        slow = ema_series(closed, self.slow_period)

        prev_fast, prev_slow = fast[-2], slow[-2]
        curr_fast, curr_slow = fast[-1], slow[-1]
        if (
            prev_fast is None
            or prev_slow is None
            or curr_fast is None
            or curr_slow is None
        ):
            return None

        last = closed[-1]
        meta = {
            "ema_fast": str(curr_fast),
            "ema_slow": str(curr_slow),
            "prev_ema_fast": str(prev_fast),
            "prev_ema_slow": str(prev_slow),
            "closed_bars": len(closed),
        }

        # Bullish cross
        if prev_fast <= prev_slow and curr_fast > curr_slow:
            return Signal(
                symbol=last.symbol,
                action=SignalAction.BUY,
                strength=SignalStrength.MODERATE,
                price=last.close,
                strategy=self.name,
                reason=(
                    f"EMA{self.fast_period} crossed above EMA{self.slow_period}"
                ),
                metadata=meta,
            )

        # Bearish cross
        if prev_fast >= prev_slow and curr_fast < curr_slow:
            return Signal(
                symbol=last.symbol,
                action=SignalAction.SELL,
                strength=SignalStrength.MODERATE,
                price=last.close,
                strategy=self.name,
                reason=(
                    f"EMA{self.fast_period} crossed below EMA{self.slow_period}"
                ),
                metadata=meta,
            )

        if curr_fast > curr_slow:
            reason = "Uptrend — no new cross"
        else:
            reason = "Downtrend — no new cross"

        return Signal(
            symbol=last.symbol,
            action=SignalAction.HOLD,
            strength=SignalStrength.WEAK,
            price=last.close,
            strategy=self.name,
            reason=reason,
            metadata=meta,
        )
