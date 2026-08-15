"""Unit tests for BinanceWebSocketClient.

Uses a local mock WebSocket server (no external connectivity required).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
import websockets

from app.exchange.binance_ws import BinanceWebSocketClient

# ---------------------------------------------------------------------------
# Mock Binance WebSocket server
# ---------------------------------------------------------------------------


def _ticker_msg(symbol: str, price: str, event: str = "24hrTicker") -> str:
    """Build a raw Binance ticker message (as received from combined stream)."""
    return json.dumps(
        {
            "stream": f"{symbol.lower()}@ticker",
            "data": {
                "e": event,
                "E": 1672515782136,
                "s": symbol.upper(),
                "p": "0.0015",
                "P": "250.00",
                "w": "0.0018",
                "c": price,
                "Q": "10",
                "b": "0.0024",
                "B": "10",
                "a": "0.0026",
                "A": "100",
                "o": "0.0010",
                "h": "0.0025",
                "l": "0.0010",
                "v": "10000",
                "q": "18",
                "O": 0,
                "C": 86400000,
                "F": 0,
                "L": 18150,
                "n": 18151,
            },
        }
    )


def _ticker_raw(symbol: str, price: str, event: str = "24hrTicker") -> str:
    """Build a raw Binance ticker message (as from individual stream, no wrapper)."""
    return json.dumps(
        {
            "e": event,
            "E": 1672515782136,
            "s": symbol.upper(),
            "p": "0.0015",
            "P": "250.00",
            "w": "0.0018",
            "c": price,
            "Q": "10",
            "b": "0.0024",
            "B": "10",
            "a": "0.0026",
            "A": "100",
            "o": "0.0010",
            "h": "0.0025",
            "l": "0.0010",
            "v": "10000",
            "q": "18",
            "O": 0,
            "C": 86400000,
            "F": 0,
            "L": 18150,
            "n": 18151,
        }
    )


@pytest.fixture
async def mock_ws_server() -> AsyncIterator[dict[str, Any]]:
    """Yield a local mock WebSocket server.

    The fixture returns a dict with:
      - ``url``: the ``ws://localhost:PORT`` string to pass to the client.
      - ``send``: a coroutine to push a message string to all connected clients.
      - ``disconnect_all``: a coroutine to close all active connections.
      - ``messages``: a list of messages received from clients (for verification).
    """
    received: list[str] = []
    connections: set[websockets.WebSocketServerProtocol] = set()
    asyncio.Queue()

    async def handler(ws: websockets.WebSocketServerProtocol) -> None:
        connections.add(ws)
        try:
            # Forward received messages from the client
            async for msg in ws:
                received.append(msg)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            connections.discard(ws)

    server = await websockets.serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    url = f"ws://127.0.0.1:{port}"

    async def send(msg: str) -> None:
        """Push *msg* to all currently connected clients."""
        for ws in set(connections):
            try:
                await ws.send(msg)
            except websockets.exceptions.ConnectionClosed:
                connections.discard(ws)

    async def disconnect_all() -> None:
        """Close all server-side connections."""
        for ws in set(connections):
            await ws.close()

    try:
        yield {
            "url": url,
            "send": send,
            "disconnect_all": disconnect_all,
            "messages": received,
        }
    finally:
        server.close()
        await server.wait_closed()


# ---------------------------------------------------------------------------
# Helper: wait for a condition with timeout
# ---------------------------------------------------------------------------


async def _wait_for(condition, timeout: float = 5.0) -> bool:
    """Wait up to *timeout* seconds for *condition* to be truthy."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        val = condition()
        if val:
            return True
        await asyncio.sleep(0.05)
    return False


# ===================================================================
# Tests
# ===================================================================


@pytest.mark.asyncio
async def test_start_stop(mock_ws_server: dict[str, Any]) -> None:
    """Starting and stopping the client should work cleanly."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    assert not client.is_running

    await client.start()
    assert client.is_running

    await client.stop()
    assert not client.is_running


@pytest.mark.asyncio
async def test_combined_stream_price_update(mock_ws_server: dict[str, Any]) -> None:
    """Parsing a combined-stream ticker message updates the price dict."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)  # let WS connect

    # Send a combined-stream ticker
    msg = _ticker_msg("BTCUSDT", "50000.00")
    await mock_ws_server["send"](msg)

    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok, "Price not received within timeout"

    price = await client.get_price("BTCUSDT")
    assert price == Decimal("50000.00")
    await client.stop()


