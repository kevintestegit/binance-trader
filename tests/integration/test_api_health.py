"""Integration tests for Phase 4 API surface."""

import pytest


@pytest.mark.asyncio
async def test_health_root(client) -> None:
    res = await client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["real_trading"] is False
    assert data["broker"] == "PaperBroker"


@pytest.mark.asyncio
async def test_health_api_prefix(client) -> None:
    res = await client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_safety(client) -> None:
    res = await client.get("/api/safety")
    assert res.status_code == 200
    data = res.json()
    assert data["real_trading_supported"] is False
    assert data["futures_supported"] is False


@pytest.mark.asyncio
async def test_dashboard(client) -> None:
    res = await client.get("/")
    assert res.status_code == 200
    assert "binance-trader" in res.text
    assert "Paper" in res.text or "paper" in res.text or "Modo seguro" in res.text


@pytest.mark.asyncio
async def test_bot_status(client) -> None:
    res = await client.get("/api/bot/status")
    assert res.status_code == 200
    data = res.json()
    assert data["real_trading"] is False
    assert data["broker"] == "PaperBroker"
    assert data["mode"] == "paper"


@pytest.mark.asyncio
async def test_positions_and_orders(client) -> None:
    res = await client.get("/api/positions")
    assert res.status_code == 200
    assert res.json()["real_trading"] is False

    res = await client.get("/api/orders")
    assert res.status_code == 200
    assert res.json()["real_trading"] is False


@pytest.mark.asyncio
async def test_bot_emergency_and_reset(client) -> None:
    res = await client.post(
        "/api/bot/emergency-stop",
        json={"reason": "test emergency"},
    )
    assert res.status_code == 200
    assert res.json()["emergency_stop"] is True

    res = await client.post("/api/bot/reset-emergency-stop")
    assert res.status_code == 200
    assert res.json()["emergency_stop"] is False


@pytest.mark.asyncio
async def test_backtests_latest_empty(client) -> None:
    res = await client.get("/api/backtests/latest")
    assert res.status_code == 200
    # may be null if no runs
    assert "run" in res.json()
