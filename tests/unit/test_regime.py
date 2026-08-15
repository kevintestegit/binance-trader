"""Regime filter strategy unit tests — pure, no side effects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.domain.candles import Candle, Timeframe
from app.domain.signals import SignalAction
from app.strategies.donchian import DonchianBreakoutStrategy
from app.strategies.regime import RegimeFilterStrategy

BASE = datetime(2024, 1, 1, tzinfo=UTC)


def _candles(closes: list[float], ranges: list[float] | None = None) -> list[Candle]:
    ranges = ranges or [1.0] * len(closes)
    out = []
    for i, px in enumerate(closes):
        rng = ranges[i]
        out.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H4,
                open_time=BASE + timedelta(hours=4 * i),
                close_time=BASE + timedelta(hours=4 * i, minutes=239),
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


def _donchian() -> DonchianBreakoutStrategy:
    return DonchianBreakoutStrategy(entry_lookback=20, exit_lookback=10)


def test_chop_regime_suppresses_buy_signal() -> None:
    # Volatile regime, then sudden chop: ATR% percentile drops -> suppress.
    s = RegimeFilterStrategy(_donchian, regime_lookback=50, atr_percentile=Decimal("0.50"))
    closes = [100.0] * 60 + [100.5]
    ranges = [4.0] * 55 + [0.05] * 6
    sig = s.generate(_candles(closes, ranges))
    assert sig is not None
    assert sig.action == SignalAction.HOLD
    assert "chop" in sig.reason


def test_trend_regime_passes_base_signal() -> None:
    # Chop regime, then volatility expansion: ATR% percentile rises -> pass.
    s = RegimeFilterStrategy(_donchian, regime_lookback=50, atr_percentile=Decimal("0.30"))
    closes = [100.0] * 55 + [105.0]
    ranges = [0.05] * 50 + [4.0] * 6
    sig = s.generate(_candles(closes, ranges))
    assert sig is not None
    assert sig.action == SignalAction.BUY
    assert sig.metadata and sig.metadata.get("regime") == "trend"


def test_min_bars_covers_regime_lookback() -> None:
    s = RegimeFilterStrategy(_donchian, regime_lookback=50)
    assert s.min_bars >= 51
    assert s.generate(_candles([100.0] * 30)) is None


def test_validation() -> None:
    import pytest

    with pytest.raises(ValueError):
        RegimeFilterStrategy(_donchian, regime_lookback=10, atr_period=14)
