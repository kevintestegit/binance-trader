"""Live agent visibility — signals, risk, fills, metrics (paper or testnet)."""

from __future__ import annotations

from fastapi import APIRouter, Query

from app.api.dependencies import SettingsDep
from app.execution.factory import broker_name, get_active_broker
from app.services.trading_loop import get_trading_loop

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
                try:
                    marks[p.symbol] = Decimal(str(st["last_mark_price"]))
                except Exception:
                    pass
            try:
                unreal += p.unrealized_pnl(marks[p.symbol])
            except Exception:
                pass
            positions.append(p.to_dict(marks.get(p.symbol)))
        if hasattr(broker, "get_equity"):
            try:
                equity = str(await broker.get_equity(marks))  # type: ignore[misc]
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
        "real_money": False,
        "real_trading": False,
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
            else "Paper: local simulation only."
        ),
    }


@router.get("/metrics")
async def agent_metrics() -> dict[str, object]:
    loop = get_trading_loop()
    st = loop.status()
    return {
        "metrics": st.get("metrics"),
        "running": st.get("running"),
        "execution_mode": st.get("execution_mode"),
        "broker": st.get("broker"),
        "last_mark_price": st.get("last_mark_price"),
        "last_signal": st.get("last_signal"),
        "last_decision": st.get("last_decision"),
        "last_order": st.get("last_order"),
        "real_money": False,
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
            "Paper only until live is explicitly armed."
        ),
    }
