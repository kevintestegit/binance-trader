"""StrategyBrain — autonomous selection, hysteresis and live-memory blend."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.agent.brain import StrategyBrain
from app.agent.memory import PerformanceMemory
from app.config.settings import get_settings
from app.domain.candles import Candle, Timeframe
from app.strategies.base import Strategy
from app.strategies.ema_cross import EmaCrossStrategy


def _candles(n: int = 260, start: float = 100.0) -> list[Candle]:
    """Strongly trending market with small pullbacks (edge-friendly)."""
    base = datetime(2024, 1, 1, tzinfo=UTC)
    out: list[Candle] = []
    price = Decimal(str(start))
    for i in range(n):
        drift = Decimal("0.8") if i % 7 != 0 else Decimal("-0.4")
        open_p = price
        close_p = price + drift
        out.append(
            Candle(
                symbol="BTCUSDT",
                interval=Timeframe.H1,
                open_time=base + timedelta(hours=i),
                close_time=base + timedelta(hours=i, minutes=59, seconds=59),
                open=open_p,
                high=max(open_p, close_p) + Decimal("0.3"),
                low=min(open_p, close_p) - Decimal("0.3"),
                close=close_p,
                volume=Decimal("50"),
                quote_volume=Decimal("5000"),
                trades=100,
            )
        )
        price = close_p
    return out


def _brain(tmp_path, **overrides) -> tuple[StrategyBrain, PerformanceMemory]:
    settings = get_settings()
    settings.agent_autonomous = True
    settings.agent_min_bars_for_review = 50
    settings.agent_backtest_bars = 260
    settings.agent_min_trades = 2
    settings.agent_switch_margin_pct = 0.0
    settings.agent_review_minutes = 240
    settings.agent_memory_path = str(tmp_path / "mem.json")
    for k, v in overrides.items():
        setattr(settings, k, v)
    mem = PerformanceMemory(settings.agent_memory_path)
    return StrategyBrain(settings, mem), mem


def test_default_selection_is_baseline_ema(tmp_path):
    brain, _ = _brain(tmp_path)
    assert brain.selected_name("BTCUSDT") == "baseline_ema"
    strat = brain.strategy_for("BTCUSDT")
    assert isinstance(strat, EmaCrossStrategy)
    assert strat.fast_period == get_settings().bot_ema_fast


def test_review_skipped_with_insufficient_bars(tmp_path):
    brain, _ = _brain(tmp_path)
    entry = brain.review("BTCUSDT", _candles(n=40))  # < agent_min_bars_for_review=50
    assert entry is None
    assert brain.selected_name("BTCUSDT") == "baseline_ema"


def test_review_produces_entry_and_consistent_selection(tmp_path):
    brain, _ = _brain(tmp_path)
    candles = _candles()
    entry = brain.review("BTCUSDT", candles)
    assert entry is not None
    assert entry["symbol"] == "BTCUSDT"
    assert entry["chosen"] == brain.selected_name("BTCUSDT")
    assert len(entry["candidates"]) >= 4
    # All candidates scored with Decimal-string fields
    for cand in entry["candidates"]:
        Decimal(cand["score"])
        Decimal(cand["backtest_return_pct"])


def test_hysteresis_keeps_incumbent_on_same_data(tmp_path):
    brain, _ = _brain(tmp_path)
    candles = _candles()
    first = brain.review("BTCUSDT", candles)
    assert first is not None
    # Same data → identical scores → incumbent (argmax of round 1) must stay
    brain.force_review("BTCUSDT")
    second = brain.review("BTCUSDT", candles)
    assert second is not None
    assert second["switched"] is False
    assert second["chosen"] == first["chosen"]


def test_huge_margin_blocks_any_switch(tmp_path):
    brain, _ = _brain(tmp_path, agent_switch_margin_pct=1000.0)
    entry = brain.review("BTCUSDT", _candles())
    assert entry is not None
    assert entry["switched"] is False
    assert brain.selected_name("BTCUSDT") == "baseline_ema"


def test_review_due_timer_and_force(tmp_path):
    brain, _ = _brain(tmp_path, agent_review_minutes=240)
    assert brain.review_due("BTCUSDT") is True
    brain.review("BTCUSDT", _candles())
    assert brain.review_due("BTCUSDT") is False
    brain.force_review("BTCUSDT")
    assert brain.review_due("BTCUSDT") is True


def test_autonomy_disabled_never_due(tmp_path):
    brain, _ = _brain(tmp_path, agent_autonomous=False)
    assert brain.review_due("BTCUSDT") is False


def test_live_memory_blends_into_score(tmp_path):
    brain_plain, _ = _brain(tmp_path)
    candles = [c for c in _candles() if c.is_closed]

    brain_live, mem = _brain(tmp_path)
    # Give the baseline strategy's own name a +10% clamped live edge
    strat_name = brain_live.candidates()[0][1]().name
    mem.record_outcome("BTCUSDT", strat_name, Decimal("1000"))  # +10% of 10k

    scored_plain = {
        c.name: c for c in (
            brain_plain._score_candidate("BTCUSDT", n, f, candles)
            for n, f in brain_plain.candidates()
        )
    }
    scored_live = {
        c.name: c for c in (
            brain_live._score_candidate("BTCUSDT", n, f, candles)
            for n, f in brain_live.candidates()
        )
    }
    weight = Decimal(str(brain_live.settings.agent_live_pnl_weight))
    baseline_key = "baseline_ema"
    diff = scored_live[baseline_key].score - scored_plain[baseline_key].score
    assert diff == weight * Decimal("10")
    # Non-baseline candidates unaffected by that memory entry
    other = next(k for k in scored_plain if k != baseline_key)
    assert scored_live[other].score == scored_plain[other].score


def test_state_exposes_selection_and_reviews(tmp_path):
    brain, _ = _brain(tmp_path)
    brain.review("BTCUSDT", _candles())
    state = brain.state()
    assert state["enabled"] is True
    assert "BTCUSDT" in state["last_review"]
    assert len(state["reviews"]) == 1
    assert state["reviews"][0]["symbol"] == "BTCUSDT"


def test_candidates_are_strategies(tmp_path):
    brain, _ = _brain(tmp_path)
    pool = brain.candidates()
    assert pool[0][0] == "baseline_ema"
    for _name, factory in pool:
        strat: Strategy = factory()
        assert isinstance(strat, Strategy)
