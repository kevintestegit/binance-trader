"""Donchian breakout strategy unit tests — pure, no side effects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain.candles import Candle, Timeframe
from app.domain.signals import SignalAction
from app.strategies.donchian import DonchianBreakoutStrategy

BASE = datetime(2024, 1, 1, tzinfo=UTC)


def _candles(closes: list[float], highs: list[float] | None = None) -> list[Candle]:
    highs = highs or [c + 1.0 for c in closes]
    lows = [c - 1.0 for c in closes]
    out = []
    for i, px in enumerate(closes):
        out.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H4,
                open_time=BASE + timedelta(hours=4 * i),
                close_time=BASE + timedelta(hours=4 * i, minutes=239),
                open=Decimal(str(px)),
                high=Decimal(str(highs[i])),
                low=Decimal(str(lows[i])),
                close=Decimal(str(px)),
                volume=Decimal("100"),
                quote_volume=Decimal(str(px * 100)),
                trades=100,
            )
        )
    return out


def test_buys_on_channel_breakout() -> None:
    s = DonchianBreakoutStrategy(entry_lookback=20, exit_lookback=10)
    closes = [100.0] * 25 + [102.0]  # breaks 20-bar high of ~101
    sig = s.generate(_candles(closes))
    assert sig is not None
    assert sig.action == SignalAction.BUY
    assert "Breakout" in sig.reason


def test_sells_on_channel_breakdown() -> None:
    s = DonchianBreakoutStrategy(entry_lookback=20, exit_lookback=10)
    closes = [100.0] * 25 + [97.5]  # breaks 10-bar low of ~99
    sig = s.generate(_candles(closes))
    assert sig is not None
    assert sig.action == SignalAction.SELL
    assert "sair" in sig.reason


def test_hold_inside_channel() -> None:
    s = DonchianBreakoutStrategy(entry_lookback=20, exit_lookback=10)
    sig = s.generate(_candles([100.0] * 30))
    assert sig is not None
    assert sig.action == SignalAction.HOLD


def test_min_bars_enforced() -> None:
    s = DonchianBreakoutStrategy(entry_lookback=20, exit_lookback=10)
    assert s.min_bars == 21
    assert s.generate(_candles([100.0] * 15)) is None


def test_validation() -> None:
    import pytest

    with pytest.raises(ValueError):
        DonchianBreakoutStrategy(entry_lookback=10, exit_lookback=20)
