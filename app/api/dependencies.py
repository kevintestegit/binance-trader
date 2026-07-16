"""FastAPI dependency providers."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import Settings, get_settings
from app.exchange.binance_rest import BinanceRestClient
from app.execution.paper_broker import PaperBroker, get_paper_broker
from app.risk.kill_switch import KillSwitch, get_kill_switch
from app.risk.manager import RiskManager
from app.storage.database import get_async_session


async def settings_dep() -> Settings:
    return get_settings()


async def exchange_dep(
    settings: Annotated[Settings, Depends(settings_dep)],
) -> AsyncGenerator[BinanceRestClient, None]:
    client = BinanceRestClient(
        base_url=settings.binance_base_url,
        timeout=settings.binance_timeout_seconds,
    )
    try:
        yield client
    finally:
        await client.close()


async def risk_manager_dep(
    settings: Annotated[Settings, Depends(settings_dep)],
) -> RiskManager:
    return RiskManager(settings=settings, kill_switch=get_kill_switch())


async def paper_broker_dep(
    settings: Annotated[Settings, Depends(settings_dep)],
) -> PaperBroker:
    return get_paper_broker(settings)


def kill_switch_dep() -> KillSwitch:
    return get_kill_switch()


SettingsDep = Annotated[Settings, Depends(settings_dep)]
SessionDep = Annotated[AsyncSession, Depends(get_async_session)]
ExchangeDep = Annotated[BinanceRestClient, Depends(exchange_dep)]
RiskDep = Annotated[RiskManager, Depends(risk_manager_dep)]
BrokerDep = Annotated[PaperBroker, Depends(paper_broker_dep)]
KillSwitchDep = Annotated[KillSwitch, Depends(kill_switch_dep)]
