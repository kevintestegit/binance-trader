"""API route modules — Phase 4 surface."""

from fastapi import APIRouter

from app.api.routes import (
    account,
    agent,
    backtests,
    bot,
    health,
    market,
    orders,
    positions,
    signals,
)

api_router = APIRouter(prefix="/api")

# Health also available under /api/health
api_router.include_router(health.router, tags=["health"])
api_router.include_router(market.router, prefix="/market", tags=["market"])
api_router.include_router(signals.router, prefix="/signals", tags=["signals"])
api_router.include_router(positions.router, prefix="/positions", tags=["positions"])
api_router.include_router(orders.router, prefix="/orders", tags=["orders"])
api_router.include_router(backtests.router, prefix="/backtests", tags=["backtests"])
api_router.include_router(bot.router, prefix="/bot", tags=["bot"])
api_router.include_router(agent.router, prefix="/agent", tags=["agent"])
api_router.include_router(account.router, prefix="/account", tags=["account"])
