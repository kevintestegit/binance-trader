"""Risk manager + kill switch unit tests (Phase 2)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.config.settings import Settings
from app.domain.candles import Candle, Timeframe  # noqa: F401 used below
from app.domain.positions import Position
from app.domain.signals import Signal, SignalAction
from app.risk.kill_switch import KillSwitch
from app.risk.manager import RiskManager


def _settings(**kwargs: object) -> Settings:
    base = {
        "trading_enabled": True,
        "real_trading_enabled": False,
        "max_position_percent": Decimal("0.10"),
        "max_daily_loss_percent": Decimal("0.03"),
        "max_open_positions": 3,
        "max_orders_per_hour": 10,
        "stop_loss_percent": Decimal("0.02"),
        "take_profit_percent": Decimal("0.04"),
        "max_candle_age_seconds": 7200,
    }
    base.update(kwargs)
    return Settings(**base)  # type: ignore[arg-type]


def _candle(
    price: Decimal = Decimal("100"),
    *,
    closed: bool = True,
    age_seconds: int = 0,
) -> Candle:
    now = datetime.now(timezone.utc)
    close_time = now - timedelta(seconds=age_seconds)
    return Candle(
        symbol="BTCUSDT",
        interval=Timeframe.H1,
        open_time=close_time - timedelta(hours=1),
        close_time=close_time,
        open=price,
        high=price + Decimal("1"),
        low=price - Decimal("1"),
        close=price,
        volume=Decimal("10"),
        quote_volume=Decimal("1000"),
        trades=10,
        is_closed=closed,
    )


def _buy_signal(price: Decimal = Decimal("100")) -> Signal:
    return Signal(
        symbol="BTCUSDT",
        action=SignalAction.BUY,
        price=price,
        strategy="test",
        reason="unit test",
    )


def test_kill_switch_blocks_orders() -> None:
    ks = KillSwitch()
    ks.activate("test")
    rm = RiskManager(settings=_settings(), kill_switch=ks)
    result = rm.evaluate(
        _buy_signal(),
        candle=_candle(),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("0"),
    )
    assert not result.approved
    assert result.quantity == Decimal("0")
    assert result.rule_violated == "kill_switch"
    assert ks.is_active


def test_trading_disabled_by_default_gate() -> None:
    rm = RiskManager(settings=_settings(trading_enabled=False), kill_switch=KillSwitch())
    result = rm.evaluate(
        _buy_signal(),
        candle=_candle(),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("0"),
    )
    assert not result.approved
    assert result.rule_violated == "trading_disabled"
    assert result.quantity == Decimal("0")


def test_real_trading_flag_rejected() -> None:
    # Bypass Settings validator to unit-test RiskManager gate alone
    s = Settings.model_construct(
        trading_enabled=True,
        real_trading_enabled=True,
        execution_mode="paper",
        max_position_percent=Decimal("0.10"),
        max_daily_loss_percent=Decimal("0.03"),
        max_open_positions=3,
        max_orders_per_hour=10,
        stop_loss_percent=Decimal("0.02"),
        take_profit_percent=Decimal("0.04"),
        max_candle_age_seconds=7200,
    )
    # Bypass model validator — misconfigured combo is rejected by risk too
    object.__setattr__(s, "real_trading_enabled", True)
    object.__setattr__(s, "execution_mode", "paper")
    rm = RiskManager(settings=s, kill_switch=KillSwitch())
    result = rm.evaluate(
        _buy_signal(),
        candle=_candle(),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("0"),
    )
    assert not result.approved
    assert result.rule_violated in (
        "real_trading_misconfigured",
        "real_trading_not_supported",
    )


def test_hold_rejected() -> None:
    rm = RiskManager(settings=_settings(), kill_switch=KillSwitch())
    signal = Signal(
        symbol="BTCUSDT",
        action=SignalAction.HOLD,
        price=Decimal("100"),
        strategy="test",
        reason="hold",
    )
    result = rm.evaluate(
        signal,
        candle=_candle(),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("0"),
    )
    assert result.rule_violated == "signal_hold"


def test_position_sizing() -> None:
    rm = RiskManager(
        settings=_settings(bot_atr_sizing=False),
        kill_switch=KillSwitch(),
    )
    result = rm.evaluate(
        _buy_signal(Decimal("100")),
        candle=_candle(Decimal("100")),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("0"),
    )
    assert result.approved
    # 10% of 10000 / 100 = 10
    assert result.quantity == Decimal("10.00000000")
    assert result.stop_loss_price == Decimal("98.00000000")
    assert result.take_profit_price == Decimal("104.00000000")


def test_atr_sizing_reduces_high_vol() -> None:
    rm = RiskManager(
        settings=_settings(
            bot_atr_sizing=True,
            bot_atr_ref_percent=Decimal("0.015"),
            max_position_percent=Decimal("0.10"),
        ),
        kill_switch=KillSwitch(),
    )
    # ATR 3% vs ref 1.5% → scale 0.5 → 5% of equity → qty 5
    result = rm.evaluate(
        _buy_signal(Decimal("100")),
        candle=_candle(Decimal("100")),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("0"),
        atr_percent=Decimal("0.03"),
    )
    assert result.approved
    assert result.quantity == Decimal("5.00000000")


def test_daily_loss_limit() -> None:
    rm = RiskManager(settings=_settings(), kill_switch=KillSwitch())
    result = rm.evaluate(
        _buy_signal(),
        candle=_candle(),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("-400"),  # 4% loss
    )
    assert not result.approved
    assert result.rule_violated == "max_daily_loss"
    assert result.quantity == Decimal("0")


def test_no_martingale() -> None:
    rm = RiskManager(settings=_settings(), kill_switch=KillSwitch())
    open_pos = [Position(symbol="BTCUSDT", quantity=Decimal("1"), entry_price=Decimal("100"))]
    result = rm.evaluate(
        _buy_signal(),
        candle=_candle(),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=open_pos,
        daily_pnl=Decimal("0"),
    )
    assert not result.approved
    assert result.rule_violated == "no_martingale"


def test_stale_candle() -> None:
    rm = RiskManager(
        settings=_settings(max_candle_age_seconds=60),
        kill_switch=KillSwitch(),
    )
    result = rm.evaluate(
        _buy_signal(),
        candle=_candle(age_seconds=120),
        equity=Decimal("10000"),
        quote_balance=Decimal("10000"),
        open_positions=[],
        daily_pnl=Decimal("0"),
    )
    assert result.rule_violated == "candle_stale"


def test_kill_switch_reset_requires_confirm() -> None:
    ks = KillSwitch()
    ks.activate("x")
    assert ks.reset(confirm=False) is False
    assert ks.is_active
    assert ks.reset(confirm=True) is True
    assert not ks.is_active
