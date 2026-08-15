"""Persistence repositories for paper trading state (orders, positions, account)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.orders import Order, OrderSide, OrderStatus, OrderType
from app.domain.positions import Position, PositionSide, PositionStatus
from app.storage.models import AccountSnapshotModel, OrderModel, PositionModel, TradeLogModel


def _dec(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        raise TypeError("float is not allowed for monetary DB values")
    return Decimal(str(value))


class OrderRepository:
    """CRUD for paper orders keyed by ``client_order_id``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_client_order_id(self, client_order_id: str) -> Order | None:
        result = await self._session.execute(
            select(OrderModel).where(OrderModel.client_order_id == client_order_id)
        )
        row = result.scalar_one_or_none()
        return self._to_domain(row) if row is not None else None

    async def save(self, order: Order) -> None:
        """Insert or update an order by client_order_id."""
        result = await self._session.execute(
            select(OrderModel).where(OrderModel.client_order_id == order.client_order_id)
        )
        row = result.scalar_one_or_none()
        if row is None:
            self._session.add(
                OrderModel(
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                    side=order.side.value,
                    order_type=order.order_type.value,
                    quantity=order.quantity,
                    price=order.price,
                    status=order.status.value,
                    filled_quantity=order.filled_quantity,
                    filled_price=order.filled_price,
                    quote_amount=order.quote_amount,
                    fee=order.fee,
                    fee_asset=order.fee_asset,
                    rejection_reason=order.rejection_reason,
                    extra=order.metadata or None,
                )
            )
        else:
            row.status = order.status.value
            row.filled_quantity = order.filled_quantity
            row.filled_price = order.filled_price
            row.quote_amount = order.quote_amount
            row.fee = order.fee
            row.fee_asset = order.fee_asset
            row.rejection_reason = order.rejection_reason
            row.extra = order.metadata or None
            row.quantity = order.quantity
            row.price = order.price
        await self._session.flush()

    async def count(self) -> int:
        result = await self._session.execute(select(func.count()).select_from(OrderModel))
        return int(result.scalar_one())

    async def list_recent(self, limit: int = 100) -> list[Order]:
        result = await self._session.execute(
            select(OrderModel).order_by(OrderModel.created_at.desc()).limit(limit)
        )
        return [self._to_domain(r) for r in result.scalars().all()]

    @staticmethod
    def _to_domain(row: OrderModel) -> Order:
        order = Order(
            symbol=row.symbol,
            side=OrderSide(row.side),
            order_type=OrderType(row.order_type),
            quantity=_dec(row.quantity),
            price=_dec(row.price) if row.price is not None else None,
            client_order_id=row.client_order_id,
            status=OrderStatus(row.status),
            filled_quantity=_dec(row.filled_quantity),
            filled_price=_dec(row.filled_price) if row.filled_price is not None else None,
            quote_amount=_dec(row.quote_amount) if row.quote_amount is not None else None,
            fee=_dec(row.fee),
            fee_asset=row.fee_asset,
            rejection_reason=row.rejection_reason,
            metadata=row.extra or {},
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        return order


class PositionRepository:
    """CRUD for paper positions."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_open(self) -> list[Position]:
        result = await self._session.execute(
            select(PositionModel).where(PositionModel.status == PositionStatus.OPEN.value)
        )
        return [self._to_domain(r) for r in result.scalars().all()]

    async def list_all(self, limit: int = 100) -> list[Position]:
        result = await self._session.execute(
            select(PositionModel).order_by(PositionModel.opened_at.desc()).limit(limit)
        )
        return [self._to_domain(r) for r in result.scalars().all()]

    async def get_by_position_id(self, position_id: str) -> Position | None:
        result = await self._session.execute(
            select(PositionModel).where(PositionModel.position_id == position_id)
        )
        row = result.scalar_one_or_none()
        return self._to_domain(row) if row is not None else None

    async def save(self, position: Position) -> None:
        """Insert or update position by position_id."""
        result = await self._session.execute(
            select(PositionModel).where(PositionModel.position_id == position.position_id)
        )
        row = result.scalar_one_or_none()
        if row is None:
            self._session.add(
                PositionModel(
                    position_id=position.position_id,
                    symbol=position.symbol,
                    side=position.side.value,
                    status=position.status.value,
                    quantity=position.quantity,
                    entry_price=position.entry_price,
                    stop_loss=position.stop_loss,
                    take_profit=position.take_profit,
                    exit_price=position.exit_price,
                    realized_pnl=position.realized_pnl,
                    extra=position.metadata or None,
                    opened_at=position.opened_at,
                    closed_at=position.closed_at,
                )
            )
        else:
            row.status = position.status.value
            row.quantity = position.quantity
            row.entry_price = position.entry_price
            row.stop_loss = position.stop_loss
            row.take_profit = position.take_profit
            row.exit_price = position.exit_price
            row.realized_pnl = position.realized_pnl
            row.extra = position.metadata or None
            row.closed_at = position.closed_at
        await self._session.flush()

    @staticmethod
    def _to_domain(row: PositionModel) -> Position:
        return Position(
            position_id=row.position_id,
            symbol=row.symbol,
            side=PositionSide(row.side),
            status=PositionStatus(row.status),
            quantity=_dec(row.quantity),
            entry_price=_dec(row.entry_price),
            stop_loss=_dec(row.stop_loss) if row.stop_loss is not None else None,
            take_profit=_dec(row.take_profit) if row.take_profit is not None else None,
            exit_price=_dec(row.exit_price) if row.exit_price is not None else None,
            realized_pnl=_dec(row.realized_pnl) if row.realized_pnl is not None else None,
            opened_at=row.opened_at,
            closed_at=row.closed_at,
            metadata=row.extra or {},
        )


class AccountRepository:
    """Account balance via append-only ``account_snapshots`` (latest wins)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_latest(self) -> AccountSnapshotModel | None:
        result = await self._session.execute(
            select(AccountSnapshotModel).order_by(AccountSnapshotModel.id.desc()).limit(1)
        )
        return result.scalar_one_or_none()

    async def list_recent(self, limit: int = 200) -> list[AccountSnapshotModel]:
        result = await self._session.execute(
            select(AccountSnapshotModel).order_by(AccountSnapshotModel.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def save_snapshot(
        self,
        *,
        quote_balance: Decimal,
        equity: Decimal,
        open_positions: int,
        daily_pnl: Decimal,
    ) -> None:
        self._session.add(
            AccountSnapshotModel(
                quote_balance=quote_balance,
                equity=equity,
                open_positions=open_positions,
                daily_pnl=daily_pnl,
            )
        )
        await self._session.flush()


class TradeLogRepository:
    """Optional audit log helper."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(
        self,
        event_type: str,
        symbol: str,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self._session.add(
            TradeLogModel(
                event_type=event_type,
                symbol=symbol,
                message=message,
                payload=payload,
            )
        )
        await self._session.flush()
