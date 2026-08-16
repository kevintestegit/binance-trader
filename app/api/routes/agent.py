"""Live agent visibility — signals, risk, fills, metrics (all execution modes)."""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.api.dependencies import SessionDep, SettingsDep
from app.execution.factory import broker_name, get_active_broker
from app.services.trading_loop import get_trading_loop
from app.storage.models import OrderModel, PositionModel, SignalModel

router = APIRouter()


@router.get("/live")
async def agent_live(
    settings: SettingsDep,
    limit: int = Query(default=40, ge=1, le=100),
) -> dict[str, object]:
    """Real-time agent snapshot for the dashboard."""
    from decimal import Decimal

    loop = get_trading_loop()
    st = loop.status()
    broker = get_active_broker(settings)
    balance = None
    equity = None
    positions = []
    unreal = Decimal("0")
    try:
        bal = await broker.get_balance()
        balance = str(bal)
        pos_list = await broker.get_positions()
        marks: dict[str, Decimal] = {}
        for p in pos_list:
            marks[p.symbol] = p.entry_price
            # Prefer last mark from agent if same symbol
            if st.get("last_mark_price") and p.symbol == settings.bot_symbol.upper():
                with contextlib.suppress(Exception):
                    marks[p.symbol] = Decimal(str(st["last_mark_price"]))
            with contextlib.suppress(Exception):
                unreal += p.unrealized_pnl(marks[p.symbol])
            positions.append(p.to_dict(marks.get(p.symbol)))
        if hasattr(broker, "get_equity"):
            try:
                equity = str(await broker.get_equity(marks))
            except Exception:
                equity = balance
        else:
            equity = balance
        perf = loop.performance_snapshot(
            quote_balance=Decimal(str(bal)),
            equity=Decimal(str(equity)),
            unrealized=unreal,
        )
        st = {**st, "performance": perf, "thinking": loop._current_thinking}
    except Exception as exc:
        balance = f"error: {exc}"
        perf = st.get("performance") or loop.performance_snapshot()

    return {
        "execution_mode": settings.execution_mode,
        "broker": broker_name(settings),
        "real_money": settings.execution_mode == "live" and settings.live_orders_armed,
        "real_trading": settings.execution_mode == "live",
        "agent": st,
        "live_feed": loop.live_feed(limit=limit),
        "thoughts": loop.thoughts(limit=min(limit, 20)),
        "thinking": loop._current_thinking or st.get("thinking"),
        "performance": st.get("performance") if isinstance(st, dict) else None,
        "metrics": st.get("metrics") if isinstance(st, dict) else None,
        "balance": balance,
        "equity": equity,
        "positions": positions,
        "hint": (
            "Testnet: keys from https://testnet.binance.vision — fake funds only."
            if settings.is_testnet_mode
            else "Paper: local simulation — no real money."
            if settings.execution_mode == "paper"
            else "LIVE MODE: orders go to Binance Mainnet (real money)."
        ),
    }


@router.get("/metrics")
async def agent_metrics(
    settings: SettingsDep,
    session: SessionDep,
) -> dict[str, object]:
    loop = get_trading_loop()
    st = loop.status()
    metrics = dict(st.get("metrics") or {})
    # Persistent history from DB (survives restarts) — session counters only
    # cover the current agent run.
    rows = await session.execute(
        select(SignalModel.action, func.count(SignalModel.id)).group_by(SignalModel.action)
    )
    counts: dict[str, int] = {action: int(count) for action, count in rows.all()}
    metrics["signals_buy"] = int(counts.get("BUY", 0))
    metrics["signals_sell"] = int(counts.get("SELL", 0))
    metrics["signals_hold"] = int(counts.get("HOLD", 0))
    filled = await session.scalar(
        select(func.count(OrderModel.id)).where(OrderModel.status == "FILLED")
    )
    metrics["orders_filled"] = int(filled or 0)
    wins = await session.scalar(
        select(func.count(PositionModel.id)).where(
            PositionModel.status == "CLOSED", PositionModel.realized_pnl > 0
        )
    )
    losses = await session.scalar(
        select(func.count(PositionModel.id)).where(
            PositionModel.status == "CLOSED", PositionModel.realized_pnl < 0
        )
    )
    metrics["wins"] = int(wins or 0)
    metrics["losses"] = int(losses or 0)
    total_pnl = await session.scalar(
        select(func.coalesce(func.sum(PositionModel.realized_pnl), 0)).where(
            PositionModel.status == "CLOSED"
        )
    )
    metrics["realized_pnl"] = str(total_pnl)
    return {
        "metrics": metrics,
        "running": st.get("running"),
        "execution_mode": st.get("execution_mode"),
        "broker": st.get("broker"),
        "last_mark_price": st.get("last_mark_price"),
        "last_signal": st.get("last_signal"),
        "last_decision": st.get("last_decision"),
        "last_order": st.get("last_order"),
        "real_money": settings.execution_mode == "live" and settings.live_orders_armed,
    }


@router.get("/brain")
async def agent_brain(settings: SettingsDep) -> dict[str, object]:
    """Autonomous brain state: per-symbol strategy selection + review log."""
    loop = get_trading_loop()
    st = loop.status()
    return {
        "ok": True,
        "autonomous": bool(getattr(settings, "agent_autonomous", True)),
        "watchlist": st.get("watchlist") or [],
        "brain": st.get("brain") or {},
        "memory": st.get("memory") or {},
        "running": st.get("running"),
        "note": (
            "Selection only picks the signal generator — every order still "
            "passes the RiskManager and kill-switch gates."
        ),
    }


@router.post("/brain/review")
async def agent_brain_review(
    settings: SettingsDep,
    symbols: str = Query(default=""),
) -> dict[str, object]:
    """Queue a forced strategy review (applied on the next agent iteration)."""
    loop = get_trading_loop()
    target = [s.strip().upper() for s in symbols.split(",") if s.strip()] or None
    queued = loop.force_brain_review(target)
    return {
        "ok": True,
        "queued_symbols": queued,
        "autonomous": bool(getattr(settings, "agent_autonomous", True)),
        "message": "Review queued — runs on the next iteration with fresh candles.",
    }


@router.get("/universe")
async def agent_universe(
    settings: SettingsDep,
    force: bool = Query(default=False),
) -> dict[str, object]:
    """Rank top USDT pairs (volume) and selective pick (micro-BT > 0)."""
    loop = get_trading_loop()
    ranking = await loop.rescan_universe(force=force)
    return {
        "ok": True,
        "real_money": False,
        "universe_enabled": bool(getattr(settings, "bot_universe_enabled", True)),
        "universe_size": int(getattr(settings, "bot_universe_size", 20)),
        "require_positive_micro_bt": bool(getattr(settings, "bot_require_positive_micro_bt", True)),
        "min_pick_score": float(getattr(settings, "bot_min_pick_score", 55.0)),
        "selected_symbol": settings.bot_symbol,
        "picked": loop.status().get("picked"),
        "ranking": ranking,
        "disclaimer": (
            "Score is a heuristic on past bars — not a guarantee of profit. "
            "Risk management is always applied before execution."
        ),
    }
