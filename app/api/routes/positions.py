"""Paper positions, account and orders."""

from __future__ import annotations

from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.dependencies import BrokerDep, ExchangeDep, RiskDep, SessionDep
from app.domain.orders import OrderSide
from app.storage.models import OrderModel, RiskEventModel, TradeLogModel

router = APIRouter()


class PaperOrderRequest(BaseModel):
    symbol: str = "BTCUSDT"
    side: OrderSide
    quantity: Decimal = Field(default=Decimal("0"), ge=0)


@router.get("")
@router.get("/")
async def list_positions(
    broker: BrokerDep,
    exchange: ExchangeDep,
) -> dict[str, object]:
    """Open paper positions with mark prices."""
    positions = await broker.get_positions()
    mark_prices: dict[str, Decimal] = {}
    for p in positions:
        if p.symbol not in mark_prices:
            try:
                mark_prices[p.symbol] = await exchange.get_ticker_price(p.symbol)
            except Exception:
                mark_prices[p.symbol] = p.entry_price

    balance = await broker.get_balance()
    equity = await broker.get_equity(mark_prices)
    return {
        "count": len(positions),
        "balance": str(balance),
        "equity": str(equity),
        "positions": [p.to_dict(mark_prices.get(p.symbol)) for p in positions],
        "broker": broker.name,
        "real_trading": False,
    }


@router.get("/account")
async def account(broker: BrokerDep, exchange: ExchangeDep) -> dict[str, object]:
    positions = await broker.get_positions()
    marks: dict[str, Decimal] = {}
    for p in positions:
        try:
            marks[p.symbol] = await exchange.get_ticker_price(p.symbol)
        except Exception:
            marks[p.symbol] = p.entry_price

    balance = await broker.get_balance()
    equity = (
        await broker.get_equity(marks)  # type: ignore[attr-defined]
        if hasattr(broker, "get_equity")
        else balance
    )
    daily = (
        await broker.get_daily_pnl()  # type: ignore[attr-defined]
        if hasattr(broker, "get_daily_pnl")
        else Decimal("0")
    )
    snap = broker.snapshot() if hasattr(broker, "snapshot") else {"broker": broker.name}
    return {
        **snap,
        "quote_balance": str(balance),
        "equity": str(equity),
        "daily_pnl": str(daily),
        "open_positions": len(positions),
        "real_money": False,
    }


@router.post("/orders")
async def place_paper_order(
    body: PaperOrderRequest,
    broker: BrokerDep,
    exchange: ExchangeDep,
    risk: RiskDep,
    session: SessionDep,
) -> dict[str, object]:
    """Risk-check then simulate a paper order."""
    try:
        mark = await exchange.get_ticker_price(body.symbol)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Price fetch failed: {exc}") from exc

    positions = await broker.get_positions()
    equity = await broker.get_equity({body.symbol.upper(): mark})
    balance = await broker.get_balance()
    daily = await broker.get_daily_pnl()

    decision = risk.check_order(
        side=body.side,
        symbol=body.symbol,
        price=mark,
        equity=equity,
        quote_balance=balance,
        open_positions=positions,
        daily_pnl=daily,
        requested_quantity=body.quantity if body.quantity > 0 else None,
    )

    session.add(
        RiskEventModel(
            symbol=body.symbol.upper(),
            action=body.side.value,
            approved=decision.approved,
            rule_violated=decision.rule_violated,
            reason=decision.reason,
            quantity=decision.quantity,
            payload=decision.to_dict(),
        )
    )

    if not decision.approved:
        return {
            "order": None,
            "risk": decision.to_dict(),
            "broker": "PaperBroker",
            "real_trading": False,
            "note": "Rejected by RiskManager — order not submitted",
        }

    order = await broker.submit_order(
        symbol=body.symbol,
        side=body.side,
        quantity=decision.quantity,
        price=mark,
        stop_loss=decision.stop_loss_price,
        take_profit=decision.take_profit_price,
    )

    session.add(
        OrderModel(
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side.value,
            order_type=order.order_type.value,
            quantity=order.quantity,
            price=order.price,
            status=order.status.value,
            filled_quantity=order.filled_quantity,
            filled_price=order.filled_price,
            quote_amount=order.quote_amount,
            fee=order.fee,
            fee_asset=order.fee_asset,
            rejection_reason=order.rejection_reason,
            extra=order.metadata or None,
        )
    )
    session.add(
        TradeLogModel(
            event_type="ORDER_" + order.status.value,
            symbol=order.symbol,
            message=f"{order.side.value} paper order",
            payload=order.to_dict(),
        )
    )

    return {
        "order": order.to_dict(),
        "risk": decision.to_dict(),
        "broker": "PaperBroker",
        "real_trading": False,
        "note": "Order simulated locally — nothing sent to Binance trading API",
    }


@router.get("/logs")
async def trade_logs(
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, object]:
    result = await session.execute(
        select(TradeLogModel).order_by(TradeLogModel.created_at.desc()).limit(limit)
    )
    rows = result.scalars().all()
    return {
        "count": len(rows),
        "logs": [
            {
                "event_type": r.event_type,
                "symbol": r.symbol,
                "message": r.message,
                "payload": r.payload,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }
