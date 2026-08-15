"""RSI mean-reversion strategy (long only).

No I/O, no broker, no risk, no settings access. Uses only the candles passed in.

Logic
-----
- **BUY** when RSI crosses *down into* the oversold zone (``oversold_rsi``)
- **SELL** when RSI crosses *up out of* the exit zone (``exit_rsi``)
- otherwise **HOLD**

Crossing thresholds (not level-only) avoids re-entering during a sustained
oversold stretch and exits once price mean-reverts.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from app.domain.candles import Candle
from app.domain.signals import Signal, SignalAction, SignalStrength
from app.market.indicators import rsi_series
from app.strategies.base import Strategy


class MeanReversionStrategy(Strategy):
    def __init__(
        self,
        rsi_period: int = 14,
        oversold_rsi: Decimal | str | int = Decimal("30"),
        exit_rsi: Decimal | str | int = Decimal("55"),
    ) -> None:
        if rsi_period < 2:
            raise ValueError("RSI period must be >= 2")
        self.rsi_period = rsi_period
        self.oversold_rsi = Decimal(str(oversold_rsi))
        self.exit_rsi = Decimal(str(exit_rsi))
        if self.exit_rsi <= self.oversold_rsi:
            raise ValueError("exit_rsi must be > oversold_rsi")

    @property
    def name(self) -> str:
        return f"mean_reversion_{self.rsi_period}"

    @property
    def min_bars(self) -> int:
        return self.rsi_period + 2

    def params(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "rsi_period": self.rsi_period,
            "oversold_rsi": str(self.oversold_rsi),
            "exit_rsi": str(self.exit_rsi),
        }

    def generate(self, candles: Sequence[Candle]) -> Signal | None:
        closed = [c for c in candles if c.is_closed]
        if len(closed) < self.min_bars:
            return None

        rsi = rsi_series(closed, self.rsi_period)
        prev, curr = rsi[-2], rsi[-1]
        if prev is None or curr is None:
            return None

        last = closed[-1]
        price = last.close
        if price <= 0:
            return None

        meta: dict[str, Any] = {
            "rsi": str(curr),
            "prev_rsi": str(prev),
            "closed_bars": len(closed),
            "bar_open_time": last.open_time.isoformat(),
        }

        entered_oversold = curr < self.oversold_rsi and prev >= self.oversold_rsi
        exited_zone = curr > self.exit_rsi and prev <= self.exit_rsi

        if entered_oversold:
            return Signal(
                symbol=last.symbol,
                action=SignalAction.BUY,
                strength=SignalStrength.MODERATE,
                price=price,
                strategy=self.name,
                reason=(
                    f"RSI={curr:.1f} entrou em oversold "
                    f"(< {self.oversold_rsi}) — reversão de compra"
                ),
                metadata=meta,
            )
        if exited_zone:
            return Signal(
                symbol=last.symbol,
                action=SignalAction.SELL,
                strength=SignalStrength.MODERATE,
                price=price,
                strategy=self.name,
                reason=(
                    f"RSI={curr:.1f} saiu da zona (>{self.exit_rsi}) — reversão concluída, sair"
                ),
                metadata=meta,
            )
        bias = "oversold" if curr < self.oversold_rsi else "normal"
        meta["bias"] = bias
        return Signal(
            symbol=last.symbol,
            action=SignalAction.HOLD,
            strength=SignalStrength.WEAK,
            price=price,
            strategy=self.name,
            reason=(
                f"RSI={curr:.1f} ({bias}) — aguardando entrada oversold "
                f"ou saída acima de {self.exit_rsi}"
            ),
            metadata=meta,
        )
