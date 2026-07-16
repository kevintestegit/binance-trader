"""Position domain models for paper trading (Spot long-only).

All monetary fields use :class:`~decimal.Decimal`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import uuid4


class PositionSide(str, Enum):
    """Position side. Spot educational bot is long-only in this version."""

    LONG = "LONG"


class PositionStatus(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


@dataclass(slots=True)
class Position:
    """Paper long position on Spot.

    Attributes
    ----------
    quantity, entry_price, stop_loss, take_profit, exit_price, realized_pnl:
        Always :class:`~decimal.Decimal` (or None where optional).
    """

    symbol: str
    quantity: Decimal
    entry_price: Decimal
    side: PositionSide = PositionSide.LONG
    status: PositionStatus = PositionStatus.OPEN
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    exit_price: Decimal | None = None
    realized_pnl: Decimal | None = None
    position_id: str = field(default_factory=lambda: str(uuid4()))
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    closed_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.symbol = self.symbol.upper()
        self.quantity = self._dec(self.quantity, "quantity")
        self.entry_price = self._dec(self.entry_price, "entry_price")
        if self.stop_loss is not None:
            self.stop_loss = self._dec(self.stop_loss, "stop_loss")
        if self.take_profit is not None:
            self.take_profit = self._dec(self.take_profit, "take_profit")
        if self.exit_price is not None:
            self.exit_price = self._dec(self.exit_price, "exit_price")
        if self.realized_pnl is not None:
            self.realized_pnl = self._dec(self.realized_pnl, "realized_pnl")

        if self.quantity <= 0:
            raise ValueError("Position quantity must be positive")
        if self.entry_price <= 0:
            raise ValueError("Entry price must be positive")

    @staticmethod
    def _dec(value: object, name: str) -> Decimal:
        if isinstance(value, Decimal):
            return value
        if isinstance(value, float):
            raise TypeError(f"Position.{name} must not be float; use Decimal")
        return Decimal(str(value))

    def unrealized_pnl(self, mark_price: Decimal) -> Decimal:
        if self.status != PositionStatus.OPEN:
            return self.realized_pnl or Decimal("0")
        if isinstance(mark_price, float):
            raise TypeError("mark_price must be Decimal")
        return ((mark_price - self.entry_price) * self.quantity).quantize(
            Decimal("0.00000001")
        )

    def unrealized_pnl_pct(self, mark_price: Decimal) -> Decimal:
        if self.entry_price == 0:
            return Decimal("0")
        if isinstance(mark_price, float):
            raise TypeError("mark_price must be Decimal")
        return ((mark_price - self.entry_price) / self.entry_price).quantize(
            Decimal("0.0001")
        )

    def close(self, exit_price: Decimal) -> Decimal:
        """Close the position at ``exit_price`` and return realized PnL."""
        if self.status != PositionStatus.OPEN:
            raise ValueError("Position already closed")
        if isinstance(exit_price, float):
            raise TypeError("exit_price must be Decimal")
        pnl = ((exit_price - self.entry_price) * self.quantity).quantize(
            Decimal("0.00000001")
        )
        self.exit_price = exit_price
        self.realized_pnl = pnl
        self.status = PositionStatus.CLOSED
        self.closed_at = datetime.now(timezone.utc)
        return pnl

    def should_stop_loss(self, mark_price: Decimal) -> bool:
        return self.stop_loss is not None and mark_price <= self.stop_loss

    def should_take_profit(self, mark_price: Decimal) -> bool:
        return self.take_profit is not None and mark_price >= self.take_profit

    def to_dict(self, mark_price: Decimal | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "position_id": self.position_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "status": self.status.value,
            "quantity": str(self.quantity),
            "entry_price": str(self.entry_price),
            "stop_loss": str(self.stop_loss) if self.stop_loss else None,
            "take_profit": str(self.take_profit) if self.take_profit else None,
            "exit_price": str(self.exit_price) if self.exit_price else None,
            "realized_pnl": str(self.realized_pnl) if self.realized_pnl is not None else None,
            "opened_at": self.opened_at.isoformat(),
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
            "metadata": self.metadata,
        }
        if mark_price is not None and self.status == PositionStatus.OPEN:
            data["unrealized_pnl"] = str(self.unrealized_pnl(mark_price))
            data["unrealized_pnl_pct"] = str(self.unrealized_pnl_pct(mark_price))
            data["mark_price"] = str(mark_price)
        return data
