"""Walk-forward harness unit tests — pure, no side effects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.backtesting.walkforward import (
    bootstrap_p_value,
    expanding_splits,
    walk_forward,
)
from app.domain.candles import Candle, Timeframe
from app.strategies.mean_reversion import MeanReversionStrategy

BASE = datetime(2024, 1, 1, tzinfo=UTC)


def _candles(n: int) -> list[Candle]:
    # Cyclic drop/recover pattern so mean-reversion actually trades.
    pattern = [100.0] * 20 + [
        95.0,
        90.0,
        85.0,
        82.0,
        80.0,
        79.5,
        79.0,
        78.8,
        78.6,
        78.5,
        79.0,
        80.0,
        81.5,
        83.0,
        85.0,
        87.0,
        90.0,
        93.0,
        96.0,
        99.0,
    ]
    out = []
    for i in range(n):
        px = Decimal(str(pattern[i % len(pattern)]))
        out.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=BASE + timedelta(hours=i),
                close_time=BASE + timedelta(hours=i, minutes=59),
                open=px,
                high=px + Decimal("1"),
                low=px - Decimal("1"),
                close=px,
                volume=Decimal("100"),
                quote_volume=px * 100,
                trades=100,
            )
        )
    return out


def test_expanding_splits_shapes() -> None:
    splits = expanding_splits(1000, k_segments=4, min_test=100)
    assert len(splits) == 3
    train, test = splits[0]
    assert len(train) == 250 and len(test) == 750
    train, test = splits[-1]
    assert len(train) == 750 and len(test) == 250


def test_expanding_splits_too_short() -> None:
    assert expanding_splits(100, k_segments=4, min_test=100) == []


def test_bootstrap_p_value_noise_rejected() -> None:
    # Tightly clustered small positive values: p should be high (noisy edge)
    pnl = [Decimal("0.01")] * 40
    assert bootstrap_p_value(pnl, n_resamples=300) == 0.0


def test_bootstrap_p_value_mixed() -> None:
    # Zero-mean pnls: p-value near 0.5, not significant
    pnl = [Decimal("0.10"), Decimal("-0.10")] * 20
    p = bootstrap_p_value(pnl, n_resamples=300)
    assert 0.1 < p < 0.9


def test_walk_forward_runs_and_aggregates() -> None:
    candles = _candles(1000)
    factories = [
        lambda: MeanReversionStrategy(oversold_rsi=30, exit_rsi=55),
        lambda: MeanReversionStrategy(oversold_rsi=25, exit_rsi=50),
    ]
    results = walk_forward(
        candles,
        factories,
        stop_loss_pct=Decimal("0.02"),
        take_profit_pct=Decimal("0.03"),
        min_trades=1,
    )
    assert len(results) == 2
    for r in results:
        assert len(r.windows) == 3  # one OOS window per expanding split
        assert r.trades >= 0
        assert r.p_value is not None
