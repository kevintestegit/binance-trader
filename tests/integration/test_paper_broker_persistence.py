"""PaperBroker must survive process restart via SQLite persistence."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.config.settings import get_settings
from app.domain.orders import OrderSide, OrderStatus
from app.execution.paper_broker import PaperBroker, reset_paper_broker
from app.storage.database import dispose_engine, init_db

TEST_DB = Path(__file__).resolve().parents[1] / "test_trader.db"


async def _fresh_db() -> None:
    reset_paper_broker()
    get_settings.cache_clear()
    await dispose_engine()
    if TEST_DB.exists():
        TEST_DB.unlink()
    await init_db()


@pytest.mark.asyncio
async def test_balance_and_position_survive_restart() -> None:
    await _fresh_db()

    b1 = PaperBroker(
        initial_balance=Decimal("10000"),
        fee_percent=Decimal("0"),
        slippage_percent=Decimal("0"),
        persist=True,
    )
    order = await b1.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("100"),
        client_order_id="persist-buy-1",
    )
    assert order.status == OrderStatus.FILLED
    bal1 = await b1.get_balance()
    pos1 = await b1.get_positions()
    assert len(pos1) == 1
    assert pos1[0].quantity == Decimal("1")
    assert bal1 == Decimal("9900.00000000")

    # Simulate application restart: new broker instance, no shared memory
    b2 = PaperBroker(
        initial_balance=Decimal("10000"),  # should NOT reset existing ledger
        fee_percent=Decimal("0"),
        slippage_percent=Decimal("0"),
        persist=True,
    )
    bal2 = await b2.get_balance()
    pos2 = await b2.get_positions()
    assert bal2 == bal1
    assert len(pos2) == 1
    assert pos2[0].symbol == "BTCUSDT"
    assert pos2[0].entry_price == Decimal("100.00000000")

    # Idempotency across restart
    again = await b2.submit_order(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        quantity=Decimal("1"),
        price=Decimal("100"),
        client_order_id="persist-buy-1",
    )
    assert again.client_order_id == "persist-buy-1"
    assert await b2.get_balance() == bal2

    reset_paper_broker()
    await dispose_engine()


@pytest.mark.asyncio
async def test_empty_db_seeds_initial_balance() -> None:
    await _fresh_db()

    b = PaperBroker(
        initial_balance=Decimal("12345.67"),
        persist=True,
    )
    assert await b.get_balance() == Decimal("12345.67")
    # Second load should keep the snapshot, not re-seed from a different default
    b2 = PaperBroker(initial_balance=Decimal("1"), persist=True)
    assert await b2.get_balance() == Decimal("12345.67")

    reset_paper_broker()
    await dispose_engine()
