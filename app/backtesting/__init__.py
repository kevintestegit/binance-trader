"""Historical strategy backtesting (paper simulation, no look-ahead)."""

from app.backtesting.engine import BacktestEngine, BacktestResult, BacktestTrade
from app.backtesting.metrics import buy_hold_return_pct, compute_metrics

__all__ = [
    "BacktestEngine",
    "BacktestResult",
    "BacktestTrade",
    "buy_hold_return_pct",
    "compute_metrics",
]
