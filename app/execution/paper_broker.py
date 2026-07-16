"""PaperBroker — in-memory order simulation with Decimal accounting.

This is the **only** broker implementation. There is no RealBroker.

Responsibilities
----------------
- Simulate fills with slippage and fees
- Track quote balance and positions
- Weighted-average entry price on scale-in
- Realized PnL on sells
- Idempotency by ``client_order_id``

Non-responsibilities
--------------------
- Risk decisions (must be made by :class:`~app.risk.manager.RiskManager` first)
- Network / Binance trading API
- Database persistence (optional wiring lives outside this class)
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from threading import Lock
from typing import Any
from uuid import uuid4

from app.config.logging import get_logger
from app.config.settings import Settings, get_settings
from app.domain.orders import Order, OrderSide, OrderStatus, OrderType
from app.domain.positions import Position, PositionSide, PositionStatus
from app.execution.base import Broker

logger = get_logger(__name__)

_MONEY_Q = Decimal("0.00000001")
_ZERO = Decimal("0")


def _dec(value: object, name: str = "value") -> Decimal:
    if isinstance(value, float):
        raise TypeError(f"{name} must not be float; use Decimal")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _q(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_Q, rounding=ROUND_HALF_UP)


def _q_down(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_Q, rounding=ROUND_DOWN)


class PaperBroker(Broker):
    """Simulated Spot long-only broker (process memory).

    Parameters
    ----------
    initial_balance:
        Starting quote balance (``INITIAL_PAPER_BALANCE``).
    fee_percent:
        Fee rate as a **fraction** of notional (e.g. ``0.001`` = 0.10%).
    slippage_percent:
        Slippage as **percentage points** applied via
        ``price * (1 ± slippage_percent/100)`` per Phase 3 spec.
        Example: ``0.05`` → 0.05% slippage. If a tiny fraction like
        ``0.0005`` is provided (legacy env), it is treated as already a rate
        and applied without dividing by 100.
    """

    def __init__(
        self,
        initial_balance: Decimal = Decimal("10000.00"),
        quote_asset: str = "USDT",
        fee_percent: Decimal = Decimal("0.001"),
        slippage_percent: Decimal = Decimal("0.05"),
    ) -> None:
        self._quote_asset = quote_asset
        self._fee_percent = _dec(fee_percent, "fee_percent")
        self._slippage_percent = _dec(slippage_percent, "slippage_percent")
        self._initial_balance = _dec(initial_balance, "initial_balance")
        self._balance = self._initial_balance
        self._realized_pnl = _ZERO
        self._positions: dict[str, Position] = {}
        self._orders: dict[str, Order] = {}
        self._fills: list[dict[str, Any]] = []
        self._lock = Lock()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> PaperBroker:
        """Build a broker from application settings."""
        s = settings or get_settings()
        return cls(
            initial_balance=s.initial_paper_balance,
            quote_asset=s.paper_quote_asset,
            fee_percent=s.paper_fee_percent,
            slippage_percent=s.paper_slippage_percent,
        )

    @property
    def name(self) -> str:
        return "PaperBroker"

    # ------------------------------------------------------------------
    # Public Broker API
    # ------------------------------------------------------------------

    async def get_balance(self) -> Decimal:
        with self._lock:
            return self._balance

    async def get_positions(self) -> list[Position]:
        with self._lock:
            return [
                p
                for p in self._positions.values()
                if p.status == PositionStatus.OPEN
            ]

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
        """Execute a paper order. Does **not** run risk checks."""
        symbol = symbol.upper()
        qty = _dec(quantity, "quantity")
        if qty <= 0:
            order = Order(
                symbol=symbol,
                side=side,
                order_type=order_type,
                quantity=Decimal("0.00000001"),
                price=price,
                client_order_id=client_order_id or str(uuid4()),
            )
            order.mark_rejected("Quantity must be positive")
            with self._lock:
                self._orders[order.client_order_id] = order
            return order

        cid = client_order_id or str(uuid4())

        with self._lock:
            # Idempotency
            existing = self._orders.get(cid)
            if existing is not None:
                logger.info("Idempotent hit client_order_id=%s", cid)
                return existing

            ref_price = price
            if ref_price is None or ref_price <= 0:
                order = Order(
                    symbol=symbol,
                    side=side,
                    order_type=order_type,
                    quantity=qty,
                    price=price,
                    client_order_id=cid,
                )
                order.mark_rejected("Reference price required for paper fill")
                self._orders[cid] = order
                return order

            ref_price = _dec(ref_price, "price")
            fill_price = self._apply_slippage(ref_price, side)
            notional = _q(qty * fill_price)
            fee = _q(notional * self._fee_percent)

            order = Order(
                symbol=symbol,
                side=side,
                order_type=order_type,
                quantity=qty,
                price=ref_price,
                client_order_id=cid,
            )

            if side == OrderSide.BUY:
                self._fill_buy(
                    order=order,
                    qty=qty,
                    fill_price=fill_price,
                    notional=notional,
                    fee=fee,
                    stop_loss=stop_loss,
                    take_profit=take_profit,
                )
            else:
                self._fill_sell(
                    order=order,
                    qty=qty,
                    fill_price=fill_price,
                    notional=notional,
                    fee=fee,
                )

            self._orders[cid] = order
            if order.status == OrderStatus.FILLED:
                self._fills.append(
                    {
                        "client_order_id": cid,
                        "symbol": symbol,
                        "side": side.value,
                        "quantity": str(qty),
                        "fill_price": str(fill_price),
                        "fee": str(fee),
                        "balance": str(self._balance),
                    }
                )
                logger.info(
                    "Paper fill %s %s qty=%s fill=%s fee=%s bal=%s",
                    side.value,
                    symbol,
                    qty,
                    fill_price,
                    fee,
                    self._balance,
                )
            return order

    async def reconcile(self) -> dict[str, Any]:
        """Internal ledger snapshot (no external calls)."""
        with self._lock:
            open_pos = [
                p.to_dict()
                for p in self._positions.values()
                if p.status == PositionStatus.OPEN
            ]
            return {
                "broker": self.name,
                "quote_asset": self._quote_asset,
                "balance": str(self._balance),
                "initial_balance": str(self._initial_balance),
                "realized_pnl": str(self._realized_pnl),
                "open_positions": open_pos,
                "orders_count": len(self._orders),
                "fills_count": len(self._fills),
                "fee_percent": str(self._fee_percent),
                "slippage_percent": str(self._slippage_percent),
                "real_trading": False,
            }

    # ------------------------------------------------------------------
    # Compatibility helpers (API / services from earlier scaffolding)
    # ------------------------------------------------------------------

    async def get_quote_balance(self) -> Decimal:
        return await self.get_balance()

    async def get_open_positions(self) -> list[Position]:
        return await self.get_positions()

    async def get_all_positions(self, limit: int = 100) -> list[Position]:
        with self._lock:
            items = list(self._positions.values())
        items.sort(key=lambda p: p.opened_at, reverse=True)
        return items[:limit]

    async def get_equity(self, mark_prices: dict[str, Decimal] | None = None) -> Decimal:
        prices = mark_prices or {}
        with self._lock:
            equity = self._balance
            for pos in self._positions.values():
                if pos.status != PositionStatus.OPEN:
                    continue
                mark = prices.get(pos.symbol, pos.entry_price)
                equity += _q(pos.quantity * mark)
            return equity

    async def get_daily_pnl(self) -> Decimal:
        with self._lock:
            return self._realized_pnl

    async def place_order(
        self,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        order_type: OrderType = OrderType.MARKET,
        price: Decimal | None = None,
        mark_price: Decimal | None = None,
        client_order_id: str | None = None,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
    ) -> Order:
        """Alias for :meth:`submit_order` (legacy signature)."""
        return await self.submit_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            order_type=order_type,
            price=mark_price if mark_price is not None else price,
            client_order_id=client_order_id,
            stop_loss=stop_loss,
            take_profit=take_profit,
        )

    async def check_stops(self, mark_prices: dict[str, Decimal]) -> list[Order]:
        """Close positions that hit SL/TP (caller still owns risk policy)."""
        orders: list[Order] = []
        for pos in await self.get_positions():
            mark = mark_prices.get(pos.symbol)
            if mark is None:
                continue
            if pos.should_stop_loss(mark) or pos.should_take_profit(mark):
                reason = "stop_loss" if pos.should_stop_loss(mark) else "take_profit"
                order = await self.submit_order(
                    symbol=pos.symbol,
                    side=OrderSide.SELL,
                    quantity=pos.quantity,
                    price=mark,
                )
                order.metadata["trigger"] = reason
                orders.append(order)
        return orders

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "broker": self.name,
                "quote_asset": self._quote_asset,
                "quote_balance": str(self._balance),
                "initial_balance": str(self._initial_balance),
                "daily_pnl": str(self._realized_pnl),
                "fee_rate": str(self._fee_percent),
                "real_trading": False,
            }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _slippage_rate(self) -> Decimal:
        """Convert configured slippage to a multiplicative rate.

        Phase 3 formula uses ``slippage_percent / 100``.
        Legacy/tiny values (< 0.01) are treated as already-normalized rates
        so ``0.0005`` still means 0.05% without becoming negligible.
        """
        raw = self._slippage_percent
        if raw < Decimal("0.01"):
            return raw
        return raw / Decimal("100")

    def _apply_slippage(self, price: Decimal, side: OrderSide) -> Decimal:
        rate = self._slippage_rate()
        if side == OrderSide.BUY:
            return _q(price * (Decimal("1") + rate))
        return _q(price * (Decimal("1") - rate))

    def _fill_buy(
        self,
        *,
        order: Order,
        qty: Decimal,
        fill_price: Decimal,
        notional: Decimal,
        fee: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> None:
        total_cost = notional + fee
        if total_cost > self._balance:
            order.mark_rejected("Insufficient paper balance (would go negative)")
            return

        self._balance = _q(self._balance - total_cost)
        order.mark_filled(fill_price, qty, fee=fee, fee_asset=self._quote_asset)

        existing = self._positions.get(order.symbol)
        if existing is not None and existing.status == PositionStatus.OPEN:
            # Weighted average entry
            old_qty = existing.quantity
            old_entry = existing.entry_price
            new_qty = old_qty + qty
            avg = _q((old_qty * old_entry + qty * fill_price) / new_qty)
            existing.quantity = new_qty
            existing.entry_price = avg
            if stop_loss is not None:
                existing.stop_loss = stop_loss
            if take_profit is not None:
                existing.take_profit = take_profit
            existing.metadata["last_buy_order_id"] = order.client_order_id
        else:
            position = Position(
                symbol=order.symbol,
                quantity=qty,
                entry_price=fill_price,
                side=PositionSide.LONG,
                stop_loss=stop_loss,
                take_profit=take_profit,
                metadata={"entry_order_id": order.client_order_id},
            )
            self._positions[order.symbol] = position

    def _fill_sell(
        self,
        *,
        order: Order,
        qty: Decimal,
        fill_price: Decimal,
        notional: Decimal,
        fee: Decimal,
    ) -> None:
        pos = self._positions.get(order.symbol)
        if pos is None or pos.status != PositionStatus.OPEN:
            order.mark_rejected(f"No open position for {order.symbol}")
            return
        if qty > pos.quantity:
            order.mark_rejected(
                f"Sell quantity {qty} exceeds position size {pos.quantity}"
            )
            return

        proceeds = _q(notional - fee)
        # Realized PnL vs average entry (fees deducted from proceeds)
        cost_basis = _q(qty * pos.entry_price)
        pnl = _q(proceeds - cost_basis)

        self._balance = _q(self._balance + proceeds)
        self._realized_pnl = _q(self._realized_pnl + pnl)
        order.mark_filled(fill_price, qty, fee=fee, fee_asset=self._quote_asset)
        order.metadata["realized_pnl"] = str(pnl)

        remaining = _q_down(pos.quantity - qty)
        if remaining <= 0:
            pos.close(fill_price)
            # Override realized_pnl with fee-aware value
            pos.realized_pnl = pnl
        else:
            pos.quantity = remaining


# Process-wide singleton so API requests share the same paper ledger
_broker_singleton: PaperBroker | None = None
_singleton_lock = Lock()


def get_paper_broker(settings: Settings | None = None) -> PaperBroker:
    """Return the process-wide :class:`PaperBroker` singleton."""
    global _broker_singleton
    with _singleton_lock:
        if _broker_singleton is None:
            _broker_singleton = PaperBroker.from_settings(settings)
        return _broker_singleton


def reset_paper_broker(settings: Settings | None = None) -> PaperBroker:
    """Replace the singleton (tests / educational reset)."""
    global _broker_singleton
    with _singleton_lock:
        _broker_singleton = PaperBroker.from_settings(settings)
        return _broker_singleton
