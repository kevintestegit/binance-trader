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
        "real_trading": settings.execution_mode == "live",
        "real_money": settings.execution_mode == "live" and settings.live_orders_armed,
        "real_trading_enabled": settings.real_trading_enabled,
        "broker": broker_name(settings),
        "database": "sqlite" if settings.is_sqlite else "postgresql",
    }


@router.get("/safety")
async def safety(settings: SettingsDep, kill: KillSwitchDep) -> dict[str, object]:
    from app.execution.factory import broker_name

    return {
        "real_trading_supported": True,
        "real_trading_enabled_config": settings.real_trading_enabled,
        "trading_enabled": settings.trading_enabled,
        "execution_mode": settings.execution_mode,
        "broker": broker_name(settings),
        "futures_supported": False,
        "margin_supported": False,
        "leverage_supported": False,
        "kill_switch": kill.status(),
        "message": (
            "Live trading requires EXECUTION_MODE=live + REAL_TRADING_ENABLED=true + "
            "LIVE_TRADING_ACK=I_UNDERSTAND_RISK. "
            "RiskManager evaluates 10 rules before every order."
        ),
    }
