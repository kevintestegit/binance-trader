#!/usr/bin/env python3
"""Run EMA crossover backtest on stored candles (no look-ahead bias).

Exports JSON + CSV under data/output/ with timestamped filenames.

Usage
-----
    python scripts/collect_candles.py --symbol BTCUSDT --interval 1h --limit 500
    python scripts/run_backtest.py --symbol BTCUSDT --interval 1h --fast 9 --slow 21
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backtesting.engine import BacktestEngine
from app.config.logging import setup_logging
from app.config.settings import get_settings
from app.domain.candles import Timeframe
from app.market.repository import CandleRepository
from app.storage.database import async_session_factory, dispose_engine, init_db
from app.storage.models import BacktestRunModel
from app.strategies.ema_cross import EmaCrossStrategy


async def main() -> int:
    parser = argparse.ArgumentParser(
        description="Backtest EMA crossover strategy (Decimal, no look-ahead bias)"
    )
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--interval", default="1h")
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--fast", type=int, default=9)
    parser.add_argument("--slow", type=int, default=21)
    parser.add_argument("--capital", default="10000")
    parser.add_argument(
        "--output-dir",
        default=str(ROOT / "data" / "output"),
        help="Directory for timestamped JSON/CSV exports",
    )
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level)
    await init_db()

    tf = Timeframe.from_str(args.interval)
    strategy = EmaCrossStrategy(fast_period=args.fast, slow_period=args.slow)
    factory = async_session_factory()
    output_dir = Path(args.output_dir)

    async with factory() as session:
        repo = CandleRepository(session)
        candles = await repo.get_candles(args.symbol, tf, limit=args.limit)
        if len(candles) < strategy.min_bars:
            print(
                f"ERROR: need >= {strategy.min_bars} candles, got {len(candles)}. "
                "Run: python scripts/collect_candles.py"
            )
            await dispose_engine()
            return 1

        engine = BacktestEngine(
            strategy=strategy,
            initial_capital=Decimal(args.capital),
            settings=settings,
        )
        result = engine.run(candles, export_dir=output_dir)

        session.add(
            BacktestRunModel(
                run_id=result.run_id,
                symbol=result.symbol,
                interval=args.interval,
                strategy=result.strategy,
                params=result.params,
                metrics=result.metrics,
            )
        )
        await session.commit()

    await dispose_engine()

    print("=" * 60)
    print("BACKTEST RESULT (simulation — past performance does not guarantee future results)")
    print("=" * 60)
    print(f"Strategy : {result.strategy}")
    print(f"Symbol   : {result.symbol}")
    print(f"Bars     : {len(candles)}")
    print(f"Trades   : {len(result.trades)}")
    print(f"Metrics  : {json.dumps(result.metrics, indent=2, ensure_ascii=False)}")
    print()
    print(result.disclaimer)
    print()
    if result.export_paths:
        print("Exported:")
        for kind, path in result.export_paths.items():
            print(f"  {kind}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
