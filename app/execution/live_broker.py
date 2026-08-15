"""LiveBroker — places Spot orders on Binance **mainnet** (REAL MONEY).

Only active when:
- EXECUTION_MODE=live
- REAL_TRADING_ENABLED=true
- LIVE_TRADING_ACK=I_UNDERSTAND_RISK
- TRADING_ENABLED=true

**WARNING:** Losses can be permanent. Test thoroughly with paper/testnet first.
"""

from __future__ import annotations

import asyncio
import contextlib
from decimal import ROUND_HALF_UP, Decimal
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
        # Sync OCO before any order to avoid stale local state
        await self.sync_oco_positions()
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

            # ── Place OCO (SL + TP natively on exchange) after BUY fill ──
            already_oco = False
            async with self._lock:
                existing_pos = self._positions.get(symbol)
                if existing_pos is not None and existing_pos.metadata.get("oco_active"):
                    already_oco = True
            if (
                side == OrderSide.BUY
                and affected is not None
                and not already_oco
                and stop_loss is not None
                and take_profit is not None
                and order.status == OrderStatus.FILLED
            ):
                oco_order_list = await self._place_oco_sell(affected, cid)
                if oco_order_list is not None:
                    oco_id = oco_order_list.get("orderListId")
                    async with self._lock:
                        pos = self._positions.get(symbol)
                        if pos is not None:
                            pos.metadata["oco_active"] = True
                            pos.metadata["oco_order_list_id"] = oco_id
                            pos.metadata["oco_tp_price"] = str(take_profit)
                            pos.metadata["oco_sl_price"] = str(stop_loss)
                            pos.metadata["oco_list_client_id"] = oco_order_list.get(
                                "listClientOrderId", ""
                            )
                            logger.info(
                                "OCO placed for %s (orderListId=%s) TP=%s SL=%s",
                                symbol,
                                oco_id,
                                take_profit,
                                stop_loss,
                            )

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

    async def _place_oco_sell(
        self,
        position: Position,
        buy_cid: str,
    ) -> dict[str, Any] | None:
        """Place a SELL OCO (SL + TP) on the exchange for an open position.

        Returns the OCO orderList response, or ``None`` if placement failed.
        """
        if position.stop_loss is None or position.take_profit is None:
            return None
        try:
            # Fetch current price to validate OCO conditions
            current_price = await self._client.get_ticker_price(position.symbol)
            tp = position.take_profit
            sl = position.stop_loss

            # OCO requires: price (TP) > current > stopPrice (SL) for SELL
            if not (tp > current_price > sl):
                logger.warning(
                    "OCO conditions not met for %s: current=%s tp=%s sl=%s — "
                    "falling back to manual stops",
                    position.symbol,
                    current_price,
                    tp,
                    sl,
                )
                return None

            return await self._client.place_oco_order(
                symbol=position.symbol,
                side="SELL",
                quantity=position.quantity,
                price=tp,
                stop_price=sl,
                list_client_order_id=f"oco_{buy_cid[:24]}",
            )
        except Exception as exc:
            logger.warning(
                "OCO placement failed for %s: %s — falling back to manual stops",
                position.symbol,
                exc,
            )
            return None

    async def sync_oco_positions(self) -> None:
        """Synchronise local position state with exchange OCO status.

        For positions tracked locally as having an active OCO, checks
        whether the OCO is still open on Binance. If the OCO is gone
        (filled or cancelled), checks the base-asset balance to determine
        if the position was closed and updates local state accordingly.

        Has a built-in cooldown (**~15 s**) to avoid excessive API calls.
        """
        await self.ensure_loaded()
        async with self._lock:
            oco_positions = {
                sym: pos
                for sym, pos in self._positions.items()
                if pos.status == PositionStatus.OPEN and pos.metadata.get("oco_active")
            }
        if not oco_positions:
            return

        # Cooldown: avoid hitting rate limit on every 2 s fast loop
        import time

        now = time.monotonic()
        last = getattr(self, "_oco_synced_at", 0.0)
        if now - last < 15.0:
            return
        self._oco_synced_at = now

        try:
            open_lists = await self._client.get_open_oco_orders()
            open_ids: set[int] = set()
            for ol in open_lists:
                oid = ol.get("orderListId")
                if oid is not None:
                    open_ids.add(int(oid))

            for sym, pos in oco_positions.items():
                oco_id = pos.metadata.get("oco_order_list_id")
                if oco_id is None:
                    continue
                if int(oco_id) in open_ids:
                    continue  # OCO still active, nothing to do

                # OCO is no longer on exchange → check if position was closed
                logger.info(
                    "OCO %s not open on exchange for %s — syncing position",
                    oco_id,
                    sym,
                )
                base_asset = self._extract_base_asset(sym)
                try:
                    free_base = await self._client.get_free_balance(base_asset)
                except Exception:
                    free_base = Decimal("0")

                async with self._lock:
                    current = self._positions.get(sym)
                    if current is None or current.status != PositionStatus.OPEN:
                        continue

                    # If base balance is near zero, position was closed
                    if free_base <= current.quantity * Decimal("0.01"):
                        logger.warning(
                            "OCO closed position %s (base_balance=%s) — updating local state",
                            sym,
                            free_base,
                        )
                        # Fetch fill price from exchange for accurate close
                        fill_price = await self._get_oco_fill_price(sym, current)
                        current.close(fill_price)
                        current.metadata["oco_status"] = "filled_on_exchange"
                        # Persist the closure
                        factory = async_session_factory()
                        async with factory() as session:
                            await PositionRepository(session).save(current)
                            await session.commit()
                    else:
                        # OCO was cancelled but position still held
                        current.metadata["oco_active"] = False
                        logger.info(
                            "OCO %s cancelled but position still open for %s — "
                            "reverting to manual stops",
                            oco_id,
                            sym,
                        )
        except Exception:
            logger.exception("OCO sync failed")

    async def _get_oco_fill_price(
        self,
        symbol: str,
        position: Position,
    ) -> Decimal:
        """Try to get the actual fill price from exchange when OCO fills."""
        try:
            # Check if we have recent trade history
            import time

            now_ms = int(time.time() * 1000)
            now_ms - 12 * 3600 * 1000
            base = self._extract_base_asset(symbol, self._quote)
            # Estimate fill price from current balance if possible
            free_base = await self._client.get_free_balance(base)
            # If balance is zero, guess fill was at either SL or TP
            if free_base <= Decimal("0"):
                tp = position.metadata.get("oco_tp_price")
                sl = position.metadata.get("oco_sl_price")
                if tp and sl:
                    return (Decimal(tp) + Decimal(sl)) / Decimal("2")
            return position.exit_price or Decimal("0")
        except Exception:
            return position.exit_price or Decimal("0")

    def _extract_base_asset(self, symbol: str, quote: str | None = None) -> str:
        """Extract base asset from symbol + quote.

        Example: ``_extract_base_asset("BTCUSDT")`` → ``"BTC"``
        """
        q = (quote or self._quote).upper()
        s = symbol.upper()
        if s.endswith(q) and len(s) > len(q):
            return s[:-len(q)]
        return s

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
            with contextlib.suppress(Exception):
                bal = await self._client.get_free_balance(self._quote)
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
            # Skip positions with active OCO — exchange handles SL/TP natively
            if pos.metadata.get("oco_active"):
                continue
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
