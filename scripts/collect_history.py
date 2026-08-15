#!/usr/bin/env python3
"""Collect deep historical candles for strategy research.

Paginates the public Binance klines API back through ``--years`` for the top
``--size`` USDT pairs across ``--intervals``, persisting into the local DB.

Usage
-----
    python scripts/collect_history.py --years 2 --size 30 --intervals "1h,4h"
    python scripts/collect_history.py --symbols BTCUSDT,ETHUSDT --years 3 --intervals "15m,1h"
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config.logging import setup_logging
from app.config.settings import get_settings
from app.domain.candles import Timeframe
from app.exchange.binance_rest import BinancePublicClient
from app.market.repository import CandleRepository
from app.storage.database import async_session_factory, dispose_engine, init_db

TOP_20 = [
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
]
EXTRA = [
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


async def collect_series(
    exchange: BinancePublicClient,
    repo: CandleRepository,
    symbol: str,
    tf: Timeframe,
    years: int,
) -> int:
    tf_ms = _tf_ms(tf)
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - years * 365 * 24 * 3600 * 1000
    start_ms = (start_ms // tf_ms) * tf_ms  # align to a bar boundary
    total = 0
    while start_ms < now_ms:
        candles = await exchange.get_klines(symbol, tf, limit=1000, start_time_ms=start_ms)
        if not candles:
            break
        new_rows = await repo.upsert_many(candles)
        total += new_rows
        last = candles[-1].open_time
        next_start = int(last.timestamp() * 1000) + tf_ms
        if next_start <= start_ms:
            break  # no forward progress guard
        start_ms = next_start
        await asyncio.sleep(0.05)  # gentle rate-limit breathing room
    return total


def _tf_ms(tf: Timeframe) -> int:
    table = {
        Timeframe.M1: 60_000,
        Timeframe.M5: 300_000,
        Timeframe.M15: 900_000,
        Timeframe.M30: 1_800_000,
        Timeframe.H1: 3_600_000,
        Timeframe.H4: 14_400_000,
        Timeframe.D1: 86_400_000,
    }
    return table[tf]


async def main() -> int:
    parser = argparse.ArgumentParser(description="Deep historical candle collection")
    parser.add_argument("--years", type=int, default=2)
    parser.add_argument("--size", type=int, default=30, help="top N USDT pairs")
    parser.add_argument("--symbols", default="", help="comma list overrides --size")
    parser.add_argument("--intervals", default="1h,4h", help="comma list of 1m..1w")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level)
    await init_db()

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if not symbols:
        symbols = (TOP_20 + EXTRA)[: args.size]

    timeframes = [Timeframe.from_str(t.strip()) for t in args.intervals.split(",")]
    total_series = len(symbols) * len(timeframes)

    exchange = BinancePublicClient()
    async with async_session_factory()() as session:
        repo = CandleRepository(session)
        done = 0
        t0 = time.time()
        for symbol in symbols:
            for tf in timeframes:
                n = await collect_series(exchange, repo, symbol, tf, args.years)
                done += 1
                el = time.time() - t0
                print(
                    f"[{done}/{total_series}] {symbol} {tf.value}: +{n} new ({el:.0f}s elapsed)",
                    flush=True,
                )
        await session.commit()
    await exchange.close()
    await dispose_engine()
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
