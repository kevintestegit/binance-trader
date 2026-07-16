"""PaperBroker — simulated Spot broker with optional SQLite/Postgres persistence.

This is the **only** broker implementation. There is no RealBroker.

State model
-----------
- In-memory cache for fast reads under an ``asyncio.Lock``
- When ``persist=True`` (default for app runtime), load/save via repositories:
  - ``AccountSnapshotModel`` → quote balance + realized pnl
  - ``PositionModel`` → open/closed positions
  - ``OrderModel`` → orders / fills (idempotency by ``client_order_id``)

Tests may pass ``persist=False`` for pure in-memory behaviour.
"""

from __future__ import annotations

import asyncio
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

from app.config.logging import get_logger
from app.config.settings import Settings, get_settings
from app.domain.orders import Order, OrderSide, OrderStatus, OrderType
from app.domain.positions import Position, PositionSide, PositionStatus
from app.execution.base import Broker
from app.storage.database import async_session_factory
from app.storage.repositories import (
    AccountRepository,
    OrderRepository,
    PositionRepository,
    TradeLogRepository,
)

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
    """Simulated Spot long-only broker with Decimal accounting.

    Parameters
    ----------
    persist:
        When True, load/save ledger state through SQLAlchemy async session.
        Empty DB seeds ``initial_balance`` automatically.
    """

    def __init__(
        self,
        initial_balance: Decimal = Decimal("10000.00"),
        quote_asset: str = "USDT",
        fee_percent: Decimal = Decimal("0.001"),
        slippage_percent: Decimal = Decimal("0.05"),
        *,
        persist: bool = False,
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
        self._lock = asyncio.Lock()
        self._persist = persist
        self._loaded = not persist  # memory-only starts ready

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        persist: bool = True,
    ) -> PaperBroker:
        """Build a broker from settings (persistence on by default for app use)."""
        s = settings or get_settings()
        return cls(
            initial_balance=s.initial_paper_balance,
            quote_asset=s.paper_quote_asset,
            fee_percent=s.paper_fee_percent,
            slippage_percent=s.paper_slippage_percent,
            persist=persist,
        )

    @property
    def name(self) -> str:
        return "PaperBroker"

    @property
    def persist_enabled(self) -> bool:
        return self._persist

    # ------------------------------------------------------------------
    # Load / flush persistence
    # ------------------------------------------------------------------

    async def ensure_loaded(self) -> None:
        """Load balance + open positions from DB once (no-op if memory-only)."""
        if self._loaded:
            return
        async with self._lock:
            if self._loaded:
                return
            await self._load_from_db()
            self._loaded = True

    async def _load_from_db(self) -> None:
        factory = async_session_factory()
        async with factory() as session:
            account_repo = AccountRepository(session)
            pos_repo = PositionRepository(session)
            snap = await account_repo.get_latest()
            if snap is None:
                self._balance = self._initial_balance
                self._realized_pnl = _ZERO
                await account_repo.save_snapshot(
                    quote_balance=self._balance,
                    equity=self._balance,
                    open_positions=0,
                    daily_pnl=self._realized_pnl,
                )
                await session.commit()
                logger.info(
                    "PaperBroker seeded initial balance=%s %s",
                    self._balance,
                    self._quote_asset,
                )
            else:
                self._balance = _dec(snap.quote_balance)
                self._realized_pnl = _dec(snap.daily_pnl)

            open_positions = await pos_repo.list_open()
            self._positions = {p.symbol: p for p in open_positions}
            logger.info(
                "PaperBroker loaded | balance=%s | open_positions=%s",
                self._balance,
                len(self._positions),
            )

    async def _flush_after_order(
        self,
        order: Order,
        *,
        position: Position | None,
    ) -> None:
        """Persist order, optional position, account snapshot, trade log."""
        if not self._persist:
            return
        factory = async_session_factory()
        async with factory() as session:
            order_repo = OrderRepository(session)
            pos_repo = PositionRepository(session)
            account_repo = AccountRepository(session)
            log_repo = TradeLogRepository(session)

            await order_repo.save(order)
            if position is not None:
                await pos_repo.save(position)

            open_count = sum(
                1 for p in self._positions.values() if p.status == PositionStatus.OPEN
            )
            equity = self._balance
            for p in self._positions.values():
                if p.status == PositionStatus.OPEN:
                    equity += _q(p.quantity * p.entry_price)

            await account_repo.save_snapshot(
                quote_balance=self._balance,
                equity=equity,
                open_positions=open_count,
                daily_pnl=self._realized_pnl,
            )
            await log_repo.add(
                event_type=f"ORDER_{order.status.value}",
                symbol=order.symbol,
                message=f"{order.side.value} {order.status.value}",
                payload=order.to_dict(),
            )
            await session.commit()

    async def _find_order_idempotent(self, client_order_id: str) -> Order | None:
        cached = self._orders.get(client_order_id)
        if cached is not None:
            return cached
        if not self._persist:
            return None
        factory = async_session_factory()
        async with factory() as session:
            repo = OrderRepository(session)
            found = await repo.get_by_client_order_id(client_order_id)
            if found is not None:
                self._orders[client_order_id] = found
            return found

    # ------------------------------------------------------------------
    # Public Broker API
    # ------------------------------------------------------------------

    async def get_balance(self) -> Decimal:
        await self.ensure_loaded()
        async with self._lock:
            return self._balance

    async def get_positions(self) -> list[Position]:
        await self.ensure_loaded()
        async with self._lock:
            return [
                p for p in self._positions.values() if p.status == PositionStatus.OPEN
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
        await self.ensure_loaded()
        symbol = symbol.upper()
        qty = _dec(quantity, "quantity")
        cid = client_order_id or str(uuid4())

        if qty <= 0:
            order = Order(
                symbol=symbol,
                side=side,
                order_type=order_type,
                quantity=Decimal("0.00000001"),
                price=price,
                client_order_id=cid,
            )
            order.mark_rejected("Quantity must be positive")
            async with self._lock:
                self._orders[cid] = order
            await self._flush_after_order(order, position=None)
            return order

        # Idempotency (memory + DB)
        existing = await self._find_order_idempotent(cid)
        if existing is not None:
            logger.info("Idempotent hit client_order_id=%s", cid)
            return existing

        async with self._lock:
            # Double-check after lock (race with concurrent submit)
            if cid in self._orders:
                return self._orders[cid]

            if price is None or price <= 0:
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
                affected: Position | None = None
            else:
                ref_price = _dec(price, "price")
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
                affected = self._positions.get(symbol)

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

        # Persist outside lock hold for DB I/O (state already committed in memory)
        await self._flush_after_order(order, position=affected)
        return order

    async def reconcile(self) -> dict[str, Any]:
        await self.ensure_loaded()
        async with self._lock:
            open_pos = [
                p.to_dict()
                for p in self._positions.values()
                if p.status == PositionStatus.OPEN
            ]
            orders_count = len(self._orders)
        if self._persist:
            factory = async_session_factory()
            async with factory() as session:
                orders_count = await OrderRepository(session).count()
        return {
            "broker": self.name,
            "quote_asset": self._quote_asset,
            "balance": str(self._balance),
            "initial_balance": str(self._initial_balance),
            "realized_pnl": str(self._realized_pnl),
            "open_positions": open_pos,
            "orders_count": orders_count,
            "fills_count": len(self._fills),
            "fee_percent": str(self._fee_percent),
            "slippage_percent": str(self._slippage_percent),
            "persist": self._persist,
            "real_trading": False,
        }

    # ------------------------------------------------------------------
    # Compatibility helpers
    # ------------------------------------------------------------------

    async def get_quote_balance(self) -> Decimal:
        return await self.get_balance()

    async def get_open_positions(self) -> list[Position]:
        return await self.get_positions()

    async def get_all_positions(self, limit: int = 100) -> list[Position]:
        await self.ensure_loaded()
        if self._persist:
            factory = async_session_factory()
            async with factory() as session:
                return await PositionRepository(session).list_all(limit=limit)
        async with self._lock:
            items = list(self._positions.values())
        items.sort(key=lambda p: p.opened_at, reverse=True)
        return items[:limit]

    async def get_equity(self, mark_prices: dict[str, Decimal] | None = None) -> Decimal:
        await self.ensure_loaded()
        prices = mark_prices or {}
        async with self._lock:
            equity = self._balance
            for pos in self._positions.values():
                if pos.status != PositionStatus.OPEN:
                    continue
                mark = prices.get(pos.symbol, pos.entry_price)
                equity += _q(pos.quantity * mark)
            return equity

    async def get_daily_pnl(self) -> Decimal:
        await self.ensure_loaded()
        async with self._lock:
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
        return {
            "broker": self.name,
            "quote_asset": self._quote_asset,
            "quote_balance": str(self._balance),
            "initial_balance": str(self._initial_balance),
            "daily_pnl": str(self._realized_pnl),
            "fee_rate": str(self._fee_percent),
            "persist": self._persist,
            "real_trading": False,
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _slippage_rate(self) -> Decimal:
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
        cost_basis = _q(qty * pos.entry_price)
        pnl = _q(proceeds - cost_basis)

        self._balance = _q(self._balance + proceeds)
        self._realized_pnl = _q(self._realized_pnl + pnl)
        order.mark_filled(fill_price, qty, fee=fee, fee_asset=self._quote_asset)
        order.metadata["realized_pnl"] = str(pnl)

        remaining = _q_down(pos.quantity - qty)
        if remaining <= 0:
            pos.close(fill_price)
            pos.realized_pnl = pnl
        else:
            pos.quantity = remaining


# Process-wide singleton (persistent by default for the app)
_broker_singleton: PaperBroker | None = None


def get_paper_broker(settings: Settings | None = None) -> PaperBroker:
    """Return the process-wide PaperBroker (DB-backed).

    Public async methods call ``ensure_loaded()`` automatically.
    """
    global _broker_singleton
    if _broker_singleton is None:
        _broker_singleton = PaperBroker.from_settings(settings, persist=True)
    return _broker_singleton


def reset_paper_broker(
    settings: Settings | None = None,
    *,
    persist: bool = False,
) -> PaperBroker | None:
    """Reset the process singleton.

    Parameters
    ----------
    persist:
        If True, install a new DB-backed broker. If False, clear the singleton
        (and optionally return a memory-only instance for tests that use it).
    """
    global _broker_singleton
    if persist:
        _broker_singleton = PaperBroker.from_settings(settings, persist=True)
        return _broker_singleton
    _broker_singleton = None
    if settings is not None:
        return PaperBroker.from_settings(settings, persist=False)
    return None
