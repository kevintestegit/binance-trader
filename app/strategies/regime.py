"""Volatility regime filter — wraps any strategy, blocks trades in chop.

No I/O, no broker, no risk, no settings access. Uses only the candles passed in.

Logic
-----
1. Compute the current ``ATR%`` (ATR(``atr_period``) / close).
2. Rank it against ATR% of the last ``regime_lookback`` bars → percentile.
3. If percentile < ``atr_percentile`` → sideways/chop regime → **HOLD**
   (the base strategy's signals are suppressed).
4. Otherwise delegate to the base strategy unchanged.

This is the composable answer to the chop problem that bled the EMA cross:
buying low-volatility chop with fixed TP/SL costs money to fees.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any

from app.domain.candles import Candle
from app.domain.signals import Signal, SignalAction, SignalStrength
from app.market.indicators import atr_series
from app.strategies.base import Strategy


class RegimeFilterStrategy(Strategy):
    def __init__(
        self,
        base_factory: Callable[[], Strategy],
        *,
        atr_period: int = 14,
        regime_lookback: int = 200,
        atr_percentile: Decimal | str | int = Decimal("0.50"),
    ) -> None:
        if regime_lookback < atr_period + 2:
            raise ValueError("regime_lookback must be > atr_period")
        self.base = base_factory()
        self.atr_period = atr_period
        self.regime_lookback = regime_lookback
        self.atr_percentile = Decimal(str(atr_percentile))

    @property
    def name(self) -> str:
        return f"regime_{self.atr_percentile}_{self.base.name}"

    @property
    def min_bars(self) -> int:
        return max(self.base.min_bars, self.regime_lookback + 1)

    def params(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "atr_period": self.atr_period,
            "regime_lookback": self.regime_lookback,
            "atr_percentile": str(self.atr_percentile),
            "base": self.base.params(),
        }

    def _regime_ok(self, closed: Sequence[Candle], price: Decimal) -> bool:
        """True when current ATR% sits above the configured percentile."""
        lookback = closed[-self.regime_lookback :]
        atrs = atr_series(lookback, self.atr_period)
        values = [
            a / lookback[i].close
            for i, a in enumerate(atrs)
            if a is not None and lookback[i].close > 0
        ]
        if not values:
            return False
        current = values[-1]
        above = sum(1 for v in values if v <= current)
        return (above / len(values)) >= self.atr_percentile

    def generate(self, candles: Sequence[Candle]) -> Signal | None:
        closed = [c for c in candles if c.is_closed]
        if len(closed) < self.min_bars:
            return None

        last = closed[-1]
        price = last.close
        if price <= 0:
            return None

        if not self._regime_ok(closed, price):
            return Signal(
                symbol=last.symbol,
                action=SignalAction.HOLD,
                strength=SignalStrength.WEAK,
                price=price,
                strategy=self.name,
                reason=(
                    f"Regime chop (ATR% abaixo do percentil "
                    f"{self.atr_percentile}) — sinal suprimido"
                ),
                metadata={
                    "regime": "chop",
                    "atr_percentile": str(self.atr_percentile),
                    "bar_open_time": last.open_time.isoformat(),
                },
            )

        base_signal = self.base.generate(candles)
        if base_signal is None:
            return None
        meta = dict(base_signal.metadata or {})
        meta["regime"] = "trend"
        meta["atr_percentile"] = str(self.atr_percentile)
        return Signal(
            symbol=base_signal.symbol,
            action=base_signal.action,
            strength=base_signal.strength,
            price=base_signal.price,
            strategy=self.name,
            reason=base_signal.reason,
            metadata=meta,
        )