@pytest.mark.asyncio
async def test_raw_stream_price_update(mock_ws_server: dict[str, Any]) -> None:
    """Parsing a raw (non-wrapped) ticker message also updates the price."""
    client = BinanceWebSocketClient(
        symbols=["ETHUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    msg = _ticker_raw("ETHUSDT", "3500.50")
    await mock_ws_server["send"](msg)

    ok = await _wait_for(lambda: client._prices.get("ETHUSDT") is not None)
    assert ok
    price = await client.get_price("ETHUSDT")
    assert price == Decimal("3500.50")
    await client.stop()


@pytest.mark.asyncio
async def test_multiple_symbols(mock_ws_server: dict[str, Any]) -> None:
    """Client tracks prices for multiple symbols."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT", "ETHUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    await mock_ws_server["send"](_ticker_msg("ETHUSDT", "3500.50"))

    ok = await _wait_for(lambda: "BTCUSDT" in client._prices and "ETHUSDT" in client._prices)
    assert ok

    all_prices = await client.get_all_prices()
    assert all_prices["BTCUSDT"] == Decimal("50000.00")
    assert all_prices["ETHUSDT"] == Decimal("3500.50")
    await client.stop()


@pytest.mark.asyncio
async def test_callback_invoked(mock_ws_server: dict[str, Any]) -> None:
    """Registered callbacks are called with (symbol, price) on each update."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    received: list[tuple[str, Decimal]] = []

    def cb(sym: str, price: Decimal) -> None:
        received.append((sym, price))

    client.add_callback(cb)
    await client.start()
    await asyncio.sleep(0.1)

    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    ok = await _wait_for(lambda: len(received) > 0)
    assert ok
    assert received[0] == ("BTCUSDT", Decimal("50000.00"))

    # Second update
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50100.00"))
    ok = await _wait_for(lambda: len(received) >= 2)
    assert ok
    assert received[1] == ("BTCUSDT", Decimal("50100.00"))

    client.remove_callback(cb)
    await client.stop()


@pytest.mark.asyncio
async def test_callback_removed(mock_ws_server: dict[str, Any]) -> None:
    """A removed callback no longer fires."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    received: list[tuple[str, Decimal]] = []

    def cb(sym: str, price: Decimal) -> None:
        received.append((sym, price))

    client.add_callback(cb)
    client.remove_callback(cb)
    await client.start()
    await asyncio.sleep(0.1)

    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    await asyncio.sleep(0.3)
    assert len(received) == 0
    await client.stop()


@pytest.mark.asyncio
async def test_get_price_before_receive(mock_ws_server: dict[str, Any]) -> None:
    """get_price returns None for symbols not yet received."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    price = await client.get_price("BTCUSDT")
    assert price is None
    await client.stop()


@pytest.mark.asyncio
async def test_get_price_unknown_symbol(mock_ws_server: dict[str, Any]) -> None:
    """get_price returns None for a symbol not in the subscription list."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    price = await client.get_price("NOTEXIST")
    assert price is None
    await client.stop()


@pytest.mark.asyncio
async def test_invalid_json_ignored(mock_ws_server: dict[str, Any]) -> None:
    """Invalid JSON messages are silently ignored."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    # Send garbage
    await mock_ws_server["send"]("this is not json")
    await asyncio.sleep(0.2)

    # Send a valid message after
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok
    price = await client.get_price("BTCUSDT")
    assert price == Decimal("50000.00")
    await client.stop()


@pytest.mark.asyncio
async def test_wrong_event_type_ignored(mock_ws_server: dict[str, Any]) -> None:
    """Messages with wrong event type (not 24hrTicker) are ignored."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    # Wrong event type (e.g. kline)
    bad = json.dumps(
        {
            "data": {
                "e": "kline",
                "s": "BTCUSDT",
                "c": "50000.00",
            }
        }
    )
    await mock_ws_server["send"](bad)
    await asyncio.sleep(0.2)
    assert client._prices.get("BTCUSDT") is None

    # Valid message still works
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50100.00"))
    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok
    await client.stop()


@pytest.mark.asyncio
async def test_reconnect_after_disconnect(mock_ws_server: dict[str, Any]) -> None:
    """After a forced disconnect, the client reconnects and resumes."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=1.0,
    )
    await client.start()
    await asyncio.sleep(0.1)

    # Send first price
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok

    # Force disconnect from server side
    await mock_ws_server["disconnect_all"]()

    # Client should reconnect and keep running
    await asyncio.sleep(0.5)
    assert client.is_running
    assert client._ws_task is not None and not client._ws_task.done()

    # Wait for client to reconnect and send new price
    await asyncio.sleep(1.0)
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "51000.00"))

    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") == Decimal("51000.00"))
    assert ok, "Price should update after reconnect"

    await client.stop()
    assert not client.is_running


