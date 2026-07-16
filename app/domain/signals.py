"""Trading signal domain models.

Signals are **intentions** produced by strategies. They are never executable
orders by themselves — :class:`~app.risk.manager.RiskManager` must approve first.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import uuid4


class SignalAction(str, Enum):
    """Possible strategy actions."""

    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class SignalStrength(str, Enum):
    """Qualitative strength hint (educational; not a size multiplier)."""

    WEAK = "WEAK"
    MODERATE = "MODERATE"
    STRONG = "STRONG"


@dataclass(frozen=True, slots=True)
class Signal:
    """Strategy-generated trading signal.

    Attributes
    ----------
    symbol:
        Market symbol (normalized to uppercase).
    action:
        BUY / SELL / HOLD.
    price:
        Reference price (typically last closed candle close) as Decimal.
    strategy:
        Strategy identifier.
    reason:
        Human-readable explanation.
    """

    symbol: str
    action: SignalAction
    price: Decimal
    strategy: str
    reason: str
    strength: SignalStrength = SignalStrength.MODERATE
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = field(default_factory=dict)
    signal_id: str = field(default_factory=lambda: str(uuid4()))

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", self.symbol.upper())
        if not isinstance(self.price, Decimal):
            if isinstance(self.price, float):
                raise TypeError("Signal.price must not be float; use Decimal")
            object.__setattr__(self, "price", Decimal(str(self.price)))
        if self.price < 0:
            raise ValueError("Signal.price must be non-negative")
        if self.timestamp.tzinfo is None:
            object.__setattr__(
                self, "timestamp", self.timestamp.replace(tzinfo=timezone.utc)
            )

    @property
    def is_actionable(self) -> bool:
        return self.action in (SignalAction.BUY, SignalAction.SELL)

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "symbol": self.symbol,
            "action": self.action.value,
            "strength": self.strength.value,
            "price": str(self.price),
            "strategy": self.strategy,
            "reason": self.reason,
            "timestamp": self.timestamp.isoformat(),
            "metadata": self.metadata,
        }
