"""Broker interface — paper/simulation only. No live exchange orders."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

from app.domain.orders import Order, OrderSide, OrderType
from app.domain.positions import Position


class Broker(ABC):
    """Abstract broker for educational paper trading.

    Implementations must **never** send real exchange orders and must **never**
    decide risk policy (that is :class:`~app.risk.manager.RiskManager`).
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Broker identifier (e.g. ``PaperBroker``)."""

    @abstractmethod
    async def get_balance(self) -> Decimal:
        """Free quote-asset balance (paper)."""

    @abstractmethod
    async def get_positions(self) -> list[Position]:
        """Currently open positions."""

    @abstractmethod
    async def submit_order(
        self,
        *,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        order_type: OrderType = OrderType.MARKET,
        price: Decimal | None = None,
        client_order_id: str | None = None,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
    ) -> Order:
        """Submit a paper order for execution simulation.

        Callers (application layer) must already have run risk checks.
        """

    @abstractmethod
    async def reconcile(self) -> dict[str, Any]:
        """Return an internal state snapshot for diagnostics."""