@pytest.mark.asyncio
async def test_no_symbols_does_not_start(mock_ws_server: dict[str, Any]) -> None:
    """Client with no symbols logs a warning and doesn't start a task."""
    client = BinanceWebSocketClient(
        symbols=[],
        base_url=mock_ws_server["url"],
    )
    await client.start()
    assert not client.is_running
    await client.stop()


@pytest.mark.asyncio
async def test_double_start_is_noop(mock_ws_server: dict[str, Any]) -> None:
    """Calling start() twice does not create a second task."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    assert client._ws_task is not None
    task_id = id(client._ws_task)

    await client.start()  # second call - no-op
    assert id(client._ws_task) == task_id  # same task

    await client.stop()


@pytest.mark.asyncio
async def test_subscribed_symbols_property(mock_ws_server: dict[str, Any]) -> None:
    """The subscribed_symbols property returns a copy of the symbol list."""
    client = BinanceWebSocketClient(symbols=["BTCUSDT", "ETHUSDT"])
    assert client.subscribed_symbols == ["BTCUSDT", "ETHUSDT"]


@pytest.mark.asyncio
async def test_add_symbol(mock_ws_server: dict[str, Any]) -> None:
    """add_symbol adds to the internal list (takes effect after reconnect)."""
    client = BinanceWebSocketClient(symbols=["BTCUSDT"])
    await client.add_symbol("ETHUSDT")
    assert "ETHUSDT" in client._symbols

    # Idempotent
    await client.add_symbol("ETHUSDT")
    assert client._symbols == ["BTCUSDT", "ETHUSDT"]


@pytest.mark.asyncio
async def test_remove_symbol(mock_ws_server: dict[str, Any]) -> None:
    """remove_symbol removes from the internal list."""
    client = BinanceWebSocketClient(symbols=["BTCUSDT", "ETHUSDT"])
    await client.remove_symbol("ETHUSDT")
    assert "ETHUSDT" not in client._symbols

    # No-op for unknown symbol
    await client.remove_symbol("DOGEUSDT")
    assert client._symbols == ["BTCUSDT"]


@pytest.mark.asyncio
async def test_price_freshness(mock_ws_server: dict[str, Any]) -> None:
    """is_price_fresh returns True for recently updated prices."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    # Before any price
    assert not client.is_price_fresh("BTCUSDT", max_age=10.0)

    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok

    # After price received — should be fresh
    assert client.is_price_fresh("BTCUSDT", max_age=10.0)

    # Unknown symbol — not fresh
    assert not client.is_price_fresh("ETHUSDT", max_age=10.0)

    await client.stop()


@pytest.mark.asyncio
async def test_get_price_age(mock_ws_server: dict[str, Any]) -> None:
    """get_price_age returns the time since the last update."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    # Unknown symbol → None
    age = await client.get_price_age("BTCUSDT")
    assert age is None

    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok

    age = await client.get_price_age("BTCUSDT")
    assert age is not None
    assert age < 2.0  # received just now

    await client.stop()


@pytest.mark.asyncio
async def test_context_manager(mock_ws_server: dict[str, Any]) -> None:
    """The async context manager starts and stops the client."""
    async with BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    ) as client:
        assert client.is_running

    assert not client.is_running


@pytest.mark.asyncio
async def test_close_is_stop(mock_ws_server: dict[str, Any]) -> None:
    """close() is an alias for stop()."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    assert client.is_running
    await client.close()
    assert not client.is_running


