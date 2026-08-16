"""Automated agent loop: market → strategy → risk → broker.

Modes:
- paper: local PaperBroker simulation
- testnet: Binance Spot Testnet (fake funds, real API)
- live: Binance Mainnet (real money — requires triple opt-in)
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from app.agent.brain import StrategyBrain
from app.agent.memory import PerformanceMemory
from app.config.logging import get_logger
from app.config.settings import Settings, get_settings
from app.domain.orders import OrderSide
from app.domain.signals import SignalAction, SignalStrength
from app.exchange.binance_rest import BinancePublicClient
from app.exchange.binance_ws import BinanceWebSocketClient
from app.execution.factory import broker_name, get_active_broker
from app.market.collector import CandleCollector
from app.market.indicators import atr_percent
from app.market.repository import CandleRepository
from app.notifications.telegram import TelegramNotifier
from app.risk.kill_switch import get_kill_switch
from app.risk.manager import RiskManager
from app.services.pair_scorer import pick_best, rank_universe
from app.storage.database import async_session_factory
from app.storage.models import RiskEventModel, SignalModel
from app.storage.repositories import AccountRepository
from app.strategies.base import Strategy
from app.strategies.ema_cross import EmaCrossStrategy

logger = get_logger(__name__)

_STRENGTH_RANK = {
    SignalStrength.WEAK: 1,
    SignalStrength.MODERATE: 2,
    SignalStrength.STRONG: 3,
}
_ZERO = Decimal("0")


class TradingLoop:
    """Background agent: collect → signal → risk → execute (any mode)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._live_feed: deque[dict[str, Any]] = deque(maxlen=100)
        self._thoughts: deque[dict[str, Any]] = deque(maxlen=40)
        self._last_snapshot_ts = 0.0
        self._last_hold_reason: str | None = None
        self._metrics: dict[str, Any] = {
            "iterations": 0,
            "signals_buy": 0,
            "signals_sell": 0,
            "signals_hold": 0,
            "orders_filled": 0,
            "orders_rejected": 0,
            "risk_blocks": 0,
            "filtered_weak": 0,
            "duplicate_skips": 0,
            "wins": 0,
            "losses": 0,
            "stop_hits": 0,
            "tp_hits": 0,
            "realized_pnl": "0",
            "win_rate_pct": None,
            "total_buy_cost": "0",
            "total_sell_proceeds": "0",
            "unrealized_pnl": "0",
            "session_pnl": "0",
        }
        self._last_status: dict[str, Any] = {
            "running": False,
            "last_signal": None,
            "last_decision": None,
            "last_order": None,
            "last_error": None,
            "last_mark_price": None,
            "iterations": 0,
            "thinking": None,
            "performance": None,
        }
        # Session money tracking (quote asset)
        self._session_started_at: str | None = None
        self._initial_quote_balance: Decimal | None = None
        self._initial_equity: Decimal | None = None
        self._total_buy_cost: Decimal = _ZERO
        self._total_sell_proceeds: Decimal = _ZERO
        self._last_purchase: dict[str, Any] | None = None
        self._last_sale: dict[str, Any] | None = None
        self._current_thinking: dict[str, Any] | None = None
        # Avoid re-entering on the same closed bar / same cross
        self._last_action_bar_key: str | None = None
        self._action_bar_keys: set[str] = set()
        self._last_hold_reasons: dict[str, str] = {}
        self._bars_in_position_by_symbol: dict[str, int] = {}
        self._symbol_strategy: dict[str, str] = {}
        self._notifier = TelegramNotifier.from_settings(self.settings)
        self.kill_switch = get_kill_switch()
        # Multi-pair universe ranking (paper)
        self._last_scan_ts: float = 0.0
        self._universe_ranking: list[dict[str, Any]] = []
        self._picked: dict[str, Any] | None = None
        self._bars_in_position: int = 0
        # Autonomous brain + persistent performance memory
        self._memory = PerformanceMemory(
            getattr(self.settings, "agent_memory_path", "data/agent_memory.json")
        )
        self._brain = StrategyBrain(self.settings, self._memory)
        self._watchlist_snapshot: list[str] = []
        # WebSocket real-time prices
        self._ws_client: BinanceWebSocketClient | None = None
        self._stop_check_task: asyncio.Task[None] | None = None
        self._ws_mark_price: Decimal | None = None
        self._ws_prices: dict[str, Decimal] = {}

    def _build_strategy(self, symbol: str | None = None) -> Strategy:
        """Strategy for a symbol: brain selection when autonomous, else EMA baseline."""
        if symbol is not None and bool(getattr(self.settings, "agent_autonomous", True)):
            return self._brain.strategy_for(symbol)
        s = self.settings
        return EmaCrossStrategy(
            fast_period=s.bot_ema_fast,
            slow_period=s.bot_ema_slow,
            trend_period=getattr(s, "bot_trend_period", 50),
            rsi_period=getattr(s, "bot_rsi_period", 14),
            rsi_buy_max=getattr(s, "bot_rsi_buy_max", "68"),
            rsi_sell_min=getattr(s, "bot_rsi_sell_min", "32"),
            min_sep_percent=getattr(s, "bot_min_sep_percent", "0.0004"),
            volume_ma_period=getattr(s, "bot_volume_ma_period", 20),
            use_confirmations=bool(getattr(s, "bot_use_confirmations", True)),
        )

    def _min_strength(self) -> SignalStrength:
        raw = str(getattr(self.settings, "bot_min_signal_strength", "MODERATE")).upper()
        try:
            return SignalStrength(raw)
        except ValueError:
            return SignalStrength.MODERATE

    def _strength_ok(self, strength: SignalStrength) -> bool:
        return _STRENGTH_RANK.get(strength, 0) >= _STRENGTH_RANK.get(self._min_strength(), 2)

    @property
    def is_running(self) -> bool:
        return self._running

    def _push_feed(self, event: str, payload: dict[str, Any]) -> None:
        self._live_feed.appendleft(
            {
                "ts": datetime.now(UTC).isoformat(),
                "event": event,
                **payload,
            }
        )

    def _think(
        self,
        steps: list[str],
        *,
        decision: str,
        summary: str,
        symbol: str | None = None,
    ) -> dict[str, Any]:
        """Record human-readable agent reasoning for the dashboard."""
        thought = {
            "ts": datetime.now(UTC).isoformat(),
            "symbol": (symbol or self.settings.bot_symbol).upper(),
            "interval": self.settings.bot_interval,
            "summary": summary,
            "decision": decision,
            "steps": steps,
            "narrative": " → ".join(steps) if steps else summary,
        }
        self._current_thinking = thought
        self._thoughts.appendleft(thought)
        self._last_status["thinking"] = thought
        self._push_feed(
            "thinking",
            {
                "decision": decision,
                "reason": summary,
                "message": summary,
            },
        )
        return thought

    def live_feed(self, limit: int = 40) -> list[dict[str, Any]]:
        return list(self._live_feed)[:limit]

    def thoughts(self, limit: int = 20) -> list[dict[str, Any]]:
        return list(self._thoughts)[:limit]

    def performance_snapshot(
        self,
        *,
        quote_balance: Decimal | None = None,
        equity: Decimal | None = None,
        unrealized: Decimal | None = None,
    ) -> dict[str, Any]:
        quote = self.settings.paper_quote_asset.upper()
        init_q = self._initial_quote_balance
        init_e = self._initial_equity
        cur_q = quote_balance
        cur_e = equity
        unreal = unrealized if unrealized is not None else _ZERO
        realized = Decimal(str(self._metrics.get("realized_pnl") or "0"))

        session_pnl = None
        if init_e is not None and cur_e is not None:
            session_pnl = cur_e - init_e
        elif init_q is not None and cur_q is not None:
            session_pnl = (cur_q - init_q) + unreal + realized

        return {
            "quote_asset": quote,
            "session_started_at": self._session_started_at,
            "saldo_inicial": str(init_q) if init_q is not None else None,
            "equity_inicial": str(init_e) if init_e is not None else None,
            "saldo_atual": str(cur_q) if cur_q is not None else None,
            "equity_atual": str(cur_e) if cur_e is not None else None,
            "valor_compras": str(self._total_buy_cost),
            "valor_vendas": str(self._total_sell_proceeds),
            "pnl_realizado": str(realized),
            "pnl_nao_realizado": str(unreal),
            "pnl_sessao": str(session_pnl) if session_pnl is not None else None,
            "ultima_compra": self._last_purchase,
            "ultima_venda": self._last_sale,
            "resultado": (
                "lucro"
                if session_pnl is not None and session_pnl > 0
                else "prejuizo"
                if session_pnl is not None and session_pnl < 0
                else "neutro"
                if session_pnl is not None
                else None
            ),
        }

    def status(self) -> dict[str, Any]:
        mode = self.settings.execution_mode
        return {
            **self._last_status,
            "running": self._running,
            "bot_enabled_config": self.settings.bot_enabled,
            "trading_enabled": self.settings.trading_enabled,
            "execution_mode": mode,
            "symbol": self.settings.bot_symbol,
            "interval": self.settings.bot_interval,
            "poll_seconds": self.settings.bot_poll_seconds,
            "broker": broker_name(self.settings),
            "mode": mode,
            "real_trading": mode == "live",
            "real_money": mode == "live" and self.settings.live_orders_armed,
            "venue_note": (
                "Binance Mainnet — REAL MONEY"
                if mode == "live"
                else "Binance Spot Testnet (fake funds)"
                if mode == "testnet"
                else "Local PaperBroker simulation"
            ),
            "metrics": dict(self._metrics),
            "kill_switch": self.kill_switch.status(),
            "strategy": f"ema_cross_{self.settings.bot_ema_fast}_{self.settings.bot_ema_slow}",
            "strategy_mode": (
                "quality_confirmations"
                if getattr(self.settings, "bot_use_confirmations", True)
                else "raw_cross"
            ),
            "min_strength": str(getattr(self.settings, "bot_min_signal_strength", "MODERATE")),
            "filters": {
                "trend_period": getattr(self.settings, "bot_trend_period", 50),
                "rsi_period": getattr(self.settings, "bot_rsi_period", 14),
                "rsi_buy_max": str(getattr(self.settings, "bot_rsi_buy_max", "68")),
                "rsi_sell_min": str(getattr(self.settings, "bot_rsi_sell_min", "32")),
                "sl": str(self.settings.stop_loss_percent),
                "tp": str(self.settings.take_profit_percent),
            },
            "thinking": self._current_thinking,
            "performance": self._last_status.get("performance") or self.performance_snapshot(),
            "universe_enabled": bool(getattr(self.settings, "bot_universe_enabled", True)),
            "selected_symbol": self.settings.bot_symbol,
            "picked": self._picked,
            "universe_top": self._universe_ranking[:10],
            "autonomous": bool(getattr(self.settings, "agent_autonomous", True)),
            "watchlist": list(self._watchlist_snapshot),
            "brain": self._brain.state(),
            "memory": self._memory.to_dict(),
        }

    async def _capture_session_start(self) -> None:
        """Snapshot initial balances when the agent (or first tick) begins."""
        if self._initial_quote_balance is not None:
            return
        broker = get_active_broker(self.settings)
        try:
            bal = await broker.get_balance()
            equity = bal
            if hasattr(broker, "get_equity"):
                try:
                    equity = await broker.get_equity({})
                except Exception:
                    equity = bal
            self._initial_quote_balance = Decimal(str(bal))
            self._initial_equity = Decimal(str(equity))
            self._session_started_at = datetime.now(UTC).isoformat()
            self._push_feed(
                "session_start",
                {
                    "message": (
                        f"Saldo inicial {self.settings.paper_quote_asset} "
                        f"{self._initial_quote_balance} | equity {self._initial_equity}"
                    ),
                    "saldo_inicial": str(self._initial_quote_balance),
                    "equity_inicial": str(self._initial_equity),
                },
            )
        except Exception as exc:
            logger.warning("Could not capture session start balance: %s", exc)

    async def _start_websocket(self, symbols: list[str] | None = None) -> None:
        """Start the WebSocket client for real-time prices.

        Auto-detects testnet/mainnet WebSocket URL based on execution mode.
        Subscribes to the watchlist symbols so multi-pair stop checks and
        mark prices stay current; callbacks index prices by symbol.
        """
        if not bool(getattr(self.settings, "ws_enabled", True)):
            return
        if self._ws_client is not None:
            return

        symbol_list = [s.upper() for s in (symbols or [self.settings.bot_symbol])]
        max_reconnect = getattr(self.settings, "ws_max_reconnect_delay", 60.0)

        # Auto-detect testnet vs mainnet WebSocket URL
        if self.settings.is_testnet_mode:
            ws_url = "wss://testnet.binance.vision:9443"
        else:
            ws_url = getattr(self.settings, "ws_base_url", "wss://stream.binance.com:9443")

        self._ws_client = BinanceWebSocketClient(
            symbols=symbol_list,
            base_url=ws_url,
            max_reconnect_delay=max_reconnect,
        )

        # Callback: store per-symbol marks (supports watchlist rotation)
        def _on_price(sym: str, price: Decimal) -> None:
            key = sym.upper()
            self._ws_prices[key] = price
            if key == self.settings.bot_symbol.upper():
                self._ws_mark_price = price

        self._ws_client.add_callback(_on_price)
        await self._ws_client.start()

        # Wait briefly for the first price of the primary symbol
        for _ in range(10):
            p = await self._ws_client.get_price(symbol_list[0])
            if p is not None:
                self._ws_prices[symbol_list[0]] = p
                if symbol_list[0] == self.settings.bot_symbol.upper():
                    self._ws_mark_price = p
                logger.info(
                    "WebSocket initial price %s = %s (url=%s, syms=%s)",
                    symbol_list[0],
                    p,
                    ws_url,
                    len(symbol_list),
                )
                break
            await asyncio.sleep(0.3)

    async def _ensure_ws_symbols(self, symbols: list[str]) -> None:
        """Keep WS subscriptions in sync with the watchlist (rate: on change)."""
        if not bool(getattr(self.settings, "ws_enabled", True)):
            return
        desired = sorted({s.upper() for s in symbols if s})
        current = sorted(set(self._ws_client.subscribed_symbols)) if self._ws_client else []
        if current == desired:
            return
        logger.info("Watchlist changed %s → %s — restarting WebSocket", current, desired)
        await self._stop_websocket()
        await self._start_websocket(desired)
        if self._running and self._stop_check_task is None:
            self._stop_check_task = asyncio.create_task(
                self._run_stop_check_loop(), name="stop-check-ws"
            )

    async def _stop_websocket(self) -> None:
        """Stop the WebSocket client."""
        if self._stop_check_task is not None:
            self._stop_check_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._stop_check_task
            self._stop_check_task = None
        if self._ws_client is not None:
            await self._ws_client.stop()
            self._ws_client = None

    async def _run_stop_check_loop(self) -> None:
        """Fast loop (every ~2s) checking stops using WebSocket prices.

        This runs between main iterations so that stop-loss/take-profit
        is triggered promptly instead of waiting for the next candle close.

        Records metrics directly since the main ``_iteration()`` will not
        process these stops (the position will already be closed by then).
        """
        while self._running:
            try:
                if self.kill_switch.is_active:
                    break
                prices = {s: p for s, p in self._ws_prices.items() if p is not None}
                if prices:
                    broker = get_active_broker(self.settings)
                    if hasattr(broker, "check_stops"):
                        stops = await broker.check_stops(prices)
                        # Sync OCO positions in fast loop (no-op on brokers without OCO)
                        if hasattr(broker, "sync_oco_positions"):
                            await broker.sync_oco_positions()
                        for so in stops:
                            self._metrics["orders_filled"] = (
                                int(self._metrics.get("orders_filled", 0)) + 1
                            )
                            meta = getattr(so, "metadata", None) or {}
                            reason = str(meta.get("trigger", "SL/TP"))
                            rpnl = meta.get("realized_pnl")
                            if reason == "take_profit":
                                self._metrics["tp_hits"] = int(self._metrics.get("tp_hits", 0)) + 1
                                self._metrics["wins"] = int(self._metrics.get("wins", 0)) + 1
                            elif reason == "stop_loss":
                                self._metrics["stop_hits"] = (
                                    int(self._metrics.get("stop_hits", 0)) + 1
                                )
                                self._metrics["losses"] = int(self._metrics.get("losses", 0)) + 1
                            self._record_outcome(so.symbol, rpnl)
                            self._push_feed(
                                "fast_stop",
                                {
                                    "symbol": so.symbol,
                                    "side": so.side.value
                                    if hasattr(so.side, "value")
                                    else str(so.side),
                                    "price": str(so.filled_price) if so.filled_price else "?",
                                    "reason": reason,
                                    "pnl": str(rpnl) if rpnl is not None else None,
                                    "source": "websocket",
                                },
                            )
                            logger.info("Fast stop triggered: %s — %s", reason, so.symbol)
            except Exception as exc:
                logger.debug("Fast stop check error: %s", exc)
            await asyncio.sleep(2.0)

    def _record_outcome(self, symbol: str, rpnl: Any) -> None:
        """Feed the performance memory when a position closes with known PnL."""
        if rpnl is None:
            return
        try:
            strat = self._symbol_strategy.get(
                symbol.upper()
            ) or self._memory.strategy_for_symbol(symbol)
            if strat:
                self._memory.record_outcome(symbol, strat, Decimal(str(rpnl)))
        except Exception as exc:
            logger.debug("memory record failed for %s: %s", symbol, exc)

    async def start(self) -> dict[str, Any]:
        if self._running:
            return {"ok": False, "message": "Agent loop already running"}
        if self.kill_switch.is_active:
            return {
                "ok": False,
                "message": f"Kill switch active: {self.kill_switch.reason}",
            }
        if not self.settings.trading_enabled:
            return {
                "ok": False,
                "message": "TRADING_ENABLED=false — set true in .env to run the agent",
            }
        if self.settings.execution_mode == "live":
            if not self.settings.live_orders_armed:
                return {
                    "ok": False,
                    "message": (
                        "Live mode not armed. Need EXECUTION_MODE=live, "
                        "TRADING_ENABLED=true, REAL_TRADING_ENABLED=true, "
                        "LIVE_TRADING_ACK=I_UNDERSTAND_RISK and live API keys."
                    ),
                }
            key = (
                getattr(self.settings, "binance_live_api_key", "") or self.settings.binance_api_key
            )
            secret = (
                getattr(self.settings, "binance_live_api_secret", "")
                or self.settings.binance_api_secret
            )
            if not key or not secret:
                return {
                    "ok": False,
                    "message": "Live mode needs BINANCE_LIVE_API_KEY and BINANCE_LIVE_API_SECRET",
                }
        elif self.settings.real_trading_enabled:
            return {
                "ok": False,
                "message": "REAL_TRADING_ENABLED only with EXECUTION_MODE=live (or disable it)",
            }
        if self.settings.is_testnet_mode and (
            not self.settings.binance_api_key or not self.settings.binance_api_secret
        ):
            return {
                "ok": False,
                "message": (
                    "Testnet mode needs BINANCE_API_KEY and BINANCE_API_SECRET "
                    "from https://testnet.binance.vision"
                ),
            }

        # Reset session accounting on each start
        self._initial_quote_balance = None
        self._initial_equity = None
        self._session_started_at = None
        self._total_buy_cost = _ZERO
        self._total_sell_proceeds = _ZERO
        self._last_purchase = None
        self._last_sale = None
        await self._capture_session_start()

        # Start WebSocket for real-time prices
        await self._start_websocket()

        self._running = True
        self._task = asyncio.create_task(self._run(), name="agent-trading-loop")
        # Fast stop-check loop between iterations
        self._stop_check_task = asyncio.create_task(
            self._run_stop_check_loop(), name="stop-check-ws"
        )
        is_real = self.settings.execution_mode == "live" and self.settings.live_orders_armed
        msg = (
            f"Agent started | mode={self.settings.execution_mode} | "
            f"broker={broker_name(self.settings)} | real_money={str(is_real).lower()} | "
            f"saldo_inicial={self._initial_quote_balance}"
        )
        logger.info(msg)
        self._push_feed("agent_start", {"message": msg})
        self._think(
            [
                f"Iniciando no par {self.settings.bot_symbol} {self.settings.bot_interval}",
                f"Modo {self.settings.execution_mode}",
                f"Saldo inicial livre: {self._initial_quote_balance} {self.settings.paper_quote_asset}",
                "Vou coletar candles, calcular EMA/RSI e só operar com confirmações",
            ],
            decision="START",
            summary="Agente ligado — aguardando setup de qualidade",
        )
        await self._notifier.send(f"🟢 {msg}")
        return {
            "ok": True,
            "message": msg,
            "execution_mode": self.settings.execution_mode,
            "saldo_inicial": str(self._initial_quote_balance)
            if self._initial_quote_balance is not None
            else None,
        }

    async def stop(self) -> dict[str, Any]:
        self._running = False
        await self._stop_websocket()
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None
        self._last_status["running"] = False
        self._push_feed("agent_stop", {"message": "Agent stopped"})
        logger.info("Agent loop stopped")
        await self._notifier.send("🔴 Agent loop stopped")
        return {"ok": True, "message": "Agent loop stopped"}

    async def run_once(self) -> dict[str, Any]:
        return await self._iteration()

    async def rescan_universe(self, *, force: bool = False) -> list[dict[str, Any]]:
        """Rank top USDT pairs; optionally switch bot_symbol (selective micro-BT > 0)."""
        import time

        settings = self.settings
        if not bool(getattr(settings, "bot_universe_enabled", True)):
            return self._universe_ranking
        scan_min = max(1, int(getattr(settings, "bot_scan_minutes", 15)))
        now = time.time()
        if not force and self._last_scan_ts and (now - self._last_scan_ts) < scan_min * 60:
            return self._universe_ranking

        market_url = settings.market_data_base_url
        exchange = BinancePublicClient(
            base_url=market_url,
            timeout=settings.binance_timeout_seconds,
        )
        try:
            scores = await rank_universe(exchange, settings=settings, concurrency=5)
        finally:
            await exchange.close()

        self._last_scan_ts = now
        self._universe_ranking = [p.to_dict() for p in scores]
        best = pick_best(scores)
        broker = get_active_broker(settings)
        open_pos: list[Any] = []
        try:
            open_pos = await broker.get_positions()
        except Exception:
            open_pos = []

        if best is None:
            self._picked = {
                "symbol": None,
                "eligible": False,
                "reason": "no pair with micro_bt>0 and score gate",
            }
            self._push_feed(
                "universe",
                {
                    "message": "Universo fraco — nenhum par elegível (seletivo)",
                    "top": self._universe_ranking[:5],
                },
            )
            self._think(
                [
                    f"Scan top {getattr(settings, 'bot_universe_size', 20)} USDT",
                    "Nenhum par com micro-backtest > 0 e score mínimo",
                    "Não opero até o próximo scan",
                ],
                decision="UNIVERSE_SKIP",
                summary="Sem par elegível no universo",
            )
            return self._universe_ranking

        # Keep current symbol if we still hold it
        held = {p.symbol.upper() for p in open_pos}
        if held and settings.bot_symbol.upper() in held:
            self._picked = {
                **best.to_dict(),
                "held": True,
                "reason": f"posição aberta em {settings.bot_symbol} — sem flip",
            }
            return self._universe_ranking

        prev = settings.bot_symbol.upper()
        settings.bot_symbol = best.symbol
        self._picked = best.to_dict()
        msg = (
            f"Par escolhido {best.symbol} score={best.score:.1f} "
            f"micro_bt={best.micro_return_pct}% (era {prev})"
        )
        logger.info(msg)
        self._push_feed(
            "universe_pick",
            {
                "message": msg,
                "symbol": best.symbol,
                "score": best.score,
                "micro_return_pct": str(best.micro_return_pct),
            },
        )
        self._think(
            [
                f"Scan top {getattr(settings, 'bot_universe_size', 20)} USDT por volume",
                f"Melhor elegível: {best.symbol} (score {best.score:.1f})",
                f"Micro-backtest {best.micro_return_pct}% > 0 (seletivo)",
                f"Operando {best.symbol} {settings.bot_interval}",
            ],
            decision="UNIVERSE_PICK",
            summary=msg,
        )
        return self._universe_ranking

    async def _watchlist(self) -> list[str]:
        """Symbols to trade this iteration: top eligible pairs + held positions.

        Universe disabled → legacy single configured symbol. Held positions
        are always included so stops/exits keep being checked even if a pair
        drops out of the ranking.
        """
        settings = self.settings
        held: set[str] = set()
        try:
            broker = get_active_broker(settings)
            held = {p.symbol.upper() for p in await broker.get_positions()}
        except Exception:
            held = set()

        if not bool(getattr(settings, "bot_universe_enabled", True)):
            base = [settings.bot_symbol.upper()]
        else:
            size = max(1, int(getattr(settings, "agent_watchlist_size", 3)))
            eligible = [
                str(p.get("symbol")).upper()
                for p in self._universe_ranking
                if p.get("eligible") and p.get("symbol")
            ]
            base = eligible[:size] or [settings.bot_symbol.upper()]

        merged: list[str] = []
        for sym in [*base, *sorted(held)]:
            if sym and sym not in merged:
                merged.append(sym)
        self._watchlist_snapshot = merged
        return merged

    def force_brain_review(self, symbols: list[str] | None = None) -> int:
        """Queue a strategy review (next iteration picks it up)."""
        target = [s.upper() for s in (symbols or self._watchlist_snapshot or [])]
        if not target:
            target = [self.settings.bot_symbol.upper()]
        for sym in target:
            self._brain.force_review(sym)
        return len(target)

    @staticmethod
    def _interval_seconds(interval: str) -> int:
        mapping = {
            "1m": 60,
            "3m": 180,
            "5m": 300,
            "15m": 900,
            "30m": 1800,
            "1h": 3600,
            "2h": 7200,
            "4h": 14400,
            "1d": 86400,
        }
        return mapping.get(interval, 60)

    def _sleep_seconds(self) -> float:
        """Realtime: wake near candle close; always keep a tight max delay."""
        poll = max(int(self.settings.bot_poll_seconds), 3)
        if not getattr(self.settings, "bot_realtime", True):
            return float(poll)
        import time

        sec = self._interval_seconds(self.settings.bot_interval)
        now = time.time()
        # Next candle boundary + 1.2s so exchange can finalize the closed bar
        next_close = (int(now) // sec + 1) * sec + 1.2
        until = next_close - now
        # Also cap so stops/account refresh stay snappy (esp. 1h/4h charts)
        return float(max(3.0, min(until, float(poll), 30.0)))

    async def _run(self) -> None:
        logger.info(
            "Realtime agent loop online | symbol=%s interval=%s poll≈%ss mode=%s",
            self.settings.bot_symbol,
            self.settings.bot_interval,
            self.settings.bot_poll_seconds,
            self.settings.execution_mode,
        )
        while self._running:
            try:
                if self.kill_switch.is_active:
                    logger.warning("Kill switch active — stopping agent")
                    self._running = False
                    break
                result = await self._iteration()
                self._last_status.update({k: v for k, v in result.items() if k != "thinking"})
                if result.get("thinking"):
                    self._last_status["thinking"] = result["thinking"]
                if result.get("performance"):
                    self._last_status["performance"] = result["performance"]
                self._metrics["iterations"] = int(self._metrics.get("iterations", 0)) + 1
                self._last_status["iterations"] = self._metrics["iterations"]
                self._last_status["running"] = True
                self._last_status["realtime"] = True
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Agent iteration failed: %s", exc)
                self._last_status["last_error"] = str(exc)
                self._push_feed("error", {"message": str(exc)})
                self._think(
                    [f"Erro no ciclo: {exc}", "Re-tentando no próximo wake…"],
                    decision="ERROR",
                    summary=str(exc),
                )
                with contextlib.suppress(Exception):
                    await self._notifier.send(f"⚠️ Agent error: {exc}")
                await asyncio.sleep(5)
                continue
            await asyncio.sleep(self._sleep_seconds())

        self._running = False
        self._last_status["running"] = False

    async def _iteration(self) -> dict[str, Any]:
        settings = self.settings
        # Rank / pick pair before trading (selective: micro-BT > 0)
        if bool(getattr(settings, "bot_universe_enabled", True)):
            try:
                await self.rescan_universe(force=False)
            except Exception as exc:
                logger.warning("Universe scan failed: %s", exc)
                self._push_feed("universe_error", {"message": str(exc)})

        # If selective universe found nobody eligible, fallback to bot_symbol
        # instead of skipping — the strategy can still produce signals on the
        # configured pair even when no pair passes the micro-BT gate.
        if (
            bool(getattr(settings, "bot_universe_enabled", True))
            and self._picked is not None
            and self._picked.get("symbol") is None
            and self._picked.get("eligible") is False
        ):
            self._last_action_bar_key = None
            logger.info(
                "Universe fallback → using configured symbol %s",
                settings.bot_symbol,
            )
            self._think(
                [
                    "Universo seletivo sem par elegível",
                    f"Usando símbolo configurado: {settings.bot_symbol} (fallback)",
                ],
                decision="UNIVERSE_FALLBACK",
                summary=f"Fallback para {settings.bot_symbol} — sem par elegível no universo",
            )
            self._push_feed(
                "universe_fallback",
                {
                    "symbol": settings.bot_symbol,
                    "message": f"Fallback: usando {settings.bot_symbol} (universo sem par elegível)",
                    "top": self._universe_ranking[:5],
                },
            )

        symbols = await self._watchlist()
        await self._ensure_ws_symbols(symbols)

        exchange = BinancePublicClient(
            base_url=settings.market_data_base_url,
            timeout=settings.binance_timeout_seconds,
        )
        factory = async_session_factory()
        broker = get_active_broker(settings)
        risk = RiskManager(settings=settings, kill_switch=self.kill_switch)

        try:
            # Periodic balance snapshot (~1/min) for the equity curve
            if time.time() - self._last_snapshot_ts >= 60:
                self._last_snapshot_ts = time.time()
                try:
                    async with factory() as snap_session:
                        snap_balance = await broker.get_balance()
                        await AccountRepository(snap_session).save_snapshot(
                            quote_balance=snap_balance,
                            equity=snap_balance,
                            open_positions=len(await broker.get_positions()),
                            daily_pnl=Decimal("0"),
                        )
                        await snap_session.commit()
                except Exception as exc:
                    logger.warning("Balance snapshot failed: %s", exc)

            await self._capture_session_start()

            per_symbol: list[dict[str, Any]] = []
            async with factory() as session:
                for symbol in symbols:
                    try:
                        res = await self._process_symbol(symbol, session, exchange, broker, risk)
                    except Exception as exc:
                        logger.exception("Symbol cycle failed for %s: %s", symbol, exc)
                        self._push_feed(
                            "symbol_error", {"symbol": symbol, "message": str(exc)}
                        )
                        res = {"ok": False, "symbol": symbol, "last_error": str(exc)}
                    per_symbol.append(res)
                await session.commit()

            any_ok = any(r.get("ok") for r in per_symbol)
            last_ok: dict[str, Any] = (
                next((r for r in reversed(per_symbol) if r.get("ok")), {})
                if per_symbol
                else {}
            )
            result: dict[str, Any] = {
                "ok": any_ok,
                "watchlist": symbols,
                "symbols": per_symbol,
            }
            result.update({k: v for k, v in last_ok.items() if k not in ("ok", "symbol")})
            if not any_ok and per_symbol:
                result["last_error"] = per_symbol[-1].get("last_error")
            return result
        finally:
            await exchange.close()

    async def _process_symbol(
        self,
        symbol: str,
        session: Any,
        exchange: BinancePublicClient,
        broker: Any,
        risk: RiskManager,
    ) -> dict[str, Any]:
        """Full decision pipeline for ONE symbol: collect → brain → signal → risk → fill."""
        settings = self.settings
        interval = settings.bot_interval
        repo = CandleRepository(session)
        collector = CandleCollector(exchange, repo)
        # Need enough history for trend EMA + RSI confirmations of any candidate
        baseline = self._build_strategy()
        limit = max(baseline.min_bars + 80, 220)
        steps: list[str] = [
            f"Analisando {symbol} no timeframe {interval}",
            f"Coletando até {limit} candles da Binance…",
        ]
        candles = await collector.collect_and_return_stored(symbol, interval, limit=limit)
        if not candles:
            self._push_feed("no_candles", {"symbol": symbol})
            self._think(
                [*steps, "Sem candles — não consigo decidir"],
                decision="WAIT",
                summary="Sem dados de mercado",
                symbol=symbol,
            )
            return {"ok": False, "symbol": symbol, "message": "No candles available", "last_error": None}

        # Prefer last *closed* bar for risk reference
        closed = [c for c in candles if c.is_closed]
        ref_candle = closed[-1] if closed else candles[-1]
        steps.append(
            f"Histórico ok: {len(candles)} barras "
            f"(fechadas={len(closed)}), último close={ref_candle.close}"
        )

        # Autonomous brain: periodic strategy review for this symbol
        if bool(getattr(settings, "agent_autonomous", True)) and self._brain.review_due(symbol):
            try:
                entry = self._brain.review(symbol, list(candles))
                if entry:
                    self._push_feed(
                        "brain_review",
                        {
                            "symbol": symbol,
                            "message": f"Revisão de estratégia: {entry['chosen']} — {entry['reason']}",
                            "review": entry,
                        },
                    )
                    if entry.get("switched"):
                        self._think(
                            [
                                f"Revisão autônoma de estratégia em {symbol}",
                                f"Desafiante venceu: {entry['chosen']} (era {entry['previous']})",
                                entry["reason"],
                            ],
                            decision="BRAIN_SWITCH",
                            summary=f"{symbol}: estratégia → {entry['chosen']}",
                            symbol=symbol,
                        )
                        with contextlib.suppress(Exception):
                            await self._notifier.send(
                                f"🧠 {symbol}: estratégia {entry['previous']} → {entry['chosen']}"
                            )
            except Exception as exc:
                logger.warning("Brain review failed for %s: %s", symbol, exc)

        strategy = self._build_strategy(symbol)
        signal = strategy.generate(candles)
        if signal is None:
            self._push_feed("warmup", {"message": "Insufficient data", "symbol": symbol})
            self._think(
                [*steps, "Dados insuficientes para os indicadores (warmup)"],
                decision="WARMUP",
                summary="Aquecendo indicadores — ainda sem sinal",
                symbol=symbol,
            )
            return {
                "ok": True,
                "symbol": symbol,
                "signal": None,
                "message": "Insufficient data for strategy",
                "last_error": None,
            }

        steps.append(
            f"Estratégia ativa {strategy.name}: sinal bruto {signal.action.value} "
            f"({signal.strength.value}) — {signal.reason}"
        )

        if signal.action == SignalAction.BUY:
            self._metrics["signals_buy"] = int(self._metrics["signals_buy"]) + 1
        elif signal.action == SignalAction.SELL:
            self._metrics["signals_sell"] = int(self._metrics["signals_sell"]) + 1
        else:
            self._metrics["signals_hold"] = int(self._metrics["signals_hold"]) + 1

        if signal.action == SignalAction.HOLD:
            # Persist HOLD only when the decision reason changes per symbol,
            # otherwise every candle floods the signals table.
            if signal.reason != self._last_hold_reasons.get(symbol):
                self._last_hold_reasons[symbol] = signal.reason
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
        else:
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
        self._push_feed(
            "signal",
            {
                "symbol": symbol,
                "action": signal.action.value,
                "strength": signal.strength.value,
                "price": str(signal.price),
                "reason": signal.reason,
                "strategy": signal.strategy,
            },
        )

        # Use WebSocket real-time price if available (more current than last close)
        mark_price = self._ws_prices.get(symbol) or candles[-1].close
        self._last_status["last_mark_price"] = str(mark_price)

        positions = await broker.get_positions()
        if hasattr(broker, "get_equity"):
            equity = await broker.get_equity({symbol: mark_price})
        else:
            equity = await broker.get_balance()
        balance = await broker.get_balance()
        daily = (
            await broker.get_daily_pnl()
            if hasattr(broker, "get_daily_pnl")
            else Decimal("0")
        )

        # Unrealized on open positions (live marks where known)
        unreal = Decimal("0")
        for p in positions:
            mark = self._ws_prices.get(p.symbol.upper()) or (
                mark_price if p.symbol.upper() == symbol else p.entry_price
            )
            try:
                u = p.unrealized_pnl(mark)
                if u is not None:
                    unreal += Decimal(str(u))
            except Exception:
                with contextlib.suppress(Exception):
                    unreal += (mark - p.entry_price) * p.quantity
        self._metrics["unrealized_pnl"] = str(unreal)
        steps.append(
            f"Conta: livre={balance} {settings.paper_quote_asset} · "
            f"equity={equity} · posições abertas={len(positions)} · "
            f"PnL não realizado≈{unreal}"
        )

        stop_orders = []
        # Time-stop: count bars while holding this symbol
        pos_here = [p for p in positions if p.symbol.upper() == symbol]
        if pos_here:
            self._bars_in_position_by_symbol[symbol] = (
                self._bars_in_position_by_symbol.get(symbol, 0) + 1
            )
        else:
            self._bars_in_position_by_symbol[symbol] = 0
        time_stop = int(getattr(settings, "bot_time_stop_bars", 0) or 0)
        if (
            time_stop > 0
            and pos_here
            and self._bars_in_position_by_symbol.get(symbol, 0) >= time_stop
            and hasattr(broker, "submit_order")
        ):
            try:
                p0 = pos_here[0]
                bars_held = self._bars_in_position_by_symbol.get(symbol, 0)
                to = await broker.submit_order(
                    symbol=symbol,
                    side=OrderSide.SELL,
                    quantity=p0.quantity,
                    price=mark_price,
                )
                stop_orders.append(to)
                self._bars_in_position_by_symbol[symbol] = 0
                self._push_feed(
                    "time_stop",
                    {
                        "symbol": symbol,
                        "message": f"Time-stop {time_stop} bars → SELL {symbol}",
                        "bars": bars_held,
                    },
                )
                steps.append(f"Time-stop: saí após {time_stop} barras")
            except Exception as exc:
                logger.warning("time-stop failed: %s", exc)

        if hasattr(broker, "check_stops"):
            stop_orders = list(stop_orders) + list(
                await broker.check_stops({symbol: mark_price})
            )
            if hasattr(broker, "sync_oco_positions"):
                await broker.sync_oco_positions()
            for so in stop_orders:
                self._metrics["orders_filled"] = int(self._metrics["orders_filled"]) + 1
                smeta = getattr(so, "metadata", None) or {}
                reason = str(
                    smeta.get("trigger")
                    or smeta.get("stop_reason")
                    or smeta.get("reason")
                    or "SL/TP"
                )
                rpnl = smeta.get("realized_pnl")
                if reason == "take_profit":
                    self._metrics["tp_hits"] = int(self._metrics["tp_hits"]) + 1
                    self._metrics["wins"] = int(self._metrics["wins"]) + 1
                elif reason == "stop_loss":
                    self._metrics["stop_hits"] = int(self._metrics["stop_hits"]) + 1
                    self._metrics["losses"] = int(self._metrics["losses"]) + 1
                elif rpnl is not None:
                    try:
                        pnl_d = Decimal(str(rpnl))
                        if pnl_d >= 0:
                            self._metrics["wins"] = int(self._metrics["wins"]) + 1
                        else:
                            self._metrics["losses"] = int(self._metrics["losses"]) + 1
                    except Exception:
                        pass
                self._record_outcome(so.symbol, rpnl)
                self._push_feed(
                    "stop_exit",
                    {
                        "symbol": so.symbol,
                        "side": getattr(so.side, "value", str(so.side)),
                        "price": str(so.filled_price),
                        "reason": reason,
                        "pnl": str(rpnl) if rpnl is not None else None,
                    },
                )

        # Refresh realized PnL / win rate snapshot
        if hasattr(broker, "get_daily_pnl"):
            try:
                rp = await broker.get_daily_pnl()
                self._metrics["realized_pnl"] = str(rp)
                win_count = int(self._metrics.get("wins", 0))
                loss_count = int(self._metrics.get("losses", 0))
                tot = win_count + loss_count
                self._metrics["win_rate_pct"] = (
                    round(100.0 * win_count / tot, 1) if tot > 0 else None
                )
            except Exception:
                pass

        order_info: dict[str, Any] | None = None
        decision_info: dict[str, Any] | None = None

        actionable = signal.action in (SignalAction.BUY, SignalAction.SELL)

        final_decision = "HOLD"
        final_summary = signal.reason

        # Quality gate: minimum strength
        if actionable and not self._strength_ok(signal.strength):
            self._metrics["filtered_weak"] = int(self._metrics["filtered_weak"]) + 1
            msg = (
                f"Força {signal.strength.value} < mínimo "
                f"{self._min_strength().value} — ignoro o trade"
            )
            steps.append(msg)
            self._push_feed(
                "filtered",
                {
                    "symbol": symbol,
                    "reason": msg,
                    "action": signal.action.value,
                },
            )
            actionable = False
            final_decision = "SKIP_WEAK"
            final_summary = msg

        # Anti-duplicate: same bar + action already traded
        bar_key = None
        if actionable:
            bar_ts = (signal.metadata or {}).get(
                "bar_open_time"
            ) or ref_candle.open_time.isoformat()
            bar_key = f"{symbol}:{signal.action.value}:{bar_ts}"
            if bar_key in self._action_bar_keys or bar_key == self._last_action_bar_key:
                self._metrics["duplicate_skips"] = int(self._metrics["duplicate_skips"]) + 1
                msg = "Mesmo candle já operado — evito duplicar"
                steps.append(msg)
                self._push_feed(
                    "skip_duplicate",
                    {"symbol": symbol, "reason": msg, "key": bar_key},
                )
                actionable = False
                final_decision = "SKIP_DUP"
                final_summary = msg

        if actionable:
            steps.append("Sinal acionável — consultando risk manager…")
            atr_p = atr_percent(
                candles,
                int(getattr(settings, "bot_atr_period", 14)),
            )
            decision = risk.evaluate(
                signal,
                candle=ref_candle,
                equity=equity,
                quote_balance=balance,
                open_positions=positions,
                daily_pnl=daily,
                atr_percent=atr_p,
            )
            decision_info = decision.to_dict()
            self._last_status["last_decision"] = decision_info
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
            self._push_feed(
                "risk",
                {
                    "symbol": symbol,
                    "approved": decision.approved,
                    "reason": decision.reason,
                    "quantity": str(decision.quantity),
                    "rule": decision.rule_violated,
                },
            )

            if decision.approved and decision.quantity > 0:
                side = (
                    OrderSide.BUY if signal.action == SignalAction.BUY else OrderSide.SELL
                )
                notional = decision.quantity * mark_price
                steps.append(
                    f"Risk OK · qty={decision.quantity} · "
                    f"valor≈{notional} {settings.paper_quote_asset} · "
                    f"SL={decision.stop_loss_price} TP={decision.take_profit_price}"
                )
                steps.append(f"Enviando ordem {side.value} MARKET ({strategy.name})…")
                order = await broker.submit_order(
                    symbol=symbol,
                    side=side,
                    quantity=decision.quantity,
                    price=mark_price,
                    stop_loss=decision.stop_loss_price,
                    take_profit=decision.take_profit_price,
                )
                order_info = {
                    **order.to_dict(),
                    "risk": decision.to_dict(),
                    "broker": broker.name,
                }
                self._last_status["last_order"] = order_info
                if order.status.value == "FILLED":
                    self._metrics["orders_filled"] = int(self._metrics["orders_filled"]) + 1
                    if bar_key:
                        self._last_action_bar_key = bar_key
                        self._action_bar_keys.add(bar_key)
                        if len(self._action_bar_keys) > 500:
                            self._action_bar_keys = set(
                                list(self._action_bar_keys)[-500:]
                            )
                    ometa = getattr(order, "metadata", None) or {}
                    spent = Decimal(str(ometa.get("quote_spent") or "0"))
                    if spent <= 0 and order.filled_price and order.filled_quantity:
                        spent = Decimal(str(order.filled_price)) * Decimal(
                            str(order.filled_quantity)
                        )
                    if side == OrderSide.BUY:
                        self._total_buy_cost += spent
                        # Remember which strategy opened this position
                        self._symbol_strategy[symbol] = strategy.name
                        self._memory.note_symbol_strategy(symbol, strategy.name)
                        self._last_purchase = {
                            "symbol": symbol,
                            "qty": str(order.filled_quantity),
                            "price": str(order.filled_price),
                            "valor": str(spent),
                            "quote": settings.paper_quote_asset,
                            "ts": datetime.now(UTC).isoformat(),
                            "strategy": strategy.name,
                            "sl": str(decision.stop_loss_price)
                            if decision.stop_loss_price
                            else None,
                            "tp": str(decision.take_profit_price)
                            if decision.take_profit_price
                            else None,
                        }
                        steps.append(
                            f"COMPRA executada: qty={order.filled_quantity} @ "
                            f"{order.filled_price} · valor={spent} "
                            f"{settings.paper_quote_asset}"
                        )
                        final_decision = "BUY"
                        final_summary = (
                            f"Comprei {order.filled_quantity} {symbol} por "
                            f"{spent} {settings.paper_quote_asset}"
                        )
                    else:
                        self._total_sell_proceeds += spent
                        # Estimate realized vs last buy if same symbol
                        pnl_est = None
                        if (
                            self._last_purchase
                            and self._last_purchase.get("symbol") == symbol
                        ):
                            try:
                                buy_v = Decimal(str(self._last_purchase["valor"]))
                                pnl_est = spent - buy_v
                            except Exception:
                                pnl_est = None
                        if pnl_est is not None:
                            self._record_outcome(symbol, pnl_est)
                        self._last_sale = {
                            "symbol": symbol,
                            "qty": str(order.filled_quantity),
                            "price": str(order.filled_price),
                            "valor": str(spent),
                            "quote": settings.paper_quote_asset,
                            "pnl_est": str(pnl_est) if pnl_est is not None else None,
                            "ts": datetime.now(UTC).isoformat(),
                        }
                        steps.append(
                            f"VENDA executada: qty={order.filled_quantity} @ "
                            f"{order.filled_price} · valor={spent} "
                            f"{settings.paper_quote_asset}"
                            + (f" · PnL est.={pnl_est}" if pnl_est is not None else "")
                        )
                        final_decision = "SELL"
                        final_summary = (
                            f"Vendi {order.filled_quantity} {symbol} por "
                            f"{spent} {settings.paper_quote_asset}"
                        )

                    self._metrics["total_buy_cost"] = str(self._total_buy_cost)
                    self._metrics["total_sell_proceeds"] = str(self._total_sell_proceeds)
                    self._push_feed(
                        "fill",
                        {
                            "symbol": symbol,
                            "side": side.value,
                            "qty": str(order.filled_quantity),
                            "price": str(order.filled_price),
                            "broker": broker.name,
                            "strength": signal.strength.value,
                            "strategy": strategy.name,
                            "valor": str(spent),
                            "quote_delta": ometa.get("quote_delta"),
                            "quote_free_after": ometa.get("quote_free_after"),
                            "quote_spent": ometa.get("quote_spent") or str(spent),
                            "reason": (
                                f"{side.value} · valor {spent} "
                                f"{settings.paper_quote_asset} · "
                                f"saldo {ometa.get('quote_free_before', '?')} → "
                                f"{ometa.get('quote_free_after', '?')}"
                            ),
                        },
                    )
                    mode_emoji = (
                        "🔴 LIVE"
                        if settings.execution_mode == "live"
                        else "🧪 TESTNET"
                        if settings.is_testnet_mode
                        else "📄 PAPER"
                    )
                    await self._notifier.send(
                        f"{mode_emoji} {side.value} {symbol} @ {order.filled_price}\n"
                        f"{signal.reason}"
                    )
                else:
                    self._metrics["orders_rejected"] = (
                        int(self._metrics["orders_rejected"]) + 1
                    )
                    steps.append(f"Ordem rejeitada: {order.rejection_reason}")
                    final_decision = "ORDER_REJECT"
                    final_summary = str(order.rejection_reason or "order rejected")
                    self._push_feed(
                        "order_reject",
                        {
                            "symbol": symbol,
                            "reason": order.rejection_reason,
                            "broker": broker.name,
                        },
                    )
            else:
                self._metrics["risk_blocks"] = int(self._metrics["risk_blocks"]) + 1
                steps.append(
                    f"Risk BLOQUEOU: {decision.reason} (regra={decision.rule_violated})"
                )
                final_decision = "RISK_BLOCK"
                final_summary = decision.reason
                order_info = {
                    "rejected_by_risk": True,
                    **decision.to_dict(),
                }
        elif signal.action == SignalAction.HOLD:
            steps.append(f"Mantendo HOLD — {signal.reason}")
            final_decision = "HOLD"
            final_summary = signal.reason
            self._push_feed(
                "hold",
                {"symbol": symbol, "reason": signal.reason, "price": str(mark_price)},
            )

        # Refresh balances after possible trade
        try:
            balance = await broker.get_balance()
            if hasattr(broker, "get_equity"):
                equity = await broker.get_equity({symbol: mark_price})
        except Exception:
            pass

        perf = self.performance_snapshot(
            quote_balance=Decimal(str(balance)),
            equity=Decimal(str(equity)),
            unrealized=unreal,
        )
        self._metrics["session_pnl"] = perf.get("pnl_sessao") or "0"
        self._last_status["performance"] = perf
        steps.append(
            f"Resumo: saldo inicial={perf.get('saldo_inicial')} · "
            f"atual={perf.get('saldo_atual')} · "
            f"compras={perf.get('valor_compras')} · "
            f"PnL sessão={perf.get('pnl_sessao')} ({perf.get('resultado')})"
        )
        self._think(
            steps,
            decision=final_decision,
            summary=final_summary,
            symbol=symbol,
        )

        return {
            "ok": True,
            "symbol": symbol,
            "signal": signal.to_dict(),
            "decision": decision_info,
            "order": order_info,
            "stop_orders": [o.to_dict() for o in stop_orders],
            "mark_price": str(mark_price),
            "balance": str(balance),
            "equity": str(equity),
            "broker": broker.name,
            "execution_mode": settings.execution_mode,
            "strategy": strategy.params(),
            "thinking": self._current_thinking,
            "performance": perf,
            "last_error": None,
        }


_loop: TradingLoop | None = None


def get_trading_loop() -> TradingLoop:
    global _loop
    if _loop is None:
        _loop = TradingLoop()
    return _loop


def reset_trading_loop() -> None:
    global _loop
    _loop = None
