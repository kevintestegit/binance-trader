"""Rank USDT pairs by expected edge (micro-backtest + trend + liquidity).

Selective gate (default): only pairs with micro-backtest return > 0 are eligible.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.backtesting.engine import BacktestEngine
from app.config.logging import get_logger
from app.config.settings import Settings, get_settings
from app.domain.candles import Candle
from app.exchange.binance_rest import BinancePublicClient
from app.market.indicators import atr_percent, ema_series
from app.market.universe import top_usdt_by_volume
from app.strategies.ema_cross import EmaCrossStrategy

logger = get_logger(__name__)
_ZERO = Decimal("0")


@dataclass(frozen=True)
class PairScore:
    symbol: str
    score: float
    eligible: bool
    micro_return_pct: Decimal
    trend_align: float
    cross_fresh: float
    liquidity: float
    reason: str
    quote_volume_24h: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "score": round(self.score, 2),
            "eligible": self.eligible,
            "micro_return_pct": str(self.micro_return_pct),
            "trend_align": round(self.trend_align, 3),
            "cross_fresh": round(self.cross_fresh, 3),
            "liquidity": round(self.liquidity, 3),
            "reason": self.reason,
            "quote_volume_24h": self.quote_volume_24h,
        }


def _trend_align(candles: Sequence[Candle], trend_period: int) -> float:
    closed = [c for c in candles if c.is_closed]
    if len(closed) < trend_period + 2:
        return 0.0
    trend = ema_series(closed, trend_period)
    t = trend[-1]
    if t is None or t <= 0:
        return 0.0
    price = closed[-1].close
    # 0..1 how far above/below trend (capped)
    rel = float((price - t) / t)
    if rel >= 0:
        return min(1.0, rel * 20.0)  # +5% → 1.0
    return 0.0


def _cross_freshness(candles: Sequence[Candle], fast: int, slow: int) -> float:
    """1.0 if cross on last bar, decays with age (max lookback 30)."""
    closed = [c for c in candles if c.is_closed]
    if len(closed) < slow + 3:
        return 0.0
    f = ema_series(closed, fast)
    s = ema_series(closed, slow)
    look = min(30, len(closed) - 2)
    for age in range(look):
        i = -1 - age
        j = i - 1
        fi, si, fj, sj = f[i], s[i], f[j], s[j]
        if fi is None or si is None or fj is None or sj is None:
            continue
        bull = fj <= sj and fi > si
        bear = fj >= sj and fi < si
        if bull or bear:
            return max(0.0, 1.0 - age / 30.0)
    return 0.0


def _liquidity_score(volumes: Sequence[Decimal], max_vol: Decimal) -> float:
    if max_vol <= 0:
        return 0.0
    # volumes here is single quote_volume for the pair
    if not volumes:
        return 0.0
    v = volumes[0]
    if v <= 0:
        return 0.0
    # log scale vs max in universe
    try:
        return min(1.0, math.log10(float(v) + 1.0) / math.log10(float(max_vol) + 1.0))
    except Exception:
        return 0.0


def micro_backtest_return_pct(
    candles: Sequence[Candle],
    *,
    settings: Settings,
    fast: int,
    slow: int,
) -> Decimal:
    """Long-only EMA strategy return % on provided candles (no look-ahead engine)."""
    closed = [c for c in candles if c.is_closed]
    if len(closed) < slow + 20:
        return _ZERO
    strategy = EmaCrossStrategy(
        fast_period=fast,
        slow_period=slow,
        trend_period=getattr(settings, "bot_trend_period", 50),
        use_confirmations=bool(getattr(settings, "bot_use_confirmations", True)),
    )
    engine = BacktestEngine(
        strategy=strategy,
        initial_capital=Decimal("10000"),
        settings=settings,
    )
    try:
        result = engine.run(closed)
    except Exception as exc:
        logger.debug("micro-bt failed %s: %s", closed[0].symbol if closed else "?", exc)
        return _ZERO
    raw = result.metrics.get("total_return_pct") or result.metrics.get("net_return")
    try:
        if raw is None:
            return _ZERO
        # total_return_pct is already percent string like "-0.40"
        return Decimal(str(raw))
    except Exception:
        return _ZERO


def _is_chop(candles: Sequence[Candle], settings: Settings) -> tuple[bool, str]:
    """True when ATR% low and EMA separation tight (sideways / no edge)."""
    closed = [c for c in candles if c.is_closed]
    atr_p = int(getattr(settings, "bot_atr_period", 14))
    atr_pct = atr_percent(closed, atr_p)
    if atr_pct is None:
        return False, ""
    chop_atr = getattr(settings, "bot_chop_atr_max", Decimal("0.004"))
    chop_sep = getattr(settings, "bot_chop_sep_max", Decimal("0.0008"))
    fast = int(settings.bot_ema_fast)
    slow = int(settings.bot_ema_slow)
    f = ema_series(closed, fast)
    s = ema_series(closed, slow)
    fi, si = f[-1], s[-1]
    if fi is None or si is None or closed[-1].close <= 0:
        return False, ""
    sep = abs(fi - si) / closed[-1].close
    if atr_pct < chop_atr and sep < chop_sep:
        return True, f"chop atr%={atr_pct} sep={sep}"
    return False, ""


def score_pair(
    symbol: str,
    candles: Sequence[Candle],
    *,
    settings: Settings,
    quote_volume_24h: Decimal,
    max_quote_volume: Decimal,
) -> PairScore:
    fast = int(settings.bot_ema_fast)
    slow = int(settings.bot_ema_slow)
    trend_p = int(getattr(settings, "bot_trend_period", 50))
    micro = micro_backtest_return_pct(candles, settings=settings, fast=fast, slow=slow)
    trend = _trend_align(candles, trend_p)
    cross = _cross_freshness(candles, fast, slow)
    liq = _liquidity_score([quote_volume_24h], max_quote_volume)

    # Weights: micro 0.35, trend 0.30, cross 0.20, liq 0.15
    micro_f = float(micro)
    micro_n = max(0.0, min(1.0, 0.5 + micro_f / 20.0))
    composite = 100.0 * (0.35 * micro_n + 0.30 * trend + 0.20 * cross + 0.15 * liq)

    require_pos = bool(getattr(settings, "bot_require_positive_micro_bt", True))
    min_score = float(getattr(settings, "bot_min_pick_score", 55.0))

    # Adaptive fallback: if no pair in universe passes the strict gate,
    # relax the minimum score to the best available above adaptive threshold
    adaptive_min = float(getattr(settings, "bot_universe_adaptive_min_score", 40.0))

    eligible = composite >= min_score
    reasons: list[str] = []
    chop, chop_reason = _is_chop(candles, settings)
    if chop:
        eligible = False
        reasons.append(chop_reason)
        composite = min(composite, min_score - 1.0)
    if require_pos and micro <= 0:
        eligible = False
        reasons.append(f"micro_bt={micro}% <= 0 (selective)")
    if composite < min_score and not chop:
        # Still mark as eligible if above adaptive_min (fallback tier)
        if composite >= adaptive_min and micro > 0:
            eligible = True
            reasons.append(f"fallback_eligible score={composite:.1f} (min={min_score})")
        else:
            reasons.append(f"score={composite:.1f} < min={min_score}")
    if eligible:
        reasons.append("eligible")

    return PairScore(
        symbol=symbol.upper(),
        score=composite,
        eligible=eligible,
        micro_return_pct=micro,
        trend_align=trend,
        cross_fresh=cross,
        liquidity=liq,
        reason="; ".join(reasons) if reasons else "scored",
        quote_volume_24h=str(quote_volume_24h),
    )


async def rank_universe(
    client: BinancePublicClient,
    *,
    settings: Settings | None = None,
    concurrency: int = 5,
) -> list[PairScore]:
    """Fetch top-N USDT pairs, klines, score; highest score first."""
    s = settings or get_settings()
    size = int(getattr(s, "bot_universe_size", 20))
    bars = int(getattr(s, "bot_score_bars", 300))
    interval = str(getattr(s, "bot_scan_interval", "1h") or "1h")
    quote = str(getattr(s, "bot_universe_quote", "USDT") or "USDT")

    top = await top_usdt_by_volume(client, size=size, quote=quote)
    if not top:
        return []

    max_vol = max(Decimal(r["quote_volume_24h"]) for r in top)
    sem = asyncio.Semaphore(max(1, concurrency))

    async def _one(row: dict[str, Any]) -> PairScore | None:
        sym = row["symbol"]
        qv = Decimal(row["quote_volume_24h"])
        async with sem:
            try:
                candles = await client.get_klines(sym, interval, limit=bars)
            except Exception as exc:
                logger.warning("klines %s failed: %s", sym, exc)
                return None
        if len(candles) < s.bot_ema_slow + 20:
            return None
        return score_pair(
            sym,
            candles,
            settings=s,
            quote_volume_24h=qv,
            max_quote_volume=max_vol,
        )

    results = await asyncio.gather(*[_one(r) for r in top])
    scores = [p for p in results if p is not None]
    scores.sort(key=lambda p: (p.eligible, p.score, p.micro_return_pct), reverse=True)
    return scores


def pick_best(scores: Sequence[PairScore]) -> PairScore | None:
    """Selective: first eligible by sort order, else None."""
    for p in scores:
        if p.eligible:
            return p
    return None
