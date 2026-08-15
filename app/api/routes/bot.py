"""Bot control — start / stop / emergency kill switch across all execution modes."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.dependencies import KillSwitchDep, SessionDep, SettingsDep
from app.domain.candles import Timeframe
from app.services.trading_loop import get_trading_loop
from app.storage.models import BotStateModel

router = APIRouter()


class EmergencyStopRequest(BaseModel):
    reason: str = "Emergency stop via API"


class BotConfigRequest(BaseModel):
    """Runtime agent config — applies to all execution modes."""

    symbol: str | None = None
    interval: str | None = None
    poll_seconds: int | None = Field(default=None, ge=1, le=300)
    ema_fast: int | None = Field(default=None, ge=2, le=100)
    ema_slow: int | None = Field(default=None, ge=3, le=300)
    trend_period: int | None = Field(default=None, ge=10, le=500)
    use_confirmations: bool | None = None
    min_signal_strength: str | None = None  # WEAK|MODERATE|STRONG
    max_position_percent: str | None = None
    stop_loss_percent: str | None = None
    take_profit_percent: str | None = None


class BotStartRequest(BaseModel):
    """Optional overrides applied before start (chart pair → agent)."""

    symbol: str | None = None
    interval: str | None = None


async def _persist_bot_state(
    session: SessionDep,
    settings: SettingsDep,
    *,
    running: bool,
    emergency: bool = False,
    emergency_reason: str | None = None,
    last_error: str | None = None,
    iterations: int = 0,
) -> None:
    result = await session.execute(select(BotStateModel).where(BotStateModel.key == "main"))
    row = result.scalar_one_or_none()
    if row is None:
        row = BotStateModel(key="main")
        session.add(row)
    row.running = running
    row.mode = settings.execution_mode
    row.symbol = settings.bot_symbol
    row.interval = settings.bot_interval
    row.emergency_stop = emergency
    row.emergency_reason = emergency_reason
    row.last_error = last_error
    row.iterations = iterations


def _apply_bot_config(
    settings: SettingsDep, body: BotConfigRequest | BotStartRequest
) -> dict[str, Any]:
    """Mutate runtime settings used by the agent loop."""
    applied: dict[str, Any] = {}
    if getattr(body, "symbol", None):
        settings.bot_symbol = str(body.symbol).upper().strip()
        applied["symbol"] = settings.bot_symbol
    if getattr(body, "interval", None):
        raw = str(body.interval).strip()
        try:
            tf = Timeframe.from_str(raw)
            settings.bot_interval = tf.value
            applied["interval"] = settings.bot_interval
        except ValueError as exc:
            raise ValueError(str(exc)) from exc

    if isinstance(body, BotConfigRequest):
        if body.poll_seconds is not None:
            settings.bot_poll_seconds = int(body.poll_seconds)
            applied["poll_seconds"] = settings.bot_poll_seconds
        if body.ema_fast is not None:
            settings.bot_ema_fast = int(body.ema_fast)
            applied["ema_fast"] = settings.bot_ema_fast
        if body.ema_slow is not None:
            settings.bot_ema_slow = int(body.ema_slow)
            applied["ema_slow"] = settings.bot_ema_slow
        if body.trend_period is not None:
            settings.bot_trend_period = int(body.trend_period)
            applied["trend_period"] = settings.bot_trend_period
        if body.use_confirmations is not None:
            settings.bot_use_confirmations = bool(body.use_confirmations)
            applied["use_confirmations"] = settings.bot_use_confirmations
        if body.min_signal_strength:
            settings.bot_min_signal_strength = body.min_signal_strength.upper()
            applied["min_signal_strength"] = settings.bot_min_signal_strength
        if body.max_position_percent is not None:
            settings.max_position_percent = Decimal(str(body.max_position_percent))
            applied["max_position_percent"] = str(settings.max_position_percent)
        if body.stop_loss_percent is not None:
            settings.stop_loss_percent = Decimal(str(body.stop_loss_percent))
            applied["stop_loss_percent"] = str(settings.stop_loss_percent)
        if body.take_profit_percent is not None:
            settings.take_profit_percent = Decimal(str(body.take_profit_percent))
            applied["take_profit_percent"] = str(settings.take_profit_percent)

        if settings.bot_ema_fast >= settings.bot_ema_slow:
            raise ValueError("ema_fast must be < ema_slow")
    return applied


@router.get("/config")
async def bot_get_config(settings: SettingsDep) -> dict[str, object]:
    return {
        "symbol": settings.bot_symbol,
        "interval": settings.bot_interval,
        "poll_seconds": settings.bot_poll_seconds,
        "ema_fast": settings.bot_ema_fast,
        "ema_slow": settings.bot_ema_slow,
        "trend_period": getattr(settings, "bot_trend_period", 50),
        "use_confirmations": getattr(settings, "bot_use_confirmations", True),
        "min_signal_strength": getattr(settings, "bot_min_signal_strength", "MODERATE"),
        "max_position_percent": str(settings.max_position_percent),
        "stop_loss_percent": str(settings.stop_loss_percent),
        "take_profit_percent": str(settings.take_profit_percent),
        "trading_enabled": settings.trading_enabled,
        "execution_mode": settings.execution_mode,
        "real_money": False,
        "note": (
            "Nenhum bot garante lucro. Isto opera paper/testnet (fundos fake). "
            "Mercado real tem taxas, slippage e regimes que quebram backtests."
        ),
    }


@router.post("/config")
async def bot_set_config(
    body: BotConfigRequest,
    settings: SettingsDep,
) -> dict[str, object]:
    try:
        applied = _apply_bot_config(settings, body)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    from app.config.settings import write_env_keys

    env_key = {
        "symbol": "BOT_SYMBOL",
        "interval": "BOT_INTERVAL",
        "poll_seconds": "BOT_POLL_SECONDS",
        "ema_fast": "BOT_EMA_FAST",
        "ema_slow": "BOT_EMA_SLOW",
        "trend_period": "BOT_TREND_PERIOD",
        "use_confirmations": "BOT_USE_CONFIRMATIONS",
        "min_signal_strength": "BOT_MIN_SIGNAL_STRENGTH",
        "max_position_percent": "MAX_POSITION_PERCENT",
        "stop_loss_percent": "STOP_LOSS_PERCENT",
        "take_profit_percent": "TAKE_PROFIT_PERCENT",
    }
    updates: dict[str, str] = {}
    for key, env in env_key.items():
        if key not in applied:
            continue
        val = str(applied[key])
        if key == "use_confirmations":
            val = val.lower()
        elif key == "symbol":
            val = val.upper()
        updates[env] = val
    if updates:
        try:
            write_env_keys(updates)
        except Exception as exc:
            return {"ok": False, "error": f"Config applied but .env write failed: {exc}"}
    return {
        "ok": True,
        "applied": applied,
        "config": await bot_get_config(settings),
        "real_money": False,
        "persisted": True,
    }


@router.get("/status")
async def bot_status(
    session: SessionDep,
    settings: SettingsDep,
    kill: KillSwitchDep,
) -> dict[str, object]:
    loop = get_trading_loop()
    st = loop.status()
    out: dict[str, object] = {
        **st,
        "trading_enabled": settings.trading_enabled,
        "execution_mode": settings.execution_mode,
        "mode": settings.execution_mode,
        "endpoints": {
            "start": "POST /api/bot/start-paper",
            "stop": "POST /api/bot/stop",
            "config": "GET|POST /api/bot/config",
            "emergency_stop": "POST /api/bot/emergency-stop",
            "reset_emergency": "POST /api/bot/reset-emergency-stop",
            "agent_live": "GET /api/agent/live",
        },
        "emergency_stop": kill.is_active,
        "real_money": False,
    }
    # Fallback to last persisted run when the loop is idle this session
    if not st.get("running"):
        result = await session.execute(select(BotStateModel).where(BotStateModel.key == "main"))
        row = result.scalar_one_or_none()
        if row is not None and row.updated_at is not None:
            out["persisted"] = {
                "running": row.running,
                "mode": row.mode,
                "symbol": row.symbol,
                "interval": row.interval,
                "emergency_stop": row.emergency_stop,
                "last_error": row.last_error,
                "iterations": row.iterations,
                "updated_at": row.updated_at.isoformat(),
            }
    return out


@router.post("/start-paper")
async def bot_start_paper(
    session: SessionDep,
    settings: SettingsDep,
    body: BotStartRequest | None = None,
) -> dict[str, object]:
    """Start the agent loop (paper, testnet, or live based on EXECUTION_MODE)."""
    if body is not None:
        try:
            _apply_bot_config(settings, body)
        except ValueError as exc:
            return {
                "ok": False,
                "message": str(exc),
                "real_money": False,
            }
    loop = get_trading_loop()
    # Keep loop.settings in sync with app settings singleton
    loop.settings = settings
    result = await loop.start()
    await _persist_bot_state(
        session,
        settings,
        running=loop.is_running,
        emergency=loop.kill_switch.is_active,
        emergency_reason=loop.kill_switch.reason or None,
        iterations=int(loop.status().get("iterations", 0)),
    )
    return {
        **result,
        "mode": settings.execution_mode,
        "execution_mode": settings.execution_mode,
        "symbol": settings.bot_symbol,
        "interval": settings.bot_interval,
        "real_trading": False,
        "real_money": False,
        "message": result.get("message", "ok"),
    }


@router.post("/stop")
async def bot_stop(
    session: SessionDep,
    settings: SettingsDep,
) -> dict[str, object]:
    loop = get_trading_loop()
    result = await loop.stop()
    await _persist_bot_state(
        session,
        settings,
        running=False,
        emergency=loop.kill_switch.is_active,
        emergency_reason=loop.kill_switch.reason or None,
    )
    return {**result, "mode": "paper"}


@router.post("/emergency-stop")
async def emergency_stop(
    body: EmergencyStopRequest,
    session: SessionDep,
    settings: SettingsDep,
    kill: KillSwitchDep,
) -> dict[str, object]:
    """Maximum-priority halt: engage kill switch and stop the paper loop."""
    kill.activate(body.reason)
    loop = get_trading_loop()
    if loop.is_running:
        await loop.stop()
    await _persist_bot_state(
        session,
        settings,
        running=False,
        emergency=True,
        emergency_reason=body.reason,
    )
    return {
        "ok": True,
        "emergency_stop": True,
        "kill_switch": kill.status(),
        "message": "Emergency stop engaged — all paper risk rejected until reset",
    }


@router.post("/reset-emergency-stop")
async def reset_emergency_stop(
    session: SessionDep,
    settings: SettingsDep,
    kill: KillSwitchDep,
) -> dict[str, object]:
    """Reset kill switch (requires explicit confirm inside KillSwitch)."""
    ok = kill.reset(confirm=True)
    await _persist_bot_state(
        session,
        settings,
        running=False,
        emergency=not ok or kill.is_active,
        emergency_reason=None if ok else kill.reason,
    )
    return {
        "ok": ok,
        "emergency_stop": kill.is_active,
        "kill_switch": kill.status(),
    }


# Legacy aliases used by older dashboard / scripts
@router.post("/start")
async def bot_start_alias(
    session: SessionDep,
    settings: SettingsDep,
) -> dict[str, object]:
    return await bot_start_paper(session, settings)


@router.post("/kill-switch/engage")
async def kill_engage_alias(
    body: EmergencyStopRequest,
    session: SessionDep,
    settings: SettingsDep,
    kill: KillSwitchDep,
) -> dict[str, object]:
    return await emergency_stop(body, session, settings, kill)


@router.post("/kill-switch/reset")
async def kill_reset_alias(
    session: SessionDep,
    settings: SettingsDep,
    kill: KillSwitchDep,
) -> dict[str, object]:
    return await reset_emergency_stop(session, settings, kill)


@router.post("/tick")
async def bot_tick() -> dict[str, object]:
    """Run a single paper iteration without background loop."""
    loop = get_trading_loop()
    return await loop.run_once()
