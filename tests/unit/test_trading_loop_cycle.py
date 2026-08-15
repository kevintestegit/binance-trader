"""Trading loop core cycle test (offline, mocked klines).

Exercises the full decision path: collect -> EMA cross signal -> risk ->
paper fill -> stop-loss exit. No network: BinancePublicClient.get_klines is
monkeypatched with synthetic candles.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.config.settings import get_settings
from app.exchange.binance_rest import BinancePublicClient
from app.execution.paper_broker import reset_paper_broker
from app.services.trading_loop import TradingLoop, reset_trading_loop

TEST_DB = Path(__file__).resolve().parents[1] / "test_trader.db"


@pytest.fixture
async def clean_db():
    from app.storage.database import dispose_engine, init_db

    get_settings.cache_clear()
    if TEST_DB.exists():
        TEST_DB.unlink()
    await dispose_engine()
    await init_db()
    yield
    await dispose_engine()
    if TEST_DB.exists():
        TEST_DB.unlink()
    get_settings.cache_clear()


def _candles(closes: list[float], start: datetime) -> list:
    from app.domain.candles import Candle, Timeframe

    out = []
    for i, px in enumerate(closes):
        open_t = start + timedelta(minutes=i)
        out.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.M1,
                open_time=open_t,
                close_time=open_t + timedelta(minutes=1, seconds=-1),
                open=Decimal(str(px)),
                high=Decimal(str(px + 0.5)),
                low=Decimal(str(px - 0.5)),
                close=Decimal(str(px)),
                volume=Decimal("10"),
                quote_volume=Decimal(str(px * 10)),
                trades=100,
            )
        )
    return out


def _configure(settings) -> None:
    settings.bot_symbol = "BTCUSDT"
    settings.bot_interval = "1m"
    settings.bot_ema_fast = 2
    settings.bot_ema_slow = 3
    settings.bot_trend_period = 10
    settings.bot_use_confirmations = False
    settings.bot_min_signal_strength = "WEAK"
    settings.bot_universe_enabled = False
    settings.ws_enabled = False
    settings.trading_enabled = True
    settings.max_open_positions = 5
    settings.max_position_percent = Decimal("0.50")
    settings.stop_loss_percent = Decimal("0.02")
    settings.take_profit_percent = Decimal("0.05")
    settings.max_candle_age_seconds = 999_999
    settings.max_orders_per_hour = 60


def _fake_klines(candles):
    async def fake(self, symbol, **kwargs):
        return candles

    return fake


async def test_loop_buys_and_stop_loss_closes(clean_db, monkeypatch) -> None:
    from sqlalchemy import select

    from app.storage.database import async_session_factory
    from app.storage.models import PositionModel

    reset_trading_loop()
    reset_paper_broker()
    settings = get_settings()
    _configure(settings)

    start = datetime.now(UTC) - timedelta(minutes=56)
    uptrend = [100.0] * 50 + [99.5, 99.4, 99.3, 99.2, 99.1] + [104.0]
    candles1 = _candles(uptrend, start)
    candles2 = _candles([*uptrend, 103.5, 103.0, 102.5, 102.0, 101.5, 101.0, 100.5, 100.0], start)
    monkeypatch.setattr(BinancePublicClient, "get_klines", _fake_klines(candles1))

    loop = TradingLoop(settings=settings)
    r1 = await loop._iteration()
    assert r1["ok"] is True
    assert r1["order"] is not None, f"expected BUY fill, got {r1}"
    assert r1["order"]["side"] == "BUY"

    async with async_session_factory()() as session:
        pos = (
            await session.execute(select(PositionModel).where(PositionModel.status == "OPEN"))
        ).scalar_one_or_none()
    assert pos is not None, "position should be open after BUY"
    assert pos.symbol == "BTCUSDT"

    monkeypatch.setattr(BinancePublicClient, "get_klines", _fake_klines(candles2))
    r2 = await loop._iteration()
    assert r2["ok"] is True
    assert r2["stop_orders"], f"expected stop-loss exit, got {r2}"

    async with async_session_factory()() as session:
        pos = (
            await session.execute(
                select(PositionModel).where(PositionModel.position_id == pos.position_id)
            )
        ).scalar_one_or_none()
    assert pos is not None and pos.status == "CLOSED"
    assert pos.realized_pnl is not None and pos.realized_pnl < 0

    reset_paper_broker()
    reset_trading_loop()


async def test_loop_hold_when_no_cross(clean_db, monkeypatch) -> None:
    reset_trading_loop()
    reset_paper_broker()
    settings = get_settings()
    _configure(settings)

    flat = [100.0] * 60
    candles = _candles(flat, datetime.now(UTC) - timedelta(minutes=59))
    monkeypatch.setattr(BinancePublicClient, "get_klines", _fake_klines(candles))

    loop = TradingLoop(settings=settings)
    r = await loop._iteration()
    assert r["ok"] is True
    assert r["order"] is None
    assert r["signal"]["action"] == "HOLD"

    reset_paper_broker()
    reset_trading_loop()
