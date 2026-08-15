"""Binance Spot WebSocket client — real-time public market data.

Provides live ticker prices via Binance WebSocket streams, with
automatic reconnection and a subscriber pattern for price updates.

Stream types supported:
  - Individual ticker: ``<symbol>@ticker`` (24hr rolling window ticker)
  - Combined streams: ``/stream?streams=<s1>@ticker/<s2>@ticker``

Prices are stored in-memory and can be queried via ``get_price()``.

Usage
-----
.. code:: python

    ws = BinanceWebSocketClient(symbols=["BTCUSDT", "ETHUSDT"])
    await ws.start()

    # ... later ...
    price = await ws.get_price("BTCUSDT")
    print(f"BTC price: {price}")

    # ... shutdown ...
    await ws.stop()
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import websockets

from app.config.logging import get_logger

logger = get_logger(__name__)

_PRICE_Q = Decimal("0.00000001")
_MAX_PRICE_AGE = 30.0  # seconds


def _normalise(symbol: str) -> str:
    return symbol.upper().strip()


def _stream_name(symbol: str) -> str:
    return f"{_normalise(symbol).lower()}@ticker"


class BinanceWebSocketClient:
    """Async WebSocket client for Binance public ticker streams.

    Maintains a dict of the latest price for each subscribed symbol.
    Supports callbacks on each price update and auto-reconnection
    with exponential backoff.

    Parameters
    ----------
    symbols:
        List of symbol names to subscribe to (e.g. ``["BTCUSDT", "ETHUSDT"]``).
    base_url:
        Binance WebSocket base URL.
        Mainnet: ``wss://stream.binance.com:9443``
        Testnet: ``wss://testnet.binance.vision:9443``
    max_reconnect_delay:
        Maximum delay in seconds between reconnection attempts.
    """

    def __init__(
        self,
        symbols: list[str] | None = None,
        base_url: str = "wss://stream.binance.com:9443",
        max_reconnect_delay: float = 60.0,
    ) -> None:
        self._symbols: list[str] = [_normalise(s) for s in (symbols or [])]
        self._base_url = base_url.rstrip("/")
        self._max_reconnect_delay = max_reconnect_delay

        # Price state
        self._prices: dict[str, Decimal] = {}
        self._last_update: dict[str, datetime] = {}
        self._lock = asyncio.Lock()
        self._callbacks: list[Callable[[str, Decimal], None]] = []

        # Task management
        self._running = False
        self._ws_task: asyncio.Task[None] | None = None
        self._reconnect_attempt = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def subscribed_symbols(self) -> list[str]:
        return list(self._symbols)

    async def get_price(self, symbol: str) -> Decimal | None:
        """Latest price for *symbol*, or ``None`` if not yet received."""
        async with self._lock:
            return self._prices.get(_normalise(symbol))

    async def get_all_prices(self) -> dict[str, Decimal]:
        """Copy of all known prices."""
        async with self._lock:
            return dict(self._prices)

    async def get_price_age(self, symbol: str) -> float | None:
        """Seconds since the latest update for *symbol*, or ``None``."""
        async with self._lock:
            ts = self._last_update.get(_normalise(symbol))
            if ts is None:
                return None
            return (datetime.now(UTC) - ts).total_seconds()

    def is_price_fresh(self, symbol: str, max_age: float = _MAX_PRICE_AGE) -> bool:
        """Whether the latest price for *symbol* is newer than *max_age*."""
        ts = self._last_update.get(_normalise(symbol))
        if ts is None:
            return False
        return (datetime.now(UTC) - ts).total_seconds() <= max_age

    def add_callback(self, callback: Callable[[str, Decimal], None]) -> None:
        """Register a callback invoked on every price update.

        The callback receives ``(symbol: str, price: Decimal)``.
        It is called synchronously from the WS listener — do not block.
        """
        self._callbacks.append(callback)

    def remove_callback(self, callback: Callable[[str, Decimal], None]) -> None:
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    async def add_symbol(self, symbol: str) -> None:
        """Add a symbol to subscribe to (takes effect after reconnect)."""
        sym = _normalise(symbol)
        if sym not in self._symbols:
            self._symbols.append(sym)
            logger.debug("WebSocket symbol added: %s", sym)

    async def remove_symbol(self, symbol: str) -> None:
        """Remove a symbol (takes effect after reconnect)."""
        sym = _normalise(symbol)
        if sym in self._symbols:
            self._symbols.remove(sym)
            logger.debug("WebSocket symbol removed: %s", sym)

    async def start(self) -> None:
        """Launch the WebSocket listener in a background task."""
        if self._running:
            return
        if not self._symbols:
            logger.warning("WebSocket: no symbols to subscribe — not started")
            return

        self._running = True
        self._reconnect_attempt = 0
        self._ws_task = asyncio.create_task(
            self._run_forever(),
            name="binance-ws",
        )
        logger.info(
            "WebSocket started | symbols=%s | url=%s",
            self._symbols,
            self._base_url,
        )

    async def stop(self) -> None:
        """Gracefully stop the WebSocket client."""
        self._running = False
        if self._ws_task and not self._ws_task.done():
            self._ws_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._ws_task
            self._ws_task = None
        logger.info("WebSocket stopped")

    async def close(self) -> None:
        """Alias for :meth:`stop`."""
        await self.stop()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _build_url(self) -> str:
        streams = [_stream_name(s) for s in self._symbols]
        return f"{self._base_url}/stream?streams={'/'.join(streams)}"

    async def _run_forever(self) -> None:
        """Keep reconnecting until stopped.

        When ``_connect_and_listen`` returns (clean disconnect), the loop
        continues to reconnect. When the connection is closed by
        :meth:`stop` (``self._running = False``), the loop exits.
        """
        while self._running:
            try:
                await self._connect_and_listen()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._reconnect_attempt += 1
                delay = min(
                    self._max_reconnect_delay,
                    (2.0 ** min(self._reconnect_attempt, 5)) * 0.5,
                )
                logger.warning(
                    "WebSocket down (attempt %s): %s. Reconnect in %ss",
                    self._reconnect_attempt,
                    exc,
                    delay,
                )
                if self._running:
                    await asyncio.sleep(delay)

    async def _connect_and_listen(self) -> None:
        """Single connection — listen for messages."""
        url = self._build_url()
        logger.debug("WebSocket connecting: %s", url)

        async with websockets.connect(
            url,
            ping_interval=20,
            ping_timeout=10,
            close_timeout=5,
        ) as ws:
            self._reconnect_attempt = 0
            logger.info("WebSocket connected (%d streams)", len(self._symbols))

            async for raw in ws:
                if not self._running:
                    break
                await self._handle_message(raw)

    async def _handle_message(self, raw: str | bytes) -> None:
        """Parse a ticker message and update price state."""
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")

        try:
            msg: dict[str, Any] = json.loads(raw)
        except json.JSONDecodeError:
            return

        # Combined stream: {"stream": "...", "data": {...}}
        # Raw stream:     {"e": "24hrTicker", "s": "BTCUSDT", "c": "12345.67", ...}
        data = msg.get("data", msg)
        if data.get("e") != "24hrTicker":
            return

        symbol = _normalise(data.get("s", ""))
        raw_price = data.get("c")  # last price
        if not symbol or raw_price is None:
            return

        try:
            price = Decimal(str(raw_price)).quantize(_PRICE_Q)
        except (ValueError, TypeError):
            return

        now = datetime.now(UTC)

        async with self._lock:
            self._prices[symbol] = price
            self._last_update[symbol] = now

        # Notify callbacks (best-effort, do not block)
        for cb in self._callbacks:
            try:
                cb(symbol, price)
            except Exception as exc:
                logger.warning("WS callback error: %s", exc)

        logger.debug("WS %s = %s", symbol, price)

    # ------------------------------------------------------------------
    # Async context manager
    # ------------------------------------------------------------------

    async def __aenter__(self) -> BinanceWebSocketClient:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        await self.stop()
