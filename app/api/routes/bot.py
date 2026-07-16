"""Paper bot control — start / stop / emergency kill switch."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.api.dependencies import KillSwitchDep, SessionDep, SettingsDep
from app.services.trading_loop import get_trading_loop
from app.storage.models import BotStateModel

router = APIRouter()


class EmergencyStopRequest(BaseModel):
    reason: str = "Emergency stop via API"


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
    result = await session.execute(
        select(BotStateModel).where(BotStateModel.key == "main")
    )
    row = result.scalar_one_or_none()
    if row is None:
        row = BotStateModel(key="main")
        session.add(row)
    row.running = running
    row.mode = "paper"
    row.symbol = settings.bot_symbol
    row.interval = settings.bot_interval
    row.emergency_stop = emergency
    row.emergency_reason = emergency_reason
    row.last_error = last_error
    row.iterations = iterations


@router.get("/status")
async def bot_status(
    session: SessionDep,
    settings: SettingsDep,
    kill: KillSwitchDep,
) -> dict[str, object]:
    loop = get_trading_loop()
    st = loop.status()
    return {
        **st,
        "trading_enabled": settings.trading_enabled,
        "mode": "paper",
        "endpoints": {
            "start": "POST /api/bot/start-paper",
            "stop": "POST /api/bot/stop",
            "emergency_stop": "POST /api/bot/emergency-stop",
            "reset_emergency": "POST /api/bot/reset-emergency-stop",
        },
        "emergency_stop": kill.is_active,
    }


@router.post("/start-paper")
async def bot_start_paper(
    session: SessionDep,
    settings: SettingsDep,
) -> dict[str, object]:
    """Start the paper trading loop (never real money)."""
    loop = get_trading_loop()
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
        "mode": "paper",
        "real_trading": False,
        "message": result.get("message", "ok")
        + " — PaperBroker only, no live orders.",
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
