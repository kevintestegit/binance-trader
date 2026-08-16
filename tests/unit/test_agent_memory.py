"""PerformanceMemory — persistence, stats and live-edge clamping."""

from __future__ import annotations

from decimal import Decimal

from app.agent.memory import PerformanceMemory


def _mem(tmp_path):
    return PerformanceMemory(tmp_path / "agent_memory.json")


def test_record_outcome_and_stats(tmp_path):
    mem = _mem(tmp_path)
    mem.record_outcome("BTCUSDT", "donchian_55_20", Decimal("50"))
    mem.record_outcome("BTCUSDT", "donchian_55_20", Decimal("-20"))
    mem.record_outcome("BTCUSDT", "donchian_55_20", Decimal("10"))

    stat = mem.stats("BTCUSDT", "donchian_55_20")
    assert stat is not None
    assert stat.trades == 3
    assert stat.wins == 2
    assert stat.realized_pnl_d == Decimal("40")

    d = stat.to_dict()
    assert d["losses"] == 1
    assert d["win_rate_pct"] == 66.7


def test_persistence_roundtrip(tmp_path):
    mem = _mem(tmp_path)
    mem.record_outcome("ETHUSDT", "ema_cross_7_14", Decimal("-5"))
    mem.note_symbol_strategy("ETHUSDT", "ema_cross_7_14")

    reloaded = _mem(tmp_path)
    stat = reloaded.stats("ETHUSDT", "ema_cross_7_14")
    assert stat is not None
    assert stat.trades == 1
    assert stat.realized_pnl_d == Decimal("-5")
    assert reloaded.strategy_for_symbol("ETHUSDT") == "ema_cross_7_14"


def test_live_edge_clamped_and_guarded(tmp_path):
    mem = _mem(tmp_path)
    # +1000 on 10000 capital = +10% → exactly at clamp
    mem.record_outcome("BTCUSDT", "mean_reversion_14", Decimal("1000"))
    edge = mem.live_edge_pct("BTCUSDT", "mean_reversion_14", capital=Decimal("10000"))
    assert edge == Decimal("10")

    # Beyond clamp stays at +10
    mem.record_outcome("BTCUSDT", "mean_reversion_14", Decimal("5000"))
    assert mem.live_edge_pct(
        "BTCUSDT", "mean_reversion_14", capital=Decimal("10000")
    ) == Decimal("10")

    # Negative side clamps at -10
    mem.record_outcome("SOLUSDT", "mean_reversion_14", Decimal("-99999"))
    assert mem.live_edge_pct(
        "SOLUSDT", "mean_reversion_14", capital=Decimal("10000")
    ) == Decimal("-10")

    # Zero capital / unknown keys → zero
    assert mem.live_edge_pct("X", "y", capital=Decimal("0")) == Decimal("0")
    assert mem.live_edge_pct("NOPE", "nope", capital=Decimal("10000")) == Decimal("0")


def test_unknown_strategy_not_recorded(tmp_path):
    mem = _mem(tmp_path)
    mem.record_outcome("BTCUSDT", "unknown", Decimal("10"))
    assert mem.stats("BTCUSDT", "unknown") is None


def test_to_dict_shape(tmp_path):
    mem = _mem(tmp_path)
    mem.record_outcome("BTCUSDT", "donchian_55_20", Decimal("1"))
    d = mem.to_dict()
    assert "stats" in d and "symbol_strategy" in d
    assert "BTCUSDT|donchian_55_20" in d["stats"]
