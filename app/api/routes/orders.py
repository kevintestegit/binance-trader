"""Paper order listing (broker memory + DB audit)."""

from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.api.dependencies import BrokerDep, SessionDep
from app.storage.models import OrderModel

router = APIRouter()


@router.get("")
@router.get("/")
async def list_orders(
    broker: BrokerDep,
    session: SessionDep,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, object]:
    """List recent paper orders from DB audit (fallback: broker reconcile)."""
    result = await session.execute(
        select(OrderModel).order_by(OrderModel.created_at.desc()).limit(limit)
    )
    rows = result.scalars().all()
    if rows:
        return {
            "count": len(rows),
            "source": "database",
            "orders": [
                {
                    "client_order_id": r.client_order_id,
                    "symbol": r.symbol,
                    "side": r.side,
                    "status": r.status,
                    "quantity": str(r.quantity),
                    "filled_price": str(r.filled_price) if r.filled_price else None,
                    "fee": str(r.fee),
                    "rejection_reason": r.rejection_reason,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                }
                for r in rows
            ],
            "real_trading": False,
        }

    # Fallback to in-memory broker ledger
    snap = await broker.reconcile()
    return {
        "count": snap.get("orders_count", 0),
        "source": "paper_broker_memory",
        "orders": [],
        "reconcile": snap,
        "real_trading": False,
    }
