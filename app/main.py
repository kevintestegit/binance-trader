"""FastAPI application entrypoint.

Educational paper-trading platform only — no real money paths.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import __version__
from app.api.routes import api_router
from app.api.routes import health as health_routes
from app.config.logging import get_logger, setup_logging
from app.config.settings import get_settings
from app.services.trading_loop import get_trading_loop
from app.storage.database import dispose_engine, init_db

logger = get_logger(__name__)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    setup_logging(settings.log_level)
    logger.info(
        "Starting %s v%s | env=%s | broker=PaperBroker | trading_enabled=%s | real_trading=%s",
        settings.app_name,
        __version__,
        settings.app_env,
        settings.trading_enabled,
        settings.real_trading_enabled,
    )
    logger.info("Settings (masked): %s", settings.masked_dict())

    await init_db()
    logger.info(
        "Database initialized (%s)",
        "sqlite" if settings.is_sqlite else "postgresql",
    )

    loop = get_trading_loop()
    # Keep agent running on this machine when enabled (realtime loop)
    auto = bool(getattr(settings, "bot_auto_start", False) or settings.bot_enabled)
    if auto and settings.trading_enabled:
        result = await loop.start()
        logger.info("Auto-start realtime agent: %s", result)
    else:
        logger.info(
            "Agent idle — press Start on dashboard (BOT_AUTO_START/BOT_ENABLED to auto-run)"
        )

    yield

    if loop.is_running:
        await loop.stop()
    await dispose_engine()
    logger.info("Shutdown complete")


def create_app() -> FastAPI:
    """Application factory with dashboard and Phase 4 API surface."""
    settings = get_settings()

    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "Educational Binance Spot **paper-trading** platform. "
            "Real money trading is not supported. Only PaperBroker is available."
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # GET /health (required by Phase 4)
    application.include_router(health_routes.router, tags=["health"])
    # GET /api/...
    application.include_router(api_router)

    application.mount(
        "/static",
        StaticFiles(directory=str(BASE_DIR / "static")),
        name="static",
    )

    @application.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def dashboard(request: Request) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request,
            "dashboard.html",
            {
                "app_name": settings.app_name,
                "version": __version__,
                "broker": "PaperBroker",
                "trading_enabled": settings.trading_enabled,
            },
        )

    return application


app = create_app()


def run() -> None:
    """CLI entrypoint: ``binance-trader`` or ``python -m app.main``."""
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug and settings.app_env == "development",
    )


if __name__ == "__main__":
    run()
