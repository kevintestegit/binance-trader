"""Async SQLAlchemy engine and session management.

Supports SQLite (``sqlite+aiosqlite:///./data/trader.db``) and PostgreSQL
(``postgresql+asyncpg://...``) via ``DATABASE_URL``.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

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
        if settings.is_sqlite:
            connect_args["check_same_thread"] = False

        _engine = create_async_engine(
            url,
            echo=settings.debug and settings.app_env == "development",
            connect_args=connect_args,
            pool_pre_ping=not settings.is_sqlite,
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


async def dispose_engine() -> None:
    """Dispose engine (tests / shutdown)."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
