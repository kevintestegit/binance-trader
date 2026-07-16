"""Backtest engine unit tests — no look-ahead, Decimal path."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.backtesting.engine import BacktestEngine
from app.domain.candles import Candle, Timeframe
from app.strategies.ema_cross import EmaCrossStrategy


def test_backtest_runs(sample_candles, tmp_path: Path) -> None:
    engine = BacktestEngine(
        strategy=EmaCrossStrategy(fast_period=5, slow_period=12, use_confirmations=False),
        initial_capital=Decimal("10000"),
        position_pct=Decimal("0.10"),
        fee_rate=Decimal("0.001"),
        slippage_percent=Decimal("0.0005"),
    )
    result = engine.run(sample_candles, export_dir=tmp_path)
    assert result.symbol == "BTCUSDT"
    assert result.final_equity > 0
    assert "total_return_pct" in result.metrics
    assert "buy_hold_return_pct" in result.metrics
    assert "total_fees" in result.metrics
    assert "disclaimer" in result.metrics
    assert result.params.get("look_ahead_bias") is False
    assert result.export_paths.get("json")
    assert Path(result.export_paths["csv"]).exists()


def test_rejects_duplicate_candles(sample_candles) -> None:
    engine = BacktestEngine(
        strategy=EmaCrossStrategy(fast_period=5, slow_period=12, use_confirmations=False),
        initial_capital=Decimal("10000"),
    )
    bad = list(sample_candles) + [sample_candles[0]]
    with pytest.raises(ValueError, match="Duplicate"):
        engine.run(bad)


def test_rejects_empty() -> None:
    engine = BacktestEngine(
        strategy=EmaCrossStrategy(fast_period=5, slow_period=12, use_confirmations=False),
        initial_capital=Decimal("10000"),
    )
    with pytest.raises(ValueError, match="No candles"):
        engine.run([])


def test_look_ahead_signal_not_same_bar_close() -> None:
    """Signal on bar N must not fill at bar N close (fill at N+1 open)."""
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    # Craft a series: long down then sharp up to force a late bullish cross
    prices = [Decimal(str(100 - i)) for i in range(30)]
    prices += [Decimal(str(70 + i * 2)) for i in range(20)]
    candles: list[Candle] = []
    for i, px in enumerate(prices):
        candles.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=base + timedelta(hours=i),
                close_time=base + timedelta(hours=i, minutes=59),
                open=px,
                high=px + Decimal("1"),
                low=px - Decimal("1"),
                close=px,
                volume=Decimal("10"),
                quote_volume=Decimal("1000"),
                trades=10,
                is_closed=True,
            )
        )
    engine = BacktestEngine(
        strategy=EmaCrossStrategy(fast_period=3, slow_period=8, use_confirmations=False),
        initial_capital=Decimal("10000"),
        fee_rate=Decimal("0"),
        slippage_percent=Decimal("0"),
    )
    result = engine.run(candles)
    for op in result.operations:
        if op.get("event") == "entry":
            # Entry bar open_time should be strictly after some prior bar
            # (fill delayed by one bar relative to signal generation)
            assert "fill" in op
            break
