#!/usr/bin/env python3
"""Collect public Binance Spot candles into the local database (SQLite/Postgres).

Usage
-----
    python scripts/collect_candles.py
    python scripts/collect_candles.py --symbol ETHUSDT --interval 1h --limit 1000
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config.logging import setup_logging
from app.config.settings import get_settings
from app.domain.candles import Timeframe
from app.exchange.binance_rest import BinancePublicClient
from app.market.collector import CandleCollector
from app.market.repository import CandleRepository
from app.storage.database import async_session_factory, dispose_engine, init_db


async def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect Binance Spot public candles (no API keys)"
    )
    parser.add_argument("--symbol", default="BTCUSDT", help="Spot symbol (default BTCUSDT)")
    parser.add_argument("--interval", default="1h", help="Kline interval (default 1h)")
    parser.add_argument("--limit", type=int, default=500, help="Max bars (1-1000)")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level)
    await init_db()

    tf = Timeframe.from_str(args.interval)
    exchange = BinancePublicClient(
        base_url=settings.binance_base_url,
        timeout=settings.binance_timeout_seconds,
    )
    factory = async_session_factory()
    try:
        async with factory() as session:
            repo = CandleRepository(session)
            collector = CandleCollector(exchange, repo)
            candles = await collector.collect(
                args.symbol, tf, limit=min(max(args.limit, 1), 1000)
            )
            await session.commit()
            count = await repo.count(args.symbol, tf.value)
            print(f"Fetched {len(candles)} candles for {args.symbol.upper()} {tf.value}")
            print(f"Rows in DB for this series: {count}")
            if candles:
                last = candles[-1]
                print(f"Latest close={last.close} @ {last.open_time.isoformat()}")
    finally:
        await exchange.close()
        await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
