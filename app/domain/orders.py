"""Order domain models for paper trading only.

All monetary fields use :class:`~decimal.Decimal`. There is no path from this
model to a live exchange order API.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import uuid4


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


@dataclass(slots=True)
class Order:
    """Paper order representation.

    Monetary fields (quantity, price, filled_*, fee, quote_amount) are always
    :class:`~decimal.Decimal`.
    """

    symbol: str
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None = None
    status: OrderStatus = OrderStatus.PENDING
    filled_quantity: Decimal = Decimal("0")
    filled_price: Decimal | None = None
    quote_amount: Decimal | None = None
    fee: Decimal = Decimal("0")
    fee_asset: str = "USDT"
    client_order_id: str = field(default_factory=lambda: str(uuid4()))
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    rejection_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.symbol = self.symbol.upper()
        self.quantity = self._ensure_decimal(self.quantity, "quantity")
        self.filled_quantity = self._ensure_decimal(self.filled_quantity, "filled_quantity")
        self.fee = self._ensure_decimal(self.fee, "fee")
        if self.price is not None:
            self.price = self._ensure_decimal(self.price, "price")
        if self.filled_price is not None:
            self.filled_price = self._ensure_decimal(self.filled_price, "filled_price")
        if self.quote_amount is not None:
            self.quote_amount = self._ensure_decimal(self.quote_amount, "quote_amount")

        if self.quantity <= 0:
            raise ValueError("Order quantity must be positive")
        if self.order_type == OrderType.LIMIT and self.price is None:
            raise ValueError("LIMIT orders require a price")
        if self.price is not None and self.price <= 0:
            raise ValueError("Order price must be positive")

    @staticmethod
    def _ensure_decimal(value: object, field_name: str) -> Decimal:
        if isinstance(value, Decimal):
            return value
        if isinstance(value, float):
            raise TypeError(f"Order.{field_name} must not be float; use Decimal")
        return Decimal(str(value))

    def mark_filled(
        self,
        fill_price: Decimal,
        fill_qty: Decimal | None = None,
        fee: Decimal = Decimal("0"),
        fee_asset: str = "USDT",
    ) -> None:
        """Mark the paper order as fully filled at ``fill_price``."""
        if isinstance(fill_price, float) or isinstance(fee, float):
            raise TypeError("fill_price/fee must be Decimal, not float")
        qty = fill_qty if fill_qty is not None else self.quantity
        self.filled_quantity = qty
        self.filled_price = fill_price
        self.quote_amount = (qty * fill_price).quantize(Decimal("0.00000001"))
        self.fee = fee
        self.fee_asset = fee_asset
        self.status = OrderStatus.FILLED
        self.updated_at = datetime.now(timezone.utc)

    def mark_rejected(self, reason: str) -> None:
        """Mark the paper order as rejected by risk or broker simulation."""
        self.status = OrderStatus.REJECTED
        self.rejection_reason = reason
        self.updated_at = datetime.now(timezone.utc)

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_order_id": self.client_order_id,
            "symbol": self.symbol,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "quantity": str(self.quantity),
            "price": str(self.price) if self.price is not None else None,
            "status": self.status.value,
            "filled_quantity": str(self.filled_quantity),
            "filled_price": str(self.filled_price) if self.filled_price else None,
            "quote_amount": str(self.quote_amount) if self.quote_amount else None,
            "fee": str(self.fee),
            "fee_asset": self.fee_asset,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "rejection_reason": self.rejection_reason,
            "metadata": self.metadata,
        }
