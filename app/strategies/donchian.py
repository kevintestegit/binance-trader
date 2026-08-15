"""Donchian channel breakout strategy (long only, pure signal generation).

No I/O, no broker, no risk, no settings access. Uses only the candles passed in.

Logic
-----
- **BUY** when close breaks above the highest high of the previous
  ``entry_lookback`` closed bars (new channel high)
- **SELL** when close breaks below the lowest low of the previous
  ``exit_lookback`` closed bars (channel breakdown / trend fade)
- otherwise **HOLD**

The SELL exit is a trend-following exit, not a profit target — profits are
harvested when the channel rolls over. TP/SL still apply downstream via the
backtest engine / broker.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.domain.candles import Candle
from app.domain.signals import Signal, SignalAction, SignalStrength
from app.strategies.base import Strategy


class DonchianBreakoutStrategy(Strategy):
    def __init__(
        self,
        entry_lookback: int = 55,
        exit_lookback: int = 20,
    ) -> None:
        if entry_lookback < 2 or exit_lookback < 2:
            raise ValueError("lookbacks must be >= 2")
        if exit_lookback >= entry_lookback:
            raise ValueError("exit_lookback must be < entry_lookback")
        self.entry_lookback = entry_lookback
        self.exit_lookback = exit_lookback

    @property
    def name(self) -> str:
        return f"donchian_{self.entry_lookback}_{self.exit_lookback}"

    @property
    def min_bars(self) -> int:
        return self.entry_lookback + 1

    def params(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "entry_lookback": self.entry_lookback,
            "exit_lookback": self.exit_lookback,
        }

    def generate(self, candles: Sequence[Candle]) -> Signal | None:
        closed = [c for c in candles if c.is_closed]
        if len(closed) < self.min_bars:
            return None

        last = closed[-1]
        price = last.close
        if price <= 0:
            return None

        prev = closed[:-1]
        entry_highs = [c.high for c in prev[-self.entry_lookback :]]
        exit_lows = [c.low for c in prev[-self.exit_lookback :]]

        channel_high = max(entry_highs)
        channel_low = min(exit_lows)

        meta: dict[str, Any] = {
            "channel_high": str(channel_high),
            "channel_low": str(channel_low),
            "entry_lookback": self.entry_lookback,
            "exit_lookback": self.exit_lookback,
            "closed_bars": len(closed),
            "bar_open_time": last.open_time.isoformat(),
        }

        if price > channel_high:
            return Signal(
                symbol=last.symbol,
                action=SignalAction.BUY,
                strength=SignalStrength.MODERATE,
                price=price,
                strategy=self.name,
                reason=(
                    f"Breakout: close {price} > canal alto "
                    f"{channel_high} ({self.entry_lookback} barras)"
                ),
                metadata=meta,
            )
        if price < channel_low:
            return Signal(
                symbol=last.symbol,
                action=SignalAction.SELL,
                strength=SignalStrength.MODERATE,
                price=price,
                strategy=self.name,
                reason=(
                    f"Canal quebrou: close {price} < canal baixo "
                    f"{channel_low} ({self.exit_lookback} barras) — sair"
                ),
                metadata=meta,
            )
        return Signal(
            symbol=last.symbol,
            action=SignalAction.HOLD,
            strength=SignalStrength.WEAK,
            price=price,
            strategy=self.name,
            reason=(
                f"Dentro do canal [{channel_low}, {channel_high}] — aguardando breakout ou quebra"
            ),
            metadata=meta,
        )
