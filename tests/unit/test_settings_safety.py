"""Safety: defaults and secret masking (Phase 2)."""

from decimal import Decimal

import pytest

from app.config.settings import Settings, get_settings


def test_default_settings_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    # Isolate from developer .env (which may be testnet for local use)
    for key in (
        "EXECUTION_MODE",
        "TRADING_ENABLED",
        "REAL_TRADING_ENABLED",
        "LIVE_TRADING_ACK",
        "BOT_ENABLED",
        "BOT_AUTO_START",
    ):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.trading_enabled is False
    assert s.real_trading_enabled is False
    assert s.execution_mode == "paper"
    assert isinstance(s.initial_paper_balance, Decimal)
    assert isinstance(s.max_position_percent, Decimal)
    assert isinstance(s.stop_loss_percent, Decimal)
    assert isinstance(s.take_profit_percent, Decimal)
    assert isinstance(s.paper_fee_percent, Decimal)
    assert isinstance(s.paper_slippage_percent, Decimal)


def test_decimal_from_string_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INITIAL_PAPER_BALANCE", "12345.67")
    monkeypatch.setenv("MAX_POSITION_PERCENT", "0.05")
    get_settings.cache_clear()
    s = Settings()
    assert s.initial_paper_balance == Decimal("12345.67")
    assert s.max_position_percent == Decimal("0.05")
    get_settings.cache_clear()


def test_float_money_rejected() -> None:
    with pytest.raises(Exception):
        Settings(initial_paper_balance=1000.5)  # type: ignore[arg-type]


def test_masked_dict_hides_secrets() -> None:
    s = Settings(
        telegram_bot_token="1234567890:ABCDEF",
        telegram_chat_id="99887766",
    )
    masked = s.masked_dict()
    assert "1234567890:ABCDEF" not in str(masked["telegram_bot_token"])
    assert "***" in masked["telegram_bot_token"]
    assert masked["trading_enabled"] is False
    assert masked["real_trading_enabled"] is False


def test_real_trading_without_live_forbidden() -> None:
    with pytest.raises(Exception):
        Settings(real_trading_enabled=True)


def test_live_mode_requires_ack() -> None:
    with pytest.raises(Exception):
        Settings(
            execution_mode="live",
            real_trading_enabled=True,
            live_trading_ack="nope",
        )


def test_live_mode_armed_with_ack() -> None:
    s = Settings(
        execution_mode="live",
        real_trading_enabled=True,
        live_trading_ack="I_UNDERSTAND_RISK",
        trading_enabled=True,
        binance_live_api_key="x",
        binance_live_api_secret="y",
    )
    assert s.is_live_mode is True
    assert s.live_orders_armed is True


def test_broker_modules() -> None:
    import importlib
    import pkgutil

    import app.execution as execution_pkg

    names = {m.name for m in pkgutil.iter_modules(execution_pkg.__path__)}
    assert "real_broker" not in names  # legacy name blocked
    assert "paper_broker" in names
    assert "testnet_broker" in names
    assert "live_broker" in names

    from app.execution import paper_broker, live_broker

    assert hasattr(paper_broker, "PaperBroker")
    assert hasattr(live_broker, "LiveBroker")
    assert hasattr(live_broker.LiveBroker, "submit_order")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.execution.real_broker")
