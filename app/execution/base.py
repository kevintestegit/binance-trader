"""Broker interface — paper, testnet, or live exchange execution."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

from app.domain.orders import Order, OrderSide, OrderType
from app.domain.positions import Position


class Broker(ABC):
    """Abstract broker for order execution.

    Implementations:
    - PaperBroker (local simulation)
    - TestnetBroker (Binance Spot Testnet, fake funds)
    - LiveBroker (Binance Mainnet, real money)

    Risk policy is decided by :class:`~app.risk.manager.RiskManager` before any broker call.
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
    async def get_equity(self, mark_prices: dict[str, Decimal] | None = None) -> Decimal:
        """Equity estimate (balance + mark value of open positions)."""

    @abstractmethod
    async def get_daily_pnl(self) -> Decimal:
        """Realized PnL of the current day."""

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

    async def sync_oco_positions(self) -> None:
        """Synchronise local position state with exchange OCO status.

        Optional — only implemented by brokers that place OCO orders
        (e.g., :class:`~app.execution.live_broker.LiveBroker`).
        """
        return None
