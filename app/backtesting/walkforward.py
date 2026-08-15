"""Walk-forward validation harness for strategy research.

Guards against the 8-trade mirage: a strategy is only interesting if its
**out-of-sample** (OOS) results stay positive across expanding windows and a
bootstrap of trade PnLs rejects the null "edge = noise".

Pure python (no pandas); reuses :class:`~app.backtesting.engine.BacktestEngine`.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.backtesting.engine import BacktestEngine
from app.domain.candles import Candle
from app.strategies.base import Strategy


@dataclass
class WalkWindow:
    """One out-of-sample window result."""

    metrics: dict[str, Any]
    trade_pnls: list[str]


@dataclass
class WalkResult:
    """Aggregated out-of-sample results for one strategy config."""

    name: str
    params: dict[str, Any]
    windows: list[WalkWindow] = field(default_factory=list)
    trades: int = 0
    wins: int = 0
    total_return_pct: str = "0"
    win_rate_pct: float | None = None
    profit_factor: float | None = None
    p_value: float | None = None

    def add_window(self, metrics: dict[str, Any], trades: list[Decimal]) -> None:
        self.windows.append(WalkWindow(metrics=metrics, trade_pnls=[str(p) for p in trades]))
        self.trades += len(trades)
        self.wins += sum(1 for p in trades if p > 0)

    def finalize(self) -> None:
        if self.trades:
            self.win_rate_pct = round(100.0 * self.wins / self.trades, 1)
        pnls = [Decimal(p) for w in self.windows for p in w.trade_pnls]
        gross_win = sum((p for p in pnls if p > 0), Decimal("0"))
        gross_loss = abs(sum((p for p in pnls if p < 0), Decimal("0")))
        if gross_loss > 0:
            self.profit_factor = round(float(gross_win / gross_loss), 2)


def expanding_splits(
    n_candles: int, k_segments: int = 4, min_test: int = 100
) -> list[tuple[range, range]]:
    """Expanding walk-forward splits: train on segments 0..i, test on segment i+1.

    Returns ``k_segments - 1`` (train, test) slice pairs. The test slice is
    always at least ``min_test`` candles (shorter when data is scarce).
    """
    if k_segments < 2:
        raise ValueError("k_segments must be >= 2")
    if n_candles < k_segments * min_test:
        return []
    seg = n_candles // k_segments
    splits: list[tuple[range, range]] = []
    for i in range(1, k_segments):
        train = range(0, i * seg)
        test = range(i * seg, n_candles)
        if len(test) < min_test:
            break
        splits.append((train, test))
    return splits


def bootstrap_p_value(trade_pnls: list[Decimal], n_resamples: int = 2000, seed: int = 7) -> float:
    """Fraction of bootstrap resamples whose mean PnL <= 0 (edge = noise)."""
    if len(trade_pnls) < 5:
        return 1.0
    rng = random.Random(seed)
    values = [float(p) for p in trade_pnls]
    n = len(values)
    worse = 0
    for _ in range(n_resamples):
        sample_mean = sum(values[rng.randrange(n)] for _ in range(n)) / n
        if sample_mean <= 0:
            worse += 1
    return worse / n_resamples


def walk_forward(
    candles: list[Candle],
    strategy_factories: Sequence[Callable[[], Strategy]],
    *,
    initial_capital: Decimal = Decimal("1000"),
    stop_loss_pct: Decimal | None = None,
    take_profit_pct: Decimal | None = None,
    settings: Any | None = None,
    k_segments: int = 4,
    min_trades: int = 5,
) -> list[WalkResult]:
    """Run every strategy on every expanding OOS window; aggregate results.

    ``strategy_factories`` are zero-arg callables so each window gets a fresh
    strategy instance (strategies are stateless, but factories keep this safe).
    """
    from app.config.settings import get_settings

    settings = settings or get_settings()
    splits = expanding_splits(len(candles), k_segments=k_segments)
    results: list[WalkResult] = []
    for factory in strategy_factories:
        strategy = factory()
        res = WalkResult(name=strategy.name, params=strategy.params())
        for _, test in splits:
            test_candles = [candles[i] for i in test]
            # Selection happens on the train window (best-of-family decision
            # would live here); we evaluate the SAME config OOS regardless.
            engine = BacktestEngine(
                strategy=factory(),
                initial_capital=initial_capital,
                settings=settings,
                stop_loss_pct=stop_loss_pct,
                take_profit_pct=take_profit_pct,
            )
            result = engine.run(test_candles)
            pnls = [t.pnl for t in result.trades]
            res.add_window(result.metrics, pnls)
        res.finalize()
        if res.trades >= min_trades:
            pnls = [Decimal(p) for w in res.windows for p in w.trade_pnls]
            res.p_value = bootstrap_p_value(pnls)
            res.total_return_pct = str(
                sum(Decimal(w.metrics.get("total_return_pct") or "0") for w in res.windows)
            )
        results.append(res)
    return results


def summarize(results: list[WalkResult]) -> list[dict[str, Any]]:
    """Rows sorted by total OOS return (positive OOS + low p-value on top)."""
    rows: list[dict[str, Any]] = []
    for r in results:
        if r.trades < 5:
            continue
        rows.append(
            {
                "strategy": r.name,
                "trades": r.trades,
                "total_return_pct": r.total_return_pct,
                "win_rate_pct": r.win_rate_pct,
                "profit_factor": r.profit_factor,
                "p_value": r.p_value,
            }
        )
    rows.sort(
        key=lambda row: (float(row["total_return_pct"]), -(row["p_value"] or 1.0)), reverse=True
    )
    return rows
