#!/usr/bin/env python3
"""Walk-forward strategy validation on stored deep history.

Reads candles collected by ``collect_history.py`` and reports out-of-sample
results per strategy config with a bootstrap p-value (edge vs noise).

Usage
-----
    python scripts/collect_history.py --years 2 --size 30 --intervals "1h,4h"
    python scripts/walk_forward.py --intervals "1h,4h" --min-trades 20
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from decimal import Decimal

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.backtesting.walkforward import summarize, walk_forward
from app.config.logging import setup_logging
from app.config.settings import get_settings
from app.domain.candles import Timeframe
from app.market.repository import CandleRepository
from app.storage.database import async_session_factory, dispose_engine, init_db
from app.strategies.base import Strategy
from app.strategies.donchian import DonchianBreakoutStrategy
from app.strategies.ema_cross import EmaCrossStrategy
from app.strategies.mean_reversion import MeanReversionStrategy
from app.strategies.regime import RegimeFilterStrategy

SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "BNBUSDT",
    "SOLUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "LINKUSDT",
    "DOTUSDT",
    "LTCUSDT",
    "TRXUSDT",
    "SHIBUSDT",
    "TONUSDT",
    "SUIUSDT",
    "NEARUSDT",
    "UNIUSDT",
    "ATOMUSDT",
    "PEPEUSDT",
    "POLUSDT",
    "BCHUSDT",
    "ETCUSDT",
    "APTUSDT",
    "ARBUSDT",
    "OPUSDT",
    "FILUSDT",
    "INJUSDT",
    "RENDERUSDT",
    "SEIUSDT",
    "TAOUSDT",
]

TP_SL_VARIANTS = [(Decimal("0.004"), Decimal("0.006")), (Decimal("0.010"), Decimal("0.020"))]


def strategy_factories() -> list[Callable[[], Strategy]]:
    from functools import partial

    out: list[Callable[[], Strategy]] = []
    for fast, slow in [(3, 5), (5, 13), (9, 21)]:
        out.append(
            partial(
                EmaCrossStrategy,
                fast_period=fast,
                slow_period=slow,
                use_confirmations=False,
            )
        )
    for oversold, exit_rsi in [(25, 50), (30, 55)]:
        out.append(partial(MeanReversionStrategy, oversold_rsi=oversold, exit_rsi=exit_rsi))
    for entry, exit_lb in [(20, 10), (55, 20), (100, 30)]:
        out.append(
            partial(
                DonchianBreakoutStrategy,
                entry_lookback=entry,
                exit_lookback=exit_lb,
            )
        )
    ema9_21 = partial(EmaCrossStrategy, fast_period=9, slow_period=21, use_confirmations=False)
    donchian_55 = partial(DonchianBreakoutStrategy, entry_lookback=55, exit_lookback=20)
    for percentile in ["0.40", "0.60"]:
        out.append(partial(RegimeFilterStrategy, ema9_21, atr_percentile=percentile))
        out.append(partial(RegimeFilterStrategy, donchian_55, atr_percentile=percentile))
    return out


async def main() -> int:
    parser = argparse.ArgumentParser(description="Walk-forward strategy validation")
    parser.add_argument("--symbols", default="", help="comma list (default: all 30)")
    parser.add_argument("--intervals", default="1h,4h")
    parser.add_argument("--min-trades", type=int, default=20)
    parser.add_argument("--min-oos-ret", type=float, default=0.0)
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level)
    await init_db()

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] or SYMBOLS
    timeframes = [Timeframe.from_str(t.strip()) for t in args.intervals.split(",")]
    factories = strategy_factories()

    hits = 0
    async with async_session_factory()() as session:
        repo = CandleRepository(session)
        for symbol in symbols:
            for tf in timeframes:
                candles = await repo.get_candles(symbol, tf, limit=100_000)
                if len(candles) < 600:
                    continue
                for sl, tp in TP_SL_VARIANTS:
                    results = walk_forward(
                        candles,
                        factories,
                        stop_loss_pct=sl,
                        take_profit_pct=tp,
                        settings=settings,
                        min_trades=args.min_trades,
                    )
                    for row in summarize(results):
                        ret = float(row["total_return_pct"])
                        p = row["p_value"] or 1.0
                        if ret > args.min_oos_ret and p < 0.05:
                            hits += 1
                            print(
                                f"HIT {symbol} {tf.value} SL{sl} TP{tp} "
                                f"{row['strategy']}: ret={row['total_return_pct']}% "
                                f"trades={row['trades']} wr={row['win_rate_pct']}% "
                                f"pf={row['profit_factor']} p={p:.3f}",
                                flush=True,
                            )
    await dispose_engine()
    print(
        f"\n{'-' * 60}\n{hits} células OOS-positivas com p<0.05 (de "
        f"{len(symbols)} pares x {len(timeframes)} TFs x {len(TP_SL_VARIANTS)} TP/SL)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
