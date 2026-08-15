"""Async SQLAlchemy engine and session management.

Supports SQLite (``sqlite+aiosqlite:///./data/trader.db``) and PostgreSQL
(``postgresql+asyncpg://...``) via ``DATABASE_URL``.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC
from pathlib import Path

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app.config.settings import get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    """Return (and lazily create) the global async engine."""
    global _engine, _session_factory
    if _engine is None:
        settings = get_settings()
        url = settings.database_url

        if settings.is_sqlite:
            path_part = url.split("///")[-1]
            db_path = Path(path_part)
            if not db_path.is_absolute():
                db_path = Path.cwd() / db_path
            db_path.parent.mkdir(parents=True, exist_ok=True)

        connect_args: dict[str, object] = {}
        pool_kwargs: dict[str, object] = {}
        if settings.is_sqlite:
            connect_args["check_same_thread"] = False
            # Single connection serializes all sessions (no "database is
            # locked" between the loop session and broker sessions).
            pool_kwargs["poolclass"] = StaticPool

        _engine = create_async_engine(
            url,
            echo=settings.debug and settings.app_env == "development",
            connect_args=connect_args,
            pool_pre_ping=not settings.is_sqlite,
            **pool_kwargs,
        )
        _session_factory = async_sessionmaker(
            bind=_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _engine


def async_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the session factory, initializing engine if needed."""
    global _session_factory
    if _session_factory is None:
        get_engine()
    assert _session_factory is not None
    return _session_factory


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency: yield an async DB session (commit on success)."""
    factory = async_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# Backward-compatible alias
get_session = get_async_session


async def init_db() -> None:
    """Create all tables if they do not exist (dev convenience)."""
    from app.storage.models import Base

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def prune_old_data(signal_days: int = 7, candle_days: int = 30) -> None:
    """Delete old signals/snapshots/candles so the SQLite file stays small.

    ponytail: crude row-count ceiling — candles keep only ~30 days because
    the collector re-fetches recent history anyway on each start.
    """
    from datetime import datetime, timedelta

    from sqlalchemy import delete

    from app.storage.models import AccountSnapshotModel, CandleModel, SignalModel

    async with async_session_factory()() as session:
        cutoff_sig = datetime.now(UTC) - timedelta(days=signal_days)
        cutoff_cdl = datetime.now(UTC) - timedelta(days=candle_days)
        await session.execute(delete(SignalModel).where(SignalModel.created_at < cutoff_sig))
        await session.execute(
            delete(AccountSnapshotModel).where(AccountSnapshotModel.created_at < cutoff_sig)
        )
        await session.execute(delete(CandleModel).where(CandleModel.open_time < cutoff_cdl))
        await session.commit()


async def dispose_engine() -> None:
    """Dispose engine (tests / shutdown)."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
