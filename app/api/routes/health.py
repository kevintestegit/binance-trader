"""Health and safety endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from app import __version__
from app.api.dependencies import KillSwitchDep, SettingsDep

router = APIRouter()


@router.get("/health")
async def health(settings: SettingsDep) -> dict[str, object]:
    """Liveness + safety summary (also mounted at app root ``/health``)."""
    from app.execution.factory import broker_name

    return {
        "status": "ok",
        "app": settings.app_name,
        "version": __version__,
        "env": settings.app_env,
        "trading_enabled": settings.trading_enabled,
        "execution_mode": settings.execution_mode,
        "real_trading": False,
        "real_money": False,
        "real_trading_enabled": settings.real_trading_enabled,
        "broker": broker_name(settings),
        "database": "sqlite" if settings.is_sqlite else "postgresql",
    }


@router.get("/safety")
async def safety(settings: SettingsDep, kill: KillSwitchDep) -> dict[str, object]:
    return {
        "real_trading_supported": False,
        "real_trading_enabled_config": settings.real_trading_enabled,
        "trading_enabled": settings.trading_enabled,
        "broker": "PaperBroker",
        "futures_supported": False,
        "margin_supported": False,
        "leverage_supported": False,
        "kill_switch": kill.status(),
        "message": (
            "Educational paper-trading only. No RealBroker. "
            "REAL_TRADING_ENABLED is rejected by RiskManager."
        ),
    }
