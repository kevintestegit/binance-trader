"""Domain model unit tests (Phase 2)."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.domain.candles import Candle, Timeframe
from app.domain.orders import Order, OrderSide, OrderType
from app.domain.positions import Position
from app.domain.risk import RiskDecision
from app.domain.signals import Signal, SignalAction, SignalStrength


def test_order_requires_positive_quantity() -> None:
    with pytest.raises(ValueError):
        Order(
            symbol="btcusdt",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0"),
        )


def test_order_mark_filled_uses_decimal() -> None:
    order = Order(
        symbol="btcusdt",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.01"),
    )
    order.mark_filled(Decimal("50000.12"), fee=Decimal("0.5"))
    assert order.filled_price == Decimal("50000.12")
    assert order.quote_amount == Decimal("500.00120000")
    assert order.status.value == "FILLED"


def test_position_pnl() -> None:
    pos = Position(
        symbol="ETHUSDT",
        quantity=Decimal("2"),
        entry_price=Decimal("1000"),
    )
    assert pos.unrealized_pnl(Decimal("1100")) == Decimal("200.00000000")
    pnl = pos.close(Decimal("1050"))
    assert pnl == Decimal("100.00000000")
    assert pos.status.value == "CLOSED"


def test_signal_actionable() -> None:
    s = Signal(
        symbol="BTCUSDT",
        action=SignalAction.BUY,
        strength=SignalStrength.MODERATE,
        price=Decimal("1"),
        strategy="test",
        reason="x",
    )
    assert s.is_actionable
    assert s.symbol == "BTCUSDT"


def test_candle_from_binance_kline() -> None:
    row = [
        1_700_000_000_000,
        "100.5",
        "110.0",
        "99.0",
        "105.25",
        "12.5",
        1_700_000_359_999,
        "1300.0",
        42,
        "0",
        "0",
        "0",
    ]
    c = Candle.from_binance_kline("btcusdt", "1h", row)
    assert c.symbol == "BTCUSDT"
    assert c.open == Decimal("100.5")
    assert c.high == Decimal("110.0")
    assert c.low == Decimal("99.0")
    assert c.close == Decimal("105.25")
    assert c.open_time.tzinfo is not None
    assert c.is_closed is True


def test_candle_rejects_high_below_low() -> None:
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="high"):
        Candle(
            symbol="BTCUSDT",
            interval=Timeframe.H1,
            open_time=now,
            close_time=now,
            open=Decimal("100"),
            high=Decimal("90"),
            low=Decimal("95"),
            close=Decimal("100"),
            volume=Decimal("1"),
            quote_volume=Decimal("1"),
            trades=1,
        )


def test_risk_decision_reject_zero_qty() -> None:
    d = RiskDecision.reject("nope", "rule_x")
    assert d.approved is False
    assert d.quantity == Decimal("0")
    assert d.rule_violated == "rule_x"
