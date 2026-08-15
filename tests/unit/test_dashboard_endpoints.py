"""Dashboard demonstrativo endpoints: /positions/history, /positions/equity,
/agent/metrics merge with persistent DB counters (no network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.storage.database import async_session_factory
from app.storage.models import (
    AccountSnapshotModel,
    OrderModel,
    PositionModel,
    SignalModel,
)

NOW = datetime.now(UTC)


async def _seed() -> None:
    async with async_session_factory()() as session:
        session.add(
            SignalModel(
                signal_id="sig-1",
                symbol="BTCUSDT",
                action="BUY",
                strength="WEAK",
                price=Decimal("100"),
                strategy="ema_cross_3_5",
                reason="test",
            )
        )
        session.add(
            OrderModel(
                client_order_id="ord-1",
                symbol="BTCUSDT",
                side="SELL",
                order_type="MARKET",
                quantity=Decimal("0.001"),
                status="FILLED",
                filled_quantity=Decimal("0.001"),
                filled_price=Decimal("101"),
                quote_amount=Decimal("0.101"),
                fee=Decimal("0.000101"),
                fee_asset="USDT",
            )
        )
        session.add(
            PositionModel(
                position_id="pos-1",
                symbol="BTCUSDT",
                side="LONG",
                status="CLOSED",
                quantity=Decimal("0.01"),
                entry_price=Decimal("100"),
                stop_loss=Decimal("99"),
                take_profit=Decimal("102"),
                exit_price=Decimal("101"),
                realized_pnl=Decimal("0.01"),
                opened_at=NOW - timedelta(minutes=10),
                closed_at=NOW,
            )
        )
        session.add(
            PositionModel(
                position_id="pos-2",
                symbol="ETHUSDT",
                side="LONG",
                status="OPEN",
                quantity=Decimal("0.1"),
                entry_price=Decimal("10"),
                stop_loss=Decimal("9.5"),
                take_profit=Decimal("12"),
                opened_at=NOW,
            )
        )
        session.add(
            AccountSnapshotModel(
                quote_balance=Decimal("1000.00"),
                equity=Decimal("1000.00"),
                open_positions=0,
                daily_pnl=Decimal("0"),
                created_at=NOW - timedelta(minutes=10),
            )
        )
        session.add(
            AccountSnapshotModel(
                quote_balance=Decimal("1001.00"),
                equity=Decimal("1001.00"),
                open_positions=0,
                daily_pnl=Decimal("1.00"),
                created_at=NOW,
            )
        )
        await session.commit()


async def test_history_lists_only_closed_trades(client) -> None:
    await _seed()
    r = await client.get("/api/positions/history")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 1
    assert data["trades"][0]["symbol"] == "BTCUSDT"
    assert data["wins"] == 1
    assert data["losses"] == 0
    assert data["total_pnl"] == "0.01"
    assert data["win_rate_pct"] == 100.0
    trade = data["trades"][0]
    assert trade["pnl_pct"] == "1.00"
    assert trade["duration_seconds"] == 600


async def test_equity_returns_chronological_points(client) -> None:
    await _seed()
    r = await client.get("/api/positions/equity?limit=10")
    assert r.status_code == 200
    data = r.json()
    assert data["count"] == 2
    points = data["points"]
    assert points[0]["balance"] == "1000.00"
    assert points[1]["balance"] == "1001.00"


async def test_metrics_merge_persistent_db(client) -> None:
    await _seed()
    r = await client.get("/api/agent/metrics")
    assert r.status_code == 200
    m = r.json()["metrics"]
    assert m["signals_buy"] == 1
    assert m["signals_hold"] == 0
    assert m["orders_filled"] == 1
    assert m["wins"] == 1
    assert m["losses"] == 0
    assert Decimal(m["realized_pnl"]) == Decimal("0.01")
