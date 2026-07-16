"""Safety: defaults and secret masking (Phase 2)."""

from decimal import Decimal

import pytest

from app.config.settings import Settings, get_settings


def test_default_settings_safe() -> None:
    get_settings.cache_clear()
    s = get_settings()
    assert s.trading_enabled is False
    assert s.real_trading_enabled is False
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


def test_no_real_broker_module() -> None:
    import importlib
    import pkgutil

    import app.execution as execution_pkg

    names = {m.name for m in pkgutil.iter_modules(execution_pkg.__path__)}
    assert "real_broker" not in names
    assert "paper_broker" in names

    from app.execution import paper_broker

    assert hasattr(paper_broker, "PaperBroker")
    assert hasattr(paper_broker.PaperBroker, "submit_order")
    assert hasattr(paper_broker.PaperBroker, "get_balance")
    assert not hasattr(paper_broker, "RealBroker")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.execution.real_broker")
