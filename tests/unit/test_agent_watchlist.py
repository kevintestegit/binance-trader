"""TradingLoop watchlist — top eligible pairs + held positions (offline)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.config.settings import get_settings
from app.domain.orders import OrderSide
from app.execution.factory import get_active_broker
from app.execution.paper_broker import reset_paper_broker
from app.services.trading_loop import TradingLoop, reset_trading_loop

TEST_DB = Path(__file__).resolve().parents[1] / "test_trader.db"


@pytest.fixture
async def clean_db():
    from app.storage.database import dispose_engine, init_db

    if TEST_DB.exists():
        TEST_DB.unlink()
    await dispose_engine()
    await init_db()
    yield
    await dispose_engine()
    if TEST_DB.exists():
        TEST_DB.unlink()


def _loop(tmp_path) -> TradingLoop:
    settings = get_settings()
    settings.agent_memory_path = str(tmp_path / "mem.json")
    settings.ws_enabled = False
    settings.trading_enabled = True
    reset_paper_broker()
    return TradingLoop()


async def test_watchlist_universe_disabled_single_symbol(tmp_path, clean_db):
    settings = get_settings()
    settings.bot_universe_enabled = False
    settings.bot_symbol = "BTCUSDT"
    loop = _loop(tmp_path)
    try:
        assert await loop._watchlist() == ["BTCUSDT"]
    finally:
        reset_trading_loop()


async def test_watchlist_top_eligible_pairs(tmp_path, clean_db):
    settings = get_settings()
    settings.bot_universe_enabled = True
    settings.agent_watchlist_size = 2
    loop = _loop(tmp_path)
    loop._universe_ranking = [
        {"symbol": "AAAUSDT", "eligible": True},
        {"symbol": "BBBUSDT", "eligible": True},
        {"symbol": "CCCUSDT", "eligible": True},
        {"symbol": "DDDUSDT", "eligible": False},
    ]
    try:
        watchlist = await loop._watchlist()
        assert watchlist == ["AAAUSDT", "BBBUSDT"]
        assert loop._watchlist_snapshot == watchlist
    finally:
        reset_trading_loop()


async def test_watchlist_always_includes_held_positions(tmp_path, clean_db):
    settings = get_settings()
    settings.bot_universe_enabled = True
    settings.agent_watchlist_size = 2
    loop = _loop(tmp_path)
    loop._universe_ranking = [
        {"symbol": "AAAUSDT", "eligible": True},
        {"symbol": "BBBUSDT", "eligible": True},
    ]
    try:
        broker = get_active_broker(settings)
        await broker.submit_order(
            symbol="ZZZUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            price=Decimal("100"),
        )
        watchlist = await loop._watchlist()
        assert watchlist[:2] == ["AAAUSDT", "BBBUSDT"]
        assert "ZZZUSDT" in watchlist
    finally:
        reset_trading_loop()


async def test_watchlist_falls_back_to_configured_symbol(tmp_path, clean_db):
    settings = get_settings()
    settings.bot_universe_enabled = True
    settings.bot_symbol = "BTCUSDT"
    loop = _loop(tmp_path)
    loop._universe_ranking = []  # scan failed / nobody eligible
    try:
        assert await loop._watchlist() == ["BTCUSDT"]
    finally:
        reset_trading_loop()


def test_status_exposes_brain_and_watchlist(tmp_path):
    loop = _loop(tmp_path)
    try:
        st = loop.status()
        assert st["autonomous"] is True
        assert "brain" in st and "memory" in st
        assert "selection" in st["brain"]
    finally:
        reset_trading_loop()


async def test_brain_endpoints(client):
    r = await client.get("/api/agent/brain")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["autonomous"] is True
    assert "brain" in body and "selection" in body["brain"]

    r2 = await client.post("/api/agent/brain/review")
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["ok"] is True
    assert body2["queued_symbols"] >= 1
