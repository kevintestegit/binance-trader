"""Signed exchange clients with mocked HTTP (no network).

Exercises the testnet/live signed-client plumbing: time sync, account read,
order placement, host allowlist safety — all offline via httpx.MockTransport.
"""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

import app.exchange.binance_live_signed as mod_live
import app.exchange.binance_signed as mod_signed


def _make_mock_client(monkeypatch: pytest.MonkeyPatch, handler, module, client_cls, **kwargs):
    real_async_client = httpx.AsyncClient

    def factory(**client_kwargs) -> httpx.AsyncClient:
        return real_async_client(transport=httpx.MockTransport(handler), **client_kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", factory)
    return client_cls(**kwargs)


def _testnet_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/v3/time":
        return httpx.Response(200, json={"serverTime": 1_700_000_000_000})
    if request.url.path == "/api/v3/ping":
        return httpx.Response(200, json={})
    if request.url.path == "/api/v3/ticker/price":
        return httpx.Response(200, json={"symbol": "BTCUSDT", "price": "10000.0"})
    if request.url.path == "/api/v3/account":
        return httpx.Response(
            200,
            json={
                "balances": [
                    {"asset": "USDT", "free": "10.5", "locked": "0"},
                    {"asset": "BTC", "free": "0.001", "locked": "0"},
                ]
            },
        )
    if request.url.path == "/api/v3/order":
        return httpx.Response(
            200,
            json={
                "symbol": "BTCUSDT",
                "orderId": 123,
                "clientOrderId": "abc",
                "status": "FILLED",
                "side": "SELL",
                "type": "MARKET",
                "price": "0",
                "executedQty": "0.001",
                "cummulativeQuoteQty": "10.0",
                "fees": [{"asset": "USDT", "fee": "0.01"}],
                "fills": [{"price": "10000.0", "qty": "0.001", "commission": "0.01"}],
            },
        )
    return httpx.Response(404, json={"code": -1102, "msg": "not found"})


async def test_testnet_client_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_mock_client(
        monkeypatch,
        _testnet_handler,
        mod_signed,
        mod_signed.BinanceTestnetSignedClient,
        api_key="key",
        api_secret="secret",
        base_url="https://testnet.binance.vision",
    )
    await client.sync_time()
    assert client._time_synced is True

    assert await client.ping() is True
    assert await client.get_ticker_price("BTCUSDT") == Decimal("10000.0")

    acct = await client.get_account()
    assert acct["balances"][0]["asset"] == "USDT"
    assert await client.get_free_balance("USDT") == Decimal("10.5")

    order = await client.place_market_order(
        symbol="BTCUSDT", side="SELL", quantity=Decimal("0.001")
    )
    assert order["status"] == "FILLED"
    assert order["executedQty"] == "0.001"
    await client.close()


async def test_testnet_rejects_mainnet_host() -> None:
    from app.exchange.binance_signed import MainnetTradingForbiddenError

    with pytest.raises(MainnetTradingForbiddenError):
        mod_signed.BinanceTestnetSignedClient(
            api_key="key",
            api_secret="secret",
            base_url="https://api.binance.com",
        )


def _live_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/v3/time":
        return httpx.Response(200, json={"serverTime": 1_700_000_000_000})
    if request.url.path == "/api/v3/account":
        return httpx.Response(200, json={"balances": []})
    if request.url.path == "/api/v3/order":
        return httpx.Response(
            200,
            json={"symbol": "BTCUSDT", "orderId": 9, "status": "FILLED", "side": "BUY"},
        )
    return httpx.Response(404, json={"code": -1102, "msg": "not found"})


async def test_live_client_requires_arming(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.exchange.binance_live_signed import LiveTradingNotArmedError

    client = _make_mock_client(
        monkeypatch,
        _live_handler,
        mod_live,
        mod_live.BinanceLiveSignedClient,
        api_key="key",
        api_secret="secret",
        base_url="https://api.binance.com",
        real_trading_enabled=False,
        live_trading_ack="",
        trading_enabled=False,
    )
    with pytest.raises(LiveTradingNotArmedError):
        await client.place_market_order(symbol="BTCUSDT", side="BUY", quantity=Decimal("0.001"))
    await client.close()


async def test_live_client_places_when_armed(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _make_mock_client(
        monkeypatch,
        _live_handler,
        mod_live,
        mod_live.BinanceLiveSignedClient,
        api_key="key",
        api_secret="secret",
        base_url="https://api.binance.com",
        real_trading_enabled=True,
        live_trading_ack="I_UNDERSTAND_RISK",
        trading_enabled=True,
    )
    order = await client.place_market_order(symbol="BTCUSDT", side="BUY", quantity=Decimal("0.001"))
    assert order["status"] == "FILLED"
    await client.close()
