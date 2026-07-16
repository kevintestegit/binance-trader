"""Unit tests for universe filters + pair scoring gates."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.config.settings import Settings
from app.domain.candles import Candle, Timeframe
from app.market.universe import _is_leveraged_or_junk
from app.services.pair_scorer import pick_best, score_pair
from app.services.pair_scorer import PairScore


def _candle(i: int, close: str, symbol: str = "BTCUSDT") -> Candle:
    t0 = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(hours=i)
    c = Decimal(close)
    return Candle(
        symbol=symbol,
        interval=Timeframe.H1,
        open_time=t0,
        close_time=t0 + timedelta(hours=1) - timedelta(milliseconds=1),
        open=c,
        high=c + Decimal("10"),
        low=c - Decimal("10"),
        close=c,
        volume=Decimal("100"),
        quote_volume=Decimal("1000000"),
        trades=10,
        is_closed=True,
    )


def test_junk_filter():
    assert _is_leveraged_or_junk("USDCUSDT", "USDC") is True
    assert _is_leveraged_or_junk("BTCUSDT", "BTC") is False
    assert _is_leveraged_or_junk("BTCUPUSDT", "BTCUP") is True


def test_pick_best_requires_eligible():
    a = PairScore(
        symbol="AAAUSDT",
        score=90.0,
        eligible=False,
        micro_return_pct=Decimal("-1"),
        trend_align=1.0,
        cross_fresh=1.0,
        liquidity=1.0,
        reason="no",
        quote_volume_24h="1",
    )
    b = PairScore(
        symbol="BBBUSDT",
        score=60.0,
        eligible=True,
        micro_return_pct=Decimal("1.5"),
        trend_align=0.5,
        cross_fresh=0.5,
        liquidity=0.5,
        reason="ok",
        quote_volume_24h="1",
    )
    assert pick_best([a, b]) is b
    assert pick_best([a]) is None


def test_score_pair_selective_rejects_negative_micro(monkeypatch):
    settings = Settings(
        trading_enabled=True,
        bot_require_positive_micro_bt=True,
        bot_min_pick_score=10.0,
        bot_ema_fast=3,
        bot_ema_slow=5,
        bot_use_confirmations=False,
    )
    # Force micro return negative
    monkeypatch.setattr(
        "app.services.pair_scorer.micro_backtest_return_pct",
        lambda *a, **k: Decimal("-2.5"),
    )
    candles = [_candle(i, str(100 + i)) for i in range(40)]
    ps = score_pair(
        "BTCUSDT",
        candles,
        settings=settings,
        quote_volume_24h=Decimal("1e9"),
        max_quote_volume=Decimal("1e9"),
    )
    assert ps.eligible is False
    assert "micro_bt" in ps.reason


def test_chop_rejects_pair(monkeypatch):
    settings = Settings(
        trading_enabled=True,
        bot_require_positive_micro_bt=False,
        bot_min_pick_score=10.0,
        bot_ema_fast=3,
        bot_ema_slow=5,
        bot_chop_atr_max=Decimal("0.05"),
        bot_chop_sep_max=Decimal("0.05"),
    )
    monkeypatch.setattr(
        "app.services.pair_scorer.micro_backtest_return_pct",
        lambda *a, **k: Decimal("5"),
    )
    monkeypatch.setattr(
        "app.services.pair_scorer._is_chop",
        lambda *a, **k: (True, "chop test"),
    )
    candles = [_candle(i, str(100 + i)) for i in range(40)]
    ps = score_pair(
        "BTCUSDT",
        candles,
        settings=settings,
        quote_volume_24h=Decimal("1e9"),
        max_quote_volume=Decimal("1e9"),
    )
    assert ps.eligible is False
    assert "chop" in ps.reason


def test_score_pair_selective_accepts_positive_micro(monkeypatch):
    settings = Settings(
        trading_enabled=True,
        bot_require_positive_micro_bt=True,
        bot_min_pick_score=10.0,
        bot_ema_fast=3,
        bot_ema_slow=5,
        bot_use_confirmations=False,
    )
    monkeypatch.setattr(
        "app.services.pair_scorer.micro_backtest_return_pct",
        lambda *a, **k: Decimal("3.2"),
    )
    candles = [_candle(i, str(100 + i)) for i in range(40)]
    ps = score_pair(
        "ETHUSDT",
        candles,
        settings=settings,
        quote_volume_24h=Decimal("5e8"),
        max_quote_volume=Decimal("1e9"),
    )
    assert ps.eligible is True
    assert ps.micro_return_pct == Decimal("3.2")
