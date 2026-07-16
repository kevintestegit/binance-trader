"""Signal generation and history."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from app.api.dependencies import SessionDep, SettingsDep
from app.domain.candles import Timeframe
from app.market.repository import CandleRepository
from app.storage.models import SignalModel
from app.strategies.ema_cross import EmaCrossStrategy

router = APIRouter()


@router.get("/latest")
async def latest_signal(
    session: SessionDep,
    settings: SettingsDep,
    symbol: str = Query(default="BTCUSDT"),
    interval: str = Query(default="1h"),
    fast: int | None = None,
    slow: int | None = None,
) -> dict[str, object]:
    """Generate (and persist) the latest EMA cross signal for ``symbol``."""
    try:
        tf = Timeframe.from_str(interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    strategy = EmaCrossStrategy(
        fast_period=fast or settings.bot_ema_fast,
        slow_period=slow or settings.bot_ema_slow,
        trend_period=getattr(settings, "bot_trend_period", 50),
        rsi_period=getattr(settings, "bot_rsi_period", 14),
        rsi_buy_max=getattr(settings, "bot_rsi_buy_max", "68"),
        rsi_sell_min=getattr(settings, "bot_rsi_sell_min", "32"),
        min_sep_percent=getattr(settings, "bot_min_sep_percent", "0.0004"),
        volume_ma_period=getattr(settings, "bot_volume_ma_period", 20),
        use_confirmations=bool(getattr(settings, "bot_use_confirmations", True)),
    )
    repo = CandleRepository(session)
    candles = await repo.get_candles(
        symbol, tf, limit=max(strategy.min_bars + 50, 100)
    )
    if len(candles) < strategy.min_bars:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Need at least {strategy.min_bars} candles; got {len(candles)}. "
                "POST /api/market/collect first."
            ),
        )

    signal = strategy.generate(candles)
    if signal is None:
        raise HTTPException(
            status_code=400,
            detail="Insufficient closed candles for strategy",
        )

    session.add(
        SignalModel(
            signal_id=signal.signal_id,
            symbol=signal.symbol,
            action=signal.action.value,
            strength=signal.strength.value,
            price=signal.price,
            strategy=signal.strategy,
            reason=signal.reason,
            extra=signal.metadata or None,
        )
    )
    return signal.to_dict()


@router.get("/history")
async def signal_history(
    session: SessionDep,
    symbol: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, object]:
    q = select(SignalModel).order_by(SignalModel.created_at.desc()).limit(limit)
    if symbol:
        q = q.where(SignalModel.symbol == symbol.upper())
    result = await session.execute(q)
    rows = result.scalars().all()
    return {
        "count": len(rows),
        "signals": [
            {
                "signal_id": r.signal_id,
                "symbol": r.symbol,
                "action": r.action,
                "strength": r.strength,
                "price": str(r.price),
                "strategy": r.strategy,
                "reason": r.reason,
                "metadata": r.extra,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }
