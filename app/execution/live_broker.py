"""LiveBroker — places Spot orders on Binance **mainnet** (REAL MONEY).

Only active when:
- EXECUTION_MODE=live
- REAL_TRADING_ENABLED=true
- LIVE_TRADING_ACK=I_UNDERSTAND_RISK
- TRADING_ENABLED=true

Prefer testnet for development. Losses can be permanent.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from uuid import uuid4

from app.config.logging import get_logger
from app.config.settings import Settings, get_settings
from app.domain.orders import Order, OrderSide, OrderStatus, OrderType
from app.domain.positions import Position, PositionSide, PositionStatus
from app.exchange.binance_live_signed import BinanceLiveSignedClient
from app.execution.base import Broker
from app.storage.database import async_session_factory
from app.storage.repositories import (
    AccountRepository,
    OrderRepository,
    PositionRepository,
    TradeLogRepository,
)

logger = get_logger(__name__)

_Q = Decimal("0.00000001")
_ZERO = Decimal("0")


def _q(v: Decimal) -> Decimal:
    return v.quantize(_Q, rounding=ROUND_HALF_UP)


class LiveBroker(Broker):
    """Real-money Spot execution on Binance mainnet."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: BinanceLiveSignedClient | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        if not getattr(self.settings, "is_live_mode", False):
            raise RuntimeError("LiveBroker requires EXECUTION_MODE=live")
        if not self.settings.real_trading_enabled:
            raise RuntimeError("LiveBroker requires REAL_TRADING_ENABLED=true")
        if getattr(self.settings, "live_trading_ack", "") != "I_UNDERSTAND_RISK":
            raise RuntimeError(
                'LiveBroker requires LIVE_TRADING_ACK=I_UNDERSTAND_RISK'
            )
        key = getattr(self.settings, "binance_live_api_key", "") or self.settings.binance_api_key
        secret = (
            getattr(self.settings, "binance_live_api_secret", "")
            or self.settings.binance_api_secret
        )
        self._client = client or BinanceLiveSignedClient(
            api_key=key,
            api_secret=secret,
            base_url=getattr(
                self.settings, "binance_live_base_url", "https://api.binance.com"
            ),
            timeout=self.settings.binance_timeout_seconds,
            real_trading_enabled=self.settings.real_trading_enabled,
            live_trading_ack=getattr(self.settings, "live_trading_ack", ""),
            trading_enabled=self.settings.trading_enabled,
        )
        self._quote = self.settings.paper_quote_asset.upper()
        self._lock = asyncio.Lock()
        self._positions: dict[str, Position] = {}
        self._realized_pnl = _ZERO
        self._loaded = False

    @property
    def name(self) -> str:
        return "LiveBroker"

    async def ensure_loaded(self) -> None:
        if self._loaded:
            return
        async with self._lock:
            if self._loaded:
                return
            factory = async_session_factory()
            async with factory() as session:
                pos_repo = PositionRepository(session)
                acct = AccountRepository(session)
                for p in await pos_repo.list_open():
                    self._positions[p.symbol] = p
                snap = await acct.get_latest()
                if snap is not None:
                    self._realized_pnl = Decimal(str(snap.daily_pnl))
            self._loaded = True
            logger.warning(
                "LiveBroker loaded (REAL MONEY) | open_positions=%s",
                len(self._positions),
            )

    async def get_balance(self) -> Decimal:
        await self.ensure_loaded()
        return await self._client.get_free_balance(self._quote)

    async def get_positions(self) -> list[Position]:
        await self.ensure_loaded()
        async with self._lock:
            return [
                p for p in self._positions.values() if p.status == PositionStatus.OPEN
            ]

    async def get_equity(self, mark_prices: dict[str, Decimal] | None = None) -> Decimal:
        balance = await self.get_balance()
        prices = mark_prices or {}
        equity = balance
        for pos in await self.get_positions():
            mark = prices.get(pos.symbol)
            if mark is None:
                try:
                    mark = await self._client.get_ticker_price(pos.symbol)
                except Exception:
                    mark = pos.entry_price
            equity += _q(pos.quantity * mark)
        return equity

    async def get_daily_pnl(self) -> Decimal:
        await self.ensure_loaded()
        return self._realized_pnl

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
        await self.ensure_loaded()
        symbol = symbol.upper()
        cid = client_order_id or str(uuid4())

        factory = async_session_factory()
        async with factory() as session:
            existing = await OrderRepository(session).get_by_client_order_id(cid)
            if existing is not None:
                return existing

        order = Order(
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=quantity if quantity > 0 else Decimal("0.00000001"),
            price=price,
            client_order_id=cid,
        )
        if quantity <= 0:
            order.mark_rejected("Quantity must be positive")
            await self._persist(order, None)
            return order

        try:
            filters = await self._client.load_symbol_filters(symbol)
            qty = self._client.round_quantity(symbol, quantity, filters)
            if qty <= 0:
                order.mark_rejected("Quantity below exchange min/step")
                await self._persist(order, None)
                return order
            order.quantity = qty

            if side == OrderSide.SELL:
                async with self._lock:
                    pos = self._positions.get(symbol)
                if pos is None or pos.status != PositionStatus.OPEN:
                    order.mark_rejected("No open position to sell")
                    await self._persist(order, None)
                    return order
                if qty > pos.quantity:
                    qty = pos.quantity
                    order.quantity = qty

            raw = await self._client.place_market_order(
                symbol=symbol,
                side=side.value,
                quantity=qty,
                client_order_id=cid,
            )
            fill_price, fill_qty, fee = self._parse_fill(raw, qty)
            quote_spent = Decimal(str(raw.get("cummulativeQuoteQty", "0") or "0"))
            if quote_spent <= 0 and fill_price > 0:
                quote_spent = _q(fill_price * fill_qty)

            quote_after = await self._client.get_free_balance(self._quote)
            if side == OrderSide.BUY and quote_spent > 0:
                quote_before = _q(quote_after + quote_spent)
            elif side == OrderSide.SELL and quote_spent > 0:
                quote_before = _q(quote_after - quote_spent)
            else:
                quote_before = quote_after

            order.mark_filled(fill_price, fill_qty, fee=fee, fee_asset=self._quote)
            order.metadata["exchange"] = "binance_spot_mainnet"
            order.metadata["real_money"] = True
            order.metadata["exchange_order_id"] = str(raw.get("orderId", ""))
            order.metadata["raw_status"] = str(raw.get("status", ""))
            order.metadata["quote_spent"] = str(quote_spent)
            order.metadata["quote_asset"] = self._quote
            order.metadata["quote_free_before"] = str(quote_before)
            order.metadata["quote_free_after"] = str(quote_after)
            order.metadata["quote_delta"] = str(_q(quote_after - quote_before))

            affected: Position | None
            async with self._lock:
                if side == OrderSide.BUY:
                    affected = self._apply_buy(
                        symbol, fill_qty, fill_price, stop_loss, take_profit, cid
                    )
                else:
                    affected = self._apply_sell(symbol, fill_qty, fill_price)

            await self._persist(order, affected)
            logger.warning(
                "LIVE FILL %s %s qty=%s price=%s | %s %s → %s (REAL MONEY)",
                side.value,
                symbol,
                fill_qty,
                fill_price,
                self._quote,
                quote_before,
                quote_after,
            )
            return order
        except Exception as exc:
            order.mark_rejected(f"Live order failed: {exc}")
            await self._persist(order, None)
            logger.exception("Live order error: %s", exc)
            return order

    def _apply_buy(
        self,
        symbol: str,
        qty: Decimal,
        fill_price: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
        cid: str,
    ) -> Position:
        existing = self._positions.get(symbol)
        if existing is not None and existing.status == PositionStatus.OPEN:
            new_qty = existing.quantity + qty
            avg = _q(
                (existing.quantity * existing.entry_price + qty * fill_price) / new_qty
            )
            existing.quantity = new_qty
            existing.entry_price = avg
            if stop_loss is not None:
                existing.stop_loss = stop_loss
            if take_profit is not None:
                existing.take_profit = take_profit
            existing.metadata["last_buy_order_id"] = cid
            return existing
        pos = Position(
            symbol=symbol,
            quantity=qty,
            entry_price=fill_price,
            side=PositionSide.LONG,
            stop_loss=stop_loss,
            take_profit=take_profit,
            metadata={"entry_order_id": cid, "venue": "live_mainnet", "real_money": True},
        )
        self._positions[symbol] = pos
        return pos

    def _apply_sell(self, symbol: str, qty: Decimal, fill_price: Decimal) -> Position | None:
        pos = self._positions.get(symbol)
        if pos is None or pos.status != PositionStatus.OPEN:
            return None
        cost = _q(qty * pos.entry_price)
        proceeds = _q(qty * fill_price)
        pnl = _q(proceeds - cost)
        self._realized_pnl = _q(self._realized_pnl + pnl)
        remaining = pos.quantity - qty
        if remaining <= Decimal("0.00000001"):
            pos.close(fill_price)
            pos.realized_pnl = pnl
        else:
            pos.quantity = remaining
        return pos

    @staticmethod
    def _parse_fill(
        raw: dict[str, Any], fallback_qty: Decimal
    ) -> tuple[Decimal, Decimal, Decimal]:
        fills = raw.get("fills") or []
        if fills:
            total_qty = Decimal("0")
            total_quote = Decimal("0")
            total_fee = Decimal("0")
            for f in fills:
                q = Decimal(str(f.get("qty", "0")))
                p = Decimal(str(f.get("price", "0")))
                total_qty += q
                total_quote += q * p
                total_fee += Decimal(str(f.get("commission", "0")))
            if total_qty > 0:
                return _q(total_quote / total_qty), total_qty, _q(total_fee)
        cq = Decimal(str(raw.get("executedQty", fallback_qty)))
        cqote = Decimal(str(raw.get("cummulativeQuoteQty", "0")))
        price = (
            _q(cqote / cq)
            if cq > 0 and cqote > 0
            else Decimal(str(raw.get("price", "0") or "0"))
        )
        if price <= 0:
            price = Decimal("0")
        return price, cq if cq > 0 else fallback_qty, Decimal("0")

    async def _persist(self, order: Order, position: Position | None) -> None:
        factory = async_session_factory()
        async with factory() as session:
            await OrderRepository(session).save(order)
            if position is not None:
                await PositionRepository(session).save(position)
            bal = Decimal("0")
            try:
                bal = await self._client.get_free_balance(self._quote)
            except Exception:
                pass
            open_n = sum(
                1 for p in self._positions.values() if p.status == PositionStatus.OPEN
            )
            await AccountRepository(session).save_snapshot(
                quote_balance=bal,
                equity=bal,
                open_positions=open_n,
                daily_pnl=self._realized_pnl,
            )
            await TradeLogRepository(session).add(
                event_type=f"LIVE_ORDER_{order.status.value}",
                symbol=order.symbol,
                message=f"LIVE {order.side.value} {order.status.value}",
                payload=order.to_dict(),
            )
            await session.commit()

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

    async def reconcile(self) -> dict[str, Any]:
        bal = await self.get_balance()
        positions = await self.get_positions()
        return {
            "broker": self.name,
            "venue": "binance_spot_mainnet",
            "real_money": True,
            "quote_asset": self._quote,
            "balance": str(bal),
            "realized_pnl": str(self._realized_pnl),
            "open_positions": [p.to_dict() for p in positions],
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "broker": self.name,
            "venue": "binance_spot_mainnet",
            "real_trading": True,
            "real_money": True,
            "quote_asset": self._quote,
            "daily_pnl": str(self._realized_pnl),
        }

    async def close(self) -> None:
        await self._client.close()


_live_singleton: LiveBroker | None = None


def get_live_broker(settings: Settings | None = None) -> LiveBroker:
    global _live_singleton
    if _live_singleton is None:
        _live_singleton = LiveBroker(settings=settings or get_settings())
    return _live_singleton


def reset_live_broker() -> None:
    global _live_singleton
    _live_singleton = None
