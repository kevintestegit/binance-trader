"""Sweep the top-USDT universe with the live strategy across timeframes.

Finds the pair+interval with a *real* historical edge (positive backtest
return AND enough trades to be meaningful), then prints the ranking so the
bot can be locked onto that single pair.

Paper only. This does not place orders — it only measures historical edge.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from decimal import Decimal
from typing import Any, Sequence

from app.backtesting.engine import BacktestEngine
from app.config.settings import Settings, get_settings
from app.domain.candles import Candle
from app.exchange.binance_rest import BinancePublicClient
from app.market.universe import top_usdt_by_volume
from app.strategies.ema_cross import EmaCrossStrategy


def rank_edge_results(
    results: Sequence[dict[str, Any]],
    *,
    min_trades: int = 3,
) -> list[dict[str, Any]]:
    """Return results sorted by edge: positive return, trades >= min, then return%."""
    valid = [
        r
        for r in results
        if r.get("trades", 0) >= min_trades and Decimal(str(r.get("total_return_pct", "0"))) > 0
    ]
    valid.sort(
        key=lambda r: float(r.get("total_return_pct", 0)),
        reverse=True,
    )
    return valid


async def sweep(
    *,
    size: int = 20,
    timeframes: Sequence[str] = ("15m", "1h"),
    limit: int = 500,
    settings: Settings | None = None,
    concurrency: int = 4,
) -> list[dict[str, Any]]:
    s = settings or get_settings()
    client = BinancePublicClient(
        base_url=s.market_data_base_url,
        timeout=s.binance_timeout_seconds,
    )
    out: list[dict[str, Any]] = []
    try:
        top = await top_usdt_by_volume(client, size=size, quote="USDT")
        sem = asyncio.Semaphore(max(1, concurrency))

        async def one(symbol: str, tf: str) -> dict[str, Any]:
            async with sem:
                try:
                    candles = await client.get_klines(symbol, tf, limit=limit)
                except Exception as exc:
                    return {"symbol": symbol, "interval": tf, "error": str(exc)}
                if len(candles) < s.bot_ema_slow + 20:
                    return {"symbol": symbol, "interval": tf, "trades": 0}
                strategy = EmaCrossStrategy(
                    fast_period=s.bot_ema_fast,
                    slow_period=s.bot_ema_slow,
                    trend_period=int(getattr(s, "bot_trend_period", 50)),
                    use_confirmations=bool(getattr(s, "bot_use_confirmations", True)),
                )
                engine = BacktestEngine(strategy=strategy, settings=s)
                try:
                    res = engine.run(candles)
                except Exception as exc:
                    return {"symbol": symbol, "interval": tf, "error": str(exc)}
                m = res.metrics
                return {
                    "symbol": symbol,
                    "interval": tf,
                    "trades": int(m.get("trades", 0)),
                    "total_return_pct": float(m.get("total_return_pct", 0)),
                    "win_rate": float(m.get("win_rate", 0)),
                    "max_drawdown_pct": float(m.get("max_drawdown_pct", 0)),
                    "profit_factor": float(m.get("profit_factor", 0)),
                    "avg_trade_pnl": float(m.get("avg_trade_pnl", 0)),
                }

        tasks = [one(r["symbol"], tf) for r in top for tf in timeframes]
        for r in await asyncio.gather(*tasks):
            out.append(r)
    finally:
        await client.close()
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=20)
    ap.add_argument("--timeframes", default="15m,1h")
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--min-trades", type=int, default=3)
    ap.add_argument("--json", action="store_true", help="output JSON only")
    args = ap.parse_args()

    tfs = [t.strip() for t in args.timeframes.split(",") if t.strip()]
    results = await sweep(size=args.size, timeframes=tfs, limit=args.limit, concurrency=4)
    ranked = rank_edge_results(results, min_trades=args.min_trades)

    if args.json:
        print(json.dumps({"ranked": ranked, "all": results}, indent=2, default=str))
        return 0

    print(f"=== Edge sweep: top {args.size} USDT × {','.join(tfs)} (limit {args.limit}) ===")
    print(f"{'SYMBOL':<12}{'TF':<6}{'TR':>5}{'RET%':>9}{'WIN%':>7}{'DD%':>8}{'PF':>7}")
    for r in ranked[:15]:
        print(
            f"{r['symbol']:<12}{r['interval']:<6}{r['trades']:>5}"
            f"{r['total_return_pct']:>9.2f}{r['win_rate']:>7.1f}"
            f"{r['max_drawdown_pct']:>8.2f}{r['profit_factor']:>7.2f}"
        )
    if not ranked:
        print("Nenhum par com edge (ret>0 e trades>=%d) neste sweep." % args.min_trades)
        return 1
    best = ranked[0]
    print(
        f"\nBEST EDGE: {best['symbol']} {best['interval']} "
        f"ret={best['total_return_pct']:.2f}% trades={best['trades']} win={best['win_rate']:.1f}%"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