@pytest.mark.asyncio
async def test_multiple_updates_same_symbol(mock_ws_server: dict[str, Any]) -> None:
    """Multiple price updates for the same symbol overwrite the previous value."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50100.00"))
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50200.00"))

    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") == Decimal("50200.00"))
    assert ok, "Last price should be 50200"
    await client.stop()


@pytest.mark.asyncio
async def test_get_all_prices_returns_copy(mock_ws_server: dict[str, Any]) -> None:
    """get_all_prices returns a copy, not the internal dict."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok

    prices = await client.get_all_prices()
    assert prices == {"BTCUSDT": Decimal("50000.00")}

    # Mutating the returned copy should not affect internal state
    prices["OTHER"] = Decimal("1")
    assert "OTHER" not in client._prices

    await client.stop()


@pytest.mark.asyncio
async def test_empty_price_field_ignored(mock_ws_server: dict[str, Any]) -> None:
    """Messages with missing or invalid 'c' (price) field are ignored."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    # Missing price field
    bad = json.dumps(
        {
            "data": {
                "e": "24hrTicker",
                "s": "BTCUSDT",
                # no "c" field
            }
        }
    )
    await mock_ws_server["send"](bad)
    await asyncio.sleep(0.2)
    assert client._prices.get("BTCUSDT") is None

    await client.stop()


@pytest.mark.asyncio
async def test_empty_symbol_ignored(mock_ws_server: dict[str, Any]) -> None:
    """Messages with empty symbol are ignored."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )
    await client.start()
    await asyncio.sleep(0.1)

    empty = json.dumps(
        {
            "data": {
                "e": "24hrTicker",
                "s": "",
                "c": "50000",
            }
        }
    )
    await mock_ws_server["send"](empty)
    await asyncio.sleep(0.2)
    # No crash, no price stored
    assert len(client._prices) == 0
    await client.stop()


@pytest.mark.asyncio
async def test_callback_error_does_not_crash(mock_ws_server: dict[str, Any]) -> None:
    """A callback that raises an exception does not crash the WS client."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT"],
        base_url=mock_ws_server["url"],
        max_reconnect_delay=0.5,
    )

    def bad_cb(sym: str, price: Decimal) -> None:
        raise RuntimeError("boom!")

    client.add_callback(bad_cb)
    await client.start()
    await asyncio.sleep(0.1)

    # Should not crash
    await mock_ws_server["send"](_ticker_msg("BTCUSDT", "50000.00"))
    ok = await _wait_for(lambda: client._prices.get("BTCUSDT") is not None)
    assert ok
    await client.stop()


@pytest.mark.asyncio
async def test_normalise_handles_case_and_whitespace() -> None:
    """_normalise uppercases and strips whitespace."""
    from app.exchange.binance_ws import _normalise

    assert _normalise("  btcusdt  ") == "BTCUSDT"
    assert _normalise("btcusdt") == "BTCUSDT"
    assert _normalise("BTCUSDT") == "BTCUSDT"


@pytest.mark.asyncio
async def test_stream_name_format() -> None:
    """_stream_name produces correct lowercase stream name."""
    from app.exchange.binance_ws import _stream_name

    assert _stream_name("BTCUSDT") == "btcusdt@ticker"
    assert _stream_name("ETHUSDT") == "ethusdt@ticker"


@pytest.mark.asyncio
async def test_build_url() -> None:
    """_build_url produces correct combined-stream URL."""
    client = BinanceWebSocketClient(
        symbols=["BTCUSDT", "ETHUSDT"],
        base_url="wss://stream.binance.com:9443",
    )
    url = client._build_url()
    assert url == ("wss://stream.binance.com:9443/stream?streams=btcusdt@ticker/ethusdt@ticker")
