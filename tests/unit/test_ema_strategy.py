"""EMA strategy unit tests — pure, no side effects."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.domain.candles import Candle, Timeframe
from app.domain.signals import SignalAction
from app.strategies.ema_cross import EmaCrossStrategy


def _candles(prices: list[Decimal], *, closed: bool = True) -> list[Candle]:
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    out: list[Candle] = []
    for i, px in enumerate(prices):
        out.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=base + timedelta(hours=i),
                close_time=base + timedelta(hours=i, minutes=59),
                open=px,
                high=px + Decimal("0.1"),
                low=px - Decimal("0.1"),
                close=px,
                volume=Decimal("1"),
                quote_volume=px,
                trades=1,
                is_closed=closed if i < len(prices) - 1 else closed,
            )
        )
    return out


def test_name_default() -> None:
    assert EmaCrossStrategy().name == "ema_cross_9_21"


def test_insufficient_data_returns_none() -> None:
    strategy = EmaCrossStrategy(fast_period=9, slow_period=21, use_confirmations=False)
    assert strategy.generate(_candles([Decimal("100")] * 5)) is None


def test_generate_returns_valid_signal(sample_candles) -> None:
    strategy = EmaCrossStrategy(fast_period=5, slow_period=12, use_confirmations=False)
    signal = strategy.generate(sample_candles)
    assert signal is not None
    assert signal.symbol == "BTCUSDT"
    assert signal.action in (SignalAction.BUY, SignalAction.SELL, SignalAction.HOLD)
    assert signal.strategy == "ema_cross_5_12"
    assert signal.price > Decimal("0")


def test_confirmations_mode_still_returns_signal(sample_candles) -> None:
    strategy = EmaCrossStrategy(
        fast_period=5,
        slow_period=12,
        trend_period=20,
        use_confirmations=True,
    )
    signal = strategy.generate(sample_candles)
    assert signal is not None
    assert signal.action in (SignalAction.BUY, SignalAction.SELL, SignalAction.HOLD)
    assert "confirmations" in (signal.metadata or {})


def test_ignores_unclosed_candles() -> None:
    strategy = EmaCrossStrategy(fast_period=3, slow_period=5, use_confirmations=False)
    # only open candles → effectively no data
    open_only = _candles([Decimal("100")] * 20, closed=False)
    assert strategy.generate(open_only) is None


def test_params_validation() -> None:
    with pytest.raises(ValueError):
        EmaCrossStrategy(fast_period=21, slow_period=9)


def test_strategy_is_pure(sample_candles) -> None:
    """generate must not mutate candles and needs no external state."""
    strategy = EmaCrossStrategy(fast_period=5, slow_period=12, use_confirmations=True)
    before = [c.close for c in sample_candles]
    _ = strategy.generate(sample_candles)
    after = [c.close for c in sample_candles]
    assert before == after
