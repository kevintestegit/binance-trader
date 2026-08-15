"""Broker factory — returns the appropriate broker for the configured execution mode."""

from __future__ import annotations

import contextlib

from app.config.settings import Settings, get_settings
from app.execution.base import Broker
from app.execution.paper_broker import get_paper_broker
from app.execution.testnet_broker import get_testnet_broker


def get_active_broker(settings: Settings | None = None) -> Broker:
    """Return the broker for current EXECUTION_MODE."""
    s = settings or get_settings()
    if s.execution_mode == "live":
        from app.execution.live_broker import get_live_broker

        return get_live_broker(s)
    if s.execution_mode == "testnet":
        return get_testnet_broker(s)
    return get_paper_broker(s)


def broker_name(settings: Settings | None = None) -> str:
    s = settings or get_settings()
    if s.execution_mode == "live":
        return "LiveBroker"
    if s.is_testnet_mode:
        return "TestnetBroker"
    return "PaperBroker"


def reset_all_brokers() -> None:
    """Clear broker singletons after mode/key change."""
    from app.execution.paper_broker import reset_paper_broker
    from app.execution.testnet_broker import reset_testnet_broker

    try:
        from app.execution.live_broker import reset_live_broker

        reset_live_broker()
    except Exception:
        pass
    with contextlib.suppress(Exception):
        reset_testnet_broker()
    with contextlib.suppress(Exception):
        reset_paper_broker()
