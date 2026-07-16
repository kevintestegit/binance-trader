"""PaperBroker unit tests — in-memory simulation, no risk inside broker."""

from decimal import Decimal

import pytest

from app.domain.orders import OrderSide, OrderStatus
from app.execution.paper_broker import PaperBroker, reset_paper_broker


@pytest.fixture
def broker() -> PaperBroker:
    reset_paper_broker()
    return PaperBroker(
        initial_balance=Decimal("10000"),
        fee_percent=Decimal("0.001"),
        slippage_percent=Decimal("0.05"),  # 0.05% via /100 path
        persist=False,
    )


@pytest.mark.asyncio
async def test_buy_applies_slippage_and_fee(broker: PaperBroker) -> None:
    order = await broker.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("100"),
        client_order_id="buy-1",
    )
    assert order.status == OrderStatus.FILLED
    # buy fill = 100 * (1 + 0.05/100) = 100.05
    assert order.filled_price == Decimal("100.05000000")
    # notional 100.05, fee 0.10005 → total ~100.15005
    bal = await broker.get_balance()
    assert bal < Decimal("10000")
    assert bal == Decimal("10000") - (
        Decimal("100.05000000") + Decimal("0.10005000")
    ).quantize(Decimal("0.00000001"))

    positions = await broker.get_positions()
    assert len(positions) == 1
    assert positions[0].entry_price == Decimal("100.05000000")


@pytest.mark.asyncio
async def test_idempotent_client_order_id(broker: PaperBroker) -> None:
    o1 = await broker.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        price=Decimal("100"),
        client_order_id="same-id",
    )
    bal1 = await broker.get_balance()
    o2 = await broker.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("0.1"),
        price=Decimal("100"),
        client_order_id="same-id",
    )
    bal2 = await broker.get_balance()
    assert o1.client_order_id == o2.client_order_id
    assert bal1 == bal2
    assert o1.status == o2.status


@pytest.mark.asyncio
async def test_sell_rejects_oversize(broker: PaperBroker) -> None:
    await broker.submit_order(
        symbol="ETHUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("1000"),
        client_order_id="b1",
    )
    sell = await broker.submit_order(
        symbol="ETHUSDT",
        side=OrderSide.SELL,
        quantity=Decimal("2"),
        price=Decimal("1100"),
        client_order_id="s1",
    )
    assert sell.status == OrderStatus.REJECTED
    assert "exceeds" in (sell.rejection_reason or "").lower()


@pytest.mark.asyncio
async def test_weighted_average_entry(broker: PaperBroker) -> None:
    await broker.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("100"),
        client_order_id="b1",
    )
    # disable slippage path confusion: use 0 slippage broker for avg math
    b = PaperBroker(
        initial_balance=Decimal("100000"),
        fee_percent=Decimal("0"),
        slippage_percent=Decimal("0"),
        persist=False,
    )
    await b.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("100"),
        client_order_id="a1",
    )
    await b.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("200"),
        client_order_id="a2",
    )
    pos = (await b.get_positions())[0]
    assert pos.quantity == Decimal("2")
    assert pos.entry_price == Decimal("150.00000000")


@pytest.mark.asyncio
async def test_sell_realizes_pnl(broker: PaperBroker) -> None:
    b = PaperBroker(
        initial_balance=Decimal("100000"),
        fee_percent=Decimal("0"),
        slippage_percent=Decimal("0"),
        persist=False,
    )
    await b.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("100"),
        client_order_id="b",
    )
    sell = await b.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.SELL,
        quantity=Decimal("1"),
        price=Decimal("110"),
        client_order_id="s",
    )
    assert sell.status == OrderStatus.FILLED
    assert sell.metadata.get("realized_pnl") == "10.00000000"
    assert len(await b.get_positions()) == 0
    assert await b.get_balance() == Decimal("100010.00000000")


@pytest.mark.asyncio
async def test_insufficient_balance(broker: PaperBroker) -> None:
    order = await broker.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1000"),
        price=Decimal("100"),
        client_order_id="too-big",
    )
    assert order.status == OrderStatus.REJECTED
    assert await broker.get_balance() == Decimal("10000")


@pytest.mark.asyncio
async def test_reconcile(broker: PaperBroker) -> None:
    snap = await broker.reconcile()
    assert snap["broker"] == "PaperBroker"
    assert snap["real_trading"] is False
    assert "balance" in snap
