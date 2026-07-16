"""Decimal EMA unit tests."""

from decimal import Decimal

import pytest

from app.domain.candles import Candle, Timeframe
from app.market.indicators import ema, ema_series
from datetime import datetime, timedelta, timezone


def test_ema_warmup_none() -> None:
    prices = [Decimal("10"), Decimal("11"), Decimal("12")]
    out = ema(prices, period=5)
    assert out == [None, None, None]


def test_ema_seed_is_sma() -> None:
    prices = [Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4"), Decimal("5")]
    out = ema(prices, period=5)
    # SMA(1..5) = 3
    assert out[4] == Decimal("3.00000000")
    assert all(v is None for v in out[:4])


def test_ema_does_not_mutate_input() -> None:
    prices = [Decimal("1"), Decimal("2"), Decimal("3"), Decimal("4")]
    original = list(prices)
    _ = ema(prices, period=2)
    assert list(prices) == original


def test_ema_rejects_float() -> None:
    with pytest.raises(TypeError):
        ema([1.5, 2.0], period=2)  # type: ignore[list-item]


def test_atr_percent_positive_on_trending_bars() -> None:
    from datetime import datetime, timedelta, timezone

    from app.domain.candles import Candle, Timeframe
    from app.market.indicators import atr_percent

    t0 = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candles = []
    for i in range(30):
        c = Decimal(str(100 + i))
        candles.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=t0 + timedelta(hours=i),
                close_time=t0 + timedelta(hours=i + 1) - timedelta(milliseconds=1),
                open=c,
                high=c + Decimal("2"),
                low=c - Decimal("2"),
                close=c,
                volume=Decimal("10"),
                quote_volume=Decimal("1000"),
                trades=5,
                is_closed=True,
            )
        )
    ap = atr_percent(candles, 14)
    assert ap is not None
    assert ap > 0


def test_ema_series_uses_close() -> None:
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    candles = []
    for i, px in enumerate([Decimal("10"), Decimal("11"), Decimal("12"), Decimal("13")]):
        candles.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=base + timedelta(hours=i),
                close_time=base + timedelta(hours=i, minutes=59),
                open=px,
                high=px,
                low=px,
                close=px,
                volume=Decimal("1"),
                quote_volume=Decimal("1"),
                trades=1,
            )
        )
    series = ema_series(candles, 3)
    assert series[0] is None
    assert series[1] is None
    assert series[2] is not None
