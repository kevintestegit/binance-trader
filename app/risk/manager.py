"""Risk manager — evaluates signals **before** any broker interaction.

Evaluation order is fixed and mandatory (see :meth:`RiskManager.evaluate`).
All sizing uses :class:`~decimal.Decimal` with conservative ``ROUND_DOWN``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal

from app.config.settings import Settings, get_settings
from app.domain.candles import Candle
from app.domain.orders import OrderSide
from app.domain.positions import Position, PositionStatus
from app.domain.risk import RiskDecision
from app.domain.signals import Signal, SignalAction
from app.risk.kill_switch import KillSwitch, get_kill_switch

# Quantity quantum (8 dp) — conservative floor for base-asset size
_QTY_QUANT = Decimal("0.00000001")
_PRICE_QUANT = Decimal("0.00000001")


class RiskManager:
    """Pre-trade risk gate for the educational paper-trading platform.

    This class must be consulted **before** any call to a broker. It never
    places orders and never contacts the exchange trading API.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        kill_switch: KillSwitch | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.kill_switch = kill_switch or get_kill_switch()

    def evaluate(
        self,
        signal: Signal,
        *,
        candle: Candle | None,
        equity: Decimal,
        quote_balance: Decimal,
        open_positions: list[Position],
        daily_pnl: Decimal,
        orders_last_hour: int = 0,
        now: datetime | None = None,
        atr_percent: Decimal | None = None,
    ) -> RiskDecision:
        """Evaluate a signal under the mandatory rule order.

        Parameters
        ----------
        signal:
            Strategy signal (BUY / SELL / HOLD).
        candle:
            Reference candle for the signal (may be None → reject).
        equity:
            Current paper equity (quote + mark-to-market).
        quote_balance:
            Free quote balance available for buys.
        open_positions:
            Currently open paper positions.
        daily_pnl:
            Realized paper PnL for the current day (negative = loss).
        orders_last_hour:
            Count of paper orders submitted in the last hour.
        now:
            Clock override for tests (defaults to UTC now).

        Returns
        -------
        RiskDecision
            Always includes ``quantity=Decimal("0")`` when not approved.
        """
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        # 1. Kill switch (maximum priority)
        if self.kill_switch.is_active:
            return RiskDecision.reject(
                reason=f"Kill switch active: {self.kill_switch.reason}",
                rule_violated="kill_switch",
            )

        # 2. TRADING_ENABLED=false
        if not self.settings.trading_enabled:
            return RiskDecision.reject(
                reason="TRADING_ENABLED=false — bot/paper/testnet trading is disabled",
                rule_violated="trading_disabled",
            )

        # 3. Execution mode + live gates
        mode = getattr(self.settings, "execution_mode", "paper")
        if mode not in ("paper", "testnet", "live"):
            return RiskDecision.reject(
                reason="Unknown EXECUTION_MODE — only paper|testnet|live allowed",
                rule_violated="invalid_execution_mode",
            )
        if mode == "live":
            if not self.settings.real_trading_enabled:
                return RiskDecision.reject(
                    reason="Live mode requires REAL_TRADING_ENABLED=true",
                    rule_violated="live_not_armed",
                )
            if getattr(self.settings, "live_trading_ack", "") != "I_UNDERSTAND_RISK":
                return RiskDecision.reject(
                    reason="Live mode requires LIVE_TRADING_ACK=I_UNDERSTAND_RISK",
                    rule_violated="live_ack_missing",
                )
            if not self.settings.trading_enabled:
                return RiskDecision.reject(
                    reason="TRADING_ENABLED=false — live orders blocked",
                    rule_violated="trading_disabled",
                )
        elif self.settings.real_trading_enabled:
            # real flag without live mode is invalid / refused
            return RiskDecision.reject(
                reason=(
                    "REAL_TRADING_ENABLED without EXECUTION_MODE=live is refused. "
                    "Use testnet for fake funds or arm live with full ack."
                ),
                rule_violated="real_trading_misconfigured",
            )

        # 4. HOLD signal
        if signal.action == SignalAction.HOLD:
            return RiskDecision.reject(
                reason="Signal is HOLD — no order",
                rule_violated="signal_hold",
            )

        # 5. Candle absent / not closed / too old
        if candle is None:
            return RiskDecision.reject(
                reason="Reference candle is missing",
                rule_violated="candle_missing",
            )
        if not candle.is_closed:
            return RiskDecision.reject(
                reason="Reference candle is not closed",
                rule_violated="candle_not_closed",
            )
        age = candle.age_seconds(now)
        max_age = self.settings.max_candle_age_seconds
        if max_age > 0 and age > max_age:
            return RiskDecision.reject(
                reason=(f"Reference candle is too old ({age:.0f}s > max {max_age}s)"),
                rule_violated="candle_stale",
            )

        # Price sanity from signal / candle
        price = signal.price if signal.price > 0 else candle.close
        if price <= 0:
            return RiskDecision.reject(
                reason="Invalid reference price",
                rule_violated="invalid_price",
            )
        if equity <= 0:
            return RiskDecision.reject(
                reason="Equity must be positive",
                rule_violated="invalid_equity",
            )

        open_only = [p for p in open_positions if p.status == PositionStatus.OPEN]
        symbol = signal.symbol.upper()

        # 6. Max open positions (applies to new BUY exposure)
        if signal.action == SignalAction.BUY:
            if len(open_only) >= self.settings.max_open_positions:
                return RiskDecision.reject(
                    reason=(
                        f"Max open positions reached "
                        f"({len(open_only)}/{self.settings.max_open_positions})"
                    ),
                    rule_violated="max_open_positions",
                )

        # 7. Daily loss limit
        max_daily_loss = (equity * self.settings.max_daily_loss_percent).quantize(_PRICE_QUANT)
        if daily_pnl < 0 and abs(daily_pnl) >= max_daily_loss:
            return RiskDecision.reject(
                reason=(f"Daily loss limit reached (pnl={daily_pnl}, limit={max_daily_loss})"),
                rule_violated="max_daily_loss",
            )

        # 8. Max orders per hour
        if orders_last_hour >= self.settings.max_orders_per_hour:
            return RiskDecision.reject(
                reason=(
                    f"Max orders per hour reached "
                    f"({orders_last_hour}/{self.settings.max_orders_per_hour})"
                ),
                rule_violated="max_orders_per_hour",
            )

        # 9. No martingale / average down (no second BUY on same symbol)
        if signal.action == SignalAction.BUY:
            if any(p.symbol == symbol for p in open_only):
                return RiskDecision.reject(
                    reason=(f"Martingale / average-down forbidden: already open on {symbol}"),
                    rule_violated="no_martingale",
                )

        # 10. Quantity sizing (Decimal, ROUND_DOWN) + SL/TP (+ optional ATR scale)
        if signal.action == SignalAction.BUY:
            return self._size_buy(
                price=price,
                equity=equity,
                quote_balance=quote_balance,
                atr_percent=atr_percent,
            )

        if signal.action == SignalAction.SELL:
            return self._size_sell(symbol=symbol, open_positions=open_only)

        return RiskDecision.reject(
            reason=f"Unsupported signal action: {signal.action}",
            rule_violated="unsupported_action",
        )

    def _size_buy(
        self,
        *,
        price: Decimal,
        equity: Decimal,
        quote_balance: Decimal,
        atr_percent: Decimal | None = None,
    ) -> RiskDecision:
        pos_pct = self.settings.max_position_percent
        use_atr = bool(getattr(self.settings, "bot_atr_sizing", True))
        ref = getattr(self.settings, "bot_atr_ref_percent", None)
        if use_atr and atr_percent is not None and atr_percent > 0 and ref is not None and ref > 0:
            scale = ref / atr_percent
            if scale > 1:
                scale = Decimal("1")
            if scale < Decimal("0.25"):
                scale = Decimal("0.25")
            pos_pct = (pos_pct * scale).quantize(_PRICE_QUANT)

        max_notional = (equity * pos_pct).quantize(_PRICE_QUANT)
        affordable = min(max_notional, quote_balance)
        if affordable <= 0:
            return RiskDecision.reject(
                reason="Insufficient quote balance",
                rule_violated="insufficient_balance",
            )

        quantity = (affordable / price).quantize(_QTY_QUANT, rounding=ROUND_DOWN)
        if quantity <= 0:
            return RiskDecision.reject(
                reason="Computed quantity is zero after rounding",
                rule_violated="zero_quantity",
            )

        stop = self.compute_stop_loss(price)
        take = self.compute_take_profit(price)
        reason = "Risk checks passed"
        if use_atr and atr_percent is not None and atr_percent > 0:
            reason = f"Risk checks passed (ATR size pos_pct={pos_pct})"
        return RiskDecision.approve(
            quantity=quantity,
            stop_loss_price=stop,
            take_profit_price=take,
            reason=reason,
        )

    def _size_sell(
        self,
        *,
        symbol: str,
        open_positions: list[Position],
    ) -> RiskDecision:
        matching = [p for p in open_positions if p.symbol == symbol]
        if not matching:
            return RiskDecision.reject(
                reason=f"No open position to sell for {symbol}",
                rule_violated="no_position",
            )
        pos = matching[0]
        return RiskDecision.approve(
            quantity=pos.quantity,
            stop_loss_price=None,
            take_profit_price=None,
            reason="Risk checks passed — close position",
        )

    def compute_stop_loss(self, entry_price: Decimal) -> Decimal:
        """Absolute stop-loss price for a long entry."""
        pct = self.settings.stop_loss_percent
        return (entry_price * (Decimal("1") - pct)).quantize(_PRICE_QUANT)

    def compute_take_profit(self, entry_price: Decimal) -> Decimal:
        """Absolute take-profit price for a long entry."""
        pct = self.settings.take_profit_percent
        return (entry_price * (Decimal("1") + pct)).quantize(_PRICE_QUANT)

    # ------------------------------------------------------------------
    # Compatibility helper for Phase 1 PaperBroker scaffolding
    # ------------------------------------------------------------------
    def check_order(
        self,
        *,
        side: OrderSide,
        symbol: str,
        price: Decimal,
        equity: Decimal,
        quote_balance: Decimal,
        open_positions: list[Position],
        daily_pnl: Decimal,
        requested_quantity: Decimal | None = None,
        candle: Candle | None = None,
        orders_last_hour: int = 0,
    ) -> RiskDecision:
        """Adapter: build a synthetic signal and call :meth:`evaluate`.

        When ``requested_quantity`` is set and approved size is larger, the
        decision quantity is capped to the request (still Decimal / ROUND_DOWN).
        """
        action = SignalAction.BUY if side == OrderSide.BUY else SignalAction.SELL
        signal = Signal(
            symbol=symbol,
            action=action,
            price=price,
            strategy="manual",
            reason="check_order adapter",
        )
        # If no candle provided, synthesize a closed candle at `price` so
        # evaluate can proceed (legacy call sites).
        if candle is None:
            from app.domain.candles import Timeframe

            now = datetime.now(timezone.utc)
            candle = Candle(
                symbol=symbol,
                interval=Timeframe.H1,
                open_time=now,
                close_time=now,
                open=price,
                high=price,
                low=price,
                close=price,
                volume=Decimal("0"),
                quote_volume=Decimal("0"),
                trades=0,
                is_closed=True,
            )

        decision = self.evaluate(
            signal,
            candle=candle,
            equity=equity,
            quote_balance=quote_balance,
            open_positions=open_positions,
            daily_pnl=daily_pnl,
            orders_last_hour=orders_last_hour,
        )
        if decision.approved and requested_quantity is not None and requested_quantity > 0:
            if requested_quantity > decision.quantity:
                return RiskDecision.reject(
                    reason="Requested quantity exceeds risk-adjusted max",
                    rule_violated="quantity_exceeds_max",
                )
            return RiskDecision.approve(
                quantity=requested_quantity.quantize(_QTY_QUANT, rounding=ROUND_DOWN),
                stop_loss_price=decision.stop_loss_price,
                take_profit_price=decision.take_profit_price,
                reason=decision.reason,
            )
        return decision
