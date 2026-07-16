"""Paper trading loop — collect → signal → risk → PaperBroker.

Simulated / educational only. Never places live exchange orders.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.config.logging import get_logger
from app.config.settings import Settings, get_settings
from app.domain.orders import OrderSide
from app.domain.signals import SignalAction
from app.exchange.binance_rest import BinancePublicClient
from app.execution.paper_broker import get_paper_broker
from app.market.collector import CandleCollector
from app.market.repository import CandleRepository
from app.notifications.telegram import TelegramNotifier
from app.risk.kill_switch import get_kill_switch
from app.risk.manager import RiskManager
from app.storage.database import async_session_factory
from app.storage.models import RiskEventModel, SignalModel
from app.strategies.ema_cross import EmaCrossStrategy

logger = get_logger(__name__)


class TradingLoop:
    """Background paper loop: market data → strategy → risk → PaperBroker."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._last_status: dict[str, Any] = {
            "running": False,
            "last_signal": None,
            "last_error": None,
            "iterations": 0,
        }
        self._notifier = TelegramNotifier.from_settings(self.settings)
        self.kill_switch = get_kill_switch()

    @property
    def is_running(self) -> bool:
        return self._running

    def status(self) -> dict[str, Any]:
        return {
            **self._last_status,
            "running": self._running,
            "bot_enabled_config": self.settings.bot_enabled,
            "trading_enabled": self.settings.trading_enabled,
            "symbol": self.settings.bot_symbol,
            "interval": self.settings.bot_interval,
            "broker": "PaperBroker",
            "mode": "paper",
            "real_trading": False,
            "kill_switch": self.kill_switch.status(),
        }

    async def start(self) -> dict[str, Any]:
        if self._running:
            return {"ok": False, "message": "Trading loop already running"}
        if self.kill_switch.is_active:
            return {
                "ok": False,
                "message": f"Kill switch active: {self.kill_switch.reason}",
            }
        if not self.settings.trading_enabled:
            return {
                "ok": False,
                "message": (
                    "TRADING_ENABLED=false — enable paper trading in .env "
                    "(still never real money)"
                ),
            }
        if self.settings.real_trading_enabled:
            return {
                "ok": False,
                "message": "REAL_TRADING_ENABLED is not supported — set to false",
            }
        self._running = True
        self._task = asyncio.create_task(self._run(), name="paper-trading-loop")
        logger.info("Paper trading loop started")
        await self._notifier.send("🟢 Paper trading loop started (no real money)")
        return {"ok": True, "message": "Paper trading loop started"}

    async def stop(self) -> dict[str, Any]:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self._last_status["running"] = False
        logger.info("Paper trading loop stopped")
        await self._notifier.send("🔴 Paper trading loop stopped")
        return {"ok": True, "message": "Paper trading loop stopped"}

    async def run_once(self) -> dict[str, Any]:
        """Single paper iteration (manual / API tick)."""
        return await self._iteration()

    async def _run(self) -> None:
        poll = max(self.settings.bot_poll_seconds, 5)
        while self._running:
            try:
                if self.kill_switch.is_active:
                    logger.warning("Kill switch active — stopping loop")
                    self._running = False
                    break
                result = await self._iteration()
                self._last_status.update(result)
                self._last_status["iterations"] = (
                    int(self._last_status.get("iterations", 0)) + 1
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Trading loop iteration failed: %s", exc)
                self._last_status["last_error"] = str(exc)
                await self._notifier.send(f"⚠️ Paper loop error: {exc}")
            await asyncio.sleep(poll)

        self._running = False
        self._last_status["running"] = False

    async def _iteration(self) -> dict[str, Any]:
        settings = self.settings
        symbol = settings.bot_symbol.upper()
        interval = settings.bot_interval
        strategy = EmaCrossStrategy(
            fast_period=settings.bot_ema_fast,
            slow_period=settings.bot_ema_slow,
        )
        risk = RiskManager(settings=settings, kill_switch=self.kill_switch)
        exchange = BinancePublicClient(
            base_url=settings.binance_base_url,
            timeout=settings.binance_timeout_seconds,
        )
        factory = async_session_factory()

        try:
            async with factory() as session:
                repo = CandleRepository(session)
                collector = CandleCollector(exchange, repo)
                candles = await collector.collect_and_return_stored(
                    symbol, interval, limit=max(strategy.min_bars + 50, 100)
                )
                if not candles:
                    await session.commit()
                    return {"ok": False, "message": "No candles available"}

                signal = strategy.generate(candles)
                if signal is None:
                    await session.commit()
                    return {
                        "ok": True,
                        "signal": None,
                        "message": "Insufficient data for strategy",
                        "last_error": None,
                    }

                session.add(
                    SignalModel(
                        signal_id=signal.signal_id,
                        symbol=signal.symbol,
                        action=signal.action.value,
                        strength=signal.strength.value,
                        price=signal.price,
                        strategy=signal.strategy,
                        reason=signal.reason,
                        extra=signal.metadata or None,
                    )
                )
                self._last_status["last_signal"] = signal.to_dict()

                mark_price = candles[-1].close
                broker = get_paper_broker(settings)
                positions = await broker.get_positions()
                equity = await broker.get_equity({symbol: mark_price})
                balance = await broker.get_balance()
                daily = await broker.get_daily_pnl()

                stop_orders = await broker.check_stops({symbol: mark_price})

                order_info: dict[str, Any] | None = None
                if signal.action in (SignalAction.BUY, SignalAction.SELL):
                    decision = risk.evaluate(
                        signal,
                        candle=candles[-1],
                        equity=equity,
                        quote_balance=balance,
                        open_positions=positions,
                        daily_pnl=daily,
                    )
                    session.add(
                        RiskEventModel(
                            symbol=signal.symbol,
                            action=signal.action.value,
                            approved=decision.approved,
                            rule_violated=decision.rule_violated,
                            reason=decision.reason,
                            quantity=decision.quantity,
                            payload=decision.to_dict(),
                        )
                    )
                    if decision.approved and decision.quantity > 0:
                        side = (
                            OrderSide.BUY
                            if signal.action == SignalAction.BUY
                            else OrderSide.SELL
                        )
                        order = await broker.submit_order(
                            symbol=symbol,
                            side=side,
                            quantity=decision.quantity,
                            price=mark_price,
                            stop_loss=decision.stop_loss_price,
                            take_profit=decision.take_profit_price,
                        )
                        order_info = {**order.to_dict(), "risk": decision.to_dict()}
                        if order.status.value == "FILLED":
                            await self._notifier.send(
                                f"📄 PAPER {side.value} {symbol} @ {mark_price}\n"
                                f"{signal.reason}"
                            )
                    else:
                        order_info = {
                            "rejected_by_risk": True,
                            **decision.to_dict(),
                        }

                await session.commit()
                return {
                    "ok": True,
                    "signal": signal.to_dict(),
                    "order": order_info,
                    "stop_orders": [o.to_dict() for o in stop_orders],
                    "mark_price": str(mark_price),
                    "last_error": None,
                }
        finally:
            await exchange.close()


_loop: TradingLoop | None = None


def get_trading_loop() -> TradingLoop:
    global _loop
    if _loop is None:
        _loop = TradingLoop()
    return _loop
