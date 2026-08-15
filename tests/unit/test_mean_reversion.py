"""Mean reversion strategy unit tests — pure, no side effects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain.candles import Candle, Timeframe
from app.domain.signals import SignalAction
from app.market.indicators import rsi_series
from app.strategies.mean_reversion import MeanReversionStrategy

BASE = datetime(2024, 1, 1, tzinfo=UTC)


def _candles(closes: list[float], rng: float = 2.0) -> list[Candle]:
    out = []
    for i, px in enumerate(closes):
        out.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=BASE + timedelta(hours=i),
                close_time=BASE + timedelta(hours=i, minutes=59),
                open=Decimal(str(px)),
                high=Decimal(str(px + rng)),
                low=Decimal(str(px - rng)),
                close=Decimal(str(px)),
                volume=Decimal("100"),
                quote_volume=Decimal(str(px * 100)),
                trades=100,
            )
        )
    return out


def _rsi_closes(oversold: bool = True) -> list[float]:
    # Drops hard into oversold, then recovers to normal RSI zone.
    closes = [100.0] * 20
    closes += [95.0, 90.0, 85.0, 82.0, 80.0, 79.5, 79.0, 78.8, 78.6, 78.5]
    closes += [79.0, 80.0, 81.5, 83.0, 85.0, 87.0, 90.0, 93.0, 96.0, 99.0]
    return closes


def _cross_closes(closes: list[float], threshold: Decimal, below: bool) -> list[float]:
    """Truncate ``closes`` right after RSI crosses ``threshold`` (down if below)."""
    rsi = rsi_series(_candles(closes), 14)
    for i in range(1, len(rsi)):
        prev, curr = rsi[i - 1], rsi[i]
        if prev is None or curr is None:
            continue
        if below and prev >= threshold and curr < threshold:
            return closes[: i + 1]
        if not below and prev <= threshold and curr > threshold:
            return closes[: i + 1]
    return closes


def test_buys_on_oversold_cross() -> None:
    s = MeanReversionStrategy(oversold_rsi=30, exit_rsi=55)
    closes = _cross_closes(_rsi_closes(), Decimal("30"), below=True)
    sig = s.generate(_candles(closes))
    assert sig is not None
    assert sig.action == SignalAction.BUY
    assert "oversold" in sig.reason


def test_sells_on_exit_zone_cross() -> None:
    s = MeanReversionStrategy(oversold_rsi=30, exit_rsi=55)
    closes = _cross_closes(_rsi_closes(), Decimal("55"), below=False)
    sig = s.generate(_candles(closes))
    assert sig is not None
    assert sig.action == SignalAction.SELL
    assert "saiu da zona" in sig.reason


def test_hold_in_normal_zone() -> None:
    s = MeanReversionStrategy(oversold_rsi=30, exit_rsi=55)
    sig = s.generate(_candles([100.0] * 40))
    assert sig is not None
    assert sig.action == SignalAction.HOLD


def test_min_bars_enforced() -> None:
    s = MeanReversionStrategy(rsi_period=14)
    assert s.generate(_candles([100.0] * 5)) is None
