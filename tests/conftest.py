"""Shared pytest fixtures."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Force safe test env before app imports
os.environ["REAL_TRADING_ENABLED"] = "false"
os.environ["TRADING_ENABLED"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["DEBUG"] = "false"
os.environ["BOT_ENABLED"] = "false"
os.environ["TELEGRAM_ENABLED"] = "false"

TEST_DB = Path(__file__).resolve().parent / "test_trader.db"
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{TEST_DB.as_posix()}"


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    from app.config.settings import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def sample_candles():
    from app.domain.candles import Candle, Timeframe

    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candles = []
    price = Decimal("100")
    for i in range(60):
        # mild uptrend with noise
        open_p = price
        close_p = price + Decimal("0.5") if i % 5 != 0 else price - Decimal("0.3")
        high_p = max(open_p, close_p) + Decimal("0.2")
        low_p = min(open_p, close_p) - Decimal("0.2")
        candles.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=base + timedelta(hours=i),
                close_time=base + timedelta(hours=i, minutes=59, seconds=59),
                open=open_p,
                high=high_p,
                low=low_p,
                close=close_p,
                volume=Decimal("10"),
                quote_volume=Decimal("1000"),
                trades=100,
            )
        )
        price = close_p
    return candles


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    from app.storage.models import Base

    if TEST_DB.exists():
        TEST_DB.unlink()

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{TEST_DB.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        yield session
        await session.rollback()

    await engine.dispose()
    if TEST_DB.exists():
        TEST_DB.unlink()


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    from app.config.settings import get_settings
    from app.execution.paper_broker import reset_paper_broker
    from app.main import app
    from app.storage.database import dispose_engine, init_db

    get_settings.cache_clear()
    reset_paper_broker()
    if TEST_DB.exists():
        TEST_DB.unlink()
    await dispose_engine()
    await init_db()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    reset_paper_broker()
    await dispose_engine()
    if TEST_DB.exists():
        TEST_DB.unlink()
