"""Autonomous strategy-selection brain.

Every ``agent_review_minutes`` the agent re-evaluates which strategy should
trade each watched symbol:

1. Run a no-look-ahead backtest of every candidate on the last
   ``agent_backtest_bars`` closed candles (same engine as research scripts).
2. Blend backtest return with the live-performance memory
   (``agent_live_pnl_weight`` x clamped realized PnL%).
3. Apply hysteresis: the incumbent only loses its slot when a challenger
   beats it by more than ``agent_switch_margin_pct`` percentage points AND
   produced at least ``agent_min_trades`` trades (anti one-trade mirage).

The brain NEVER places orders and NEVER relaxes risk rules — it only picks
the signal generator. All RiskManager / kill-switch gates still apply.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.agent.memory import PerformanceMemory
from app.backtesting.engine import BacktestEngine
from app.config.logging import get_logger
from app.config.settings import Settings
from app.domain.candles import Candle
from app.strategies.base import Strategy
from app.strategies.donchian import DonchianBreakoutStrategy
from app.strategies.ema_cross import EmaCrossStrategy
from app.strategies.mean_reversion import MeanReversionStrategy

logger = get_logger(__name__)

_ZERO = Decimal("0")

StrategyFactory = Callable[[], Strategy]


def _ema_alt_factory(fast: int, slow: int, trend: int) -> StrategyFactory:
    """Challenger EMA variant (no confirmation filters — raw cross)."""

    def build() -> EmaCrossStrategy:
        return EmaCrossStrategy(
            fast_period=fast,
            slow_period=slow,
            trend_period=trend,
            use_confirmations=False,
        )

    return build


@dataclass
class CandidateScore:
    """One candidate's blended score for a review round."""

    name: str
    backtest_return_pct: Decimal
    trades: int
    wins: int
    live_edge_pct: Decimal
    score: Decimal

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "backtest_return_pct": str(self.backtest_return_pct),
            "trades": self.trades,
            "wins": self.wins,
            "live_edge_pct": str(self.live_edge_pct),
            "score": str(self.score),
        }


@dataclass
class ReviewEntry:
    """Outcome of one strategy review for one symbol."""

    symbol: str
    chosen: str
    previous: str
    switched: bool
    reason: str
    ts: str
    candidates: list[CandidateScore] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "chosen": self.chosen,
            "previous": self.previous,
            "switched": self.switched,
            "reason": self.reason,
            "ts": self.ts,
            "candidates": [c.to_dict() for c in self.candidates],
        }


def _now_iso() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


class StrategyBrain:
    """Per-symbol autonomous strategy selection."""

    def __init__(self, settings: Settings, memory: PerformanceMemory) -> None:
        self.settings = settings
        self.memory = memory
        self._selection: dict[str, str] = {}  # symbol → candidate key
        self._last_review: dict[str, float] = {}  # symbol → monotonic ts
        self._last_review_at: dict[str, str] = {}  # symbol → ISO ts (display)
        self._review_log: deque[ReviewEntry] = deque(maxlen=30)

    # ------------------------------------------------------------------
    # Candidate registry
    # ------------------------------------------------------------------

    def _baseline_factory(self) -> StrategyFactory:
        """Same EMA config the fixed loop used before autonomy (incumbent)."""
        s = self.settings

        def build() -> EmaCrossStrategy:
            return EmaCrossStrategy(
                fast_period=int(s.bot_ema_fast),
                slow_period=int(s.bot_ema_slow),
                trend_period=int(getattr(s, "bot_trend_period", 50)),
                rsi_period=int(getattr(s, "bot_rsi_period", 14)),
                rsi_buy_max=getattr(s, "bot_rsi_buy_max", Decimal("68")),
                rsi_sell_min=getattr(s, "bot_rsi_sell_min", Decimal("32")),
                min_sep_percent=getattr(s, "bot_min_sep_percent", Decimal("0.0004")),
                volume_ma_period=int(getattr(s, "bot_volume_ma_period", 20)),
                use_confirmations=bool(getattr(s, "bot_use_confirmations", True)),
            )

        return build

    def candidates(self) -> list[tuple[str, StrategyFactory]]:
        """Candidate pool: baseline EMA first (incumbent), then challengers."""
        s = self.settings
        pool: list[tuple[str, StrategyFactory]] = [
            ("baseline_ema", self._baseline_factory()),
        ]

        fast, slow = int(s.bot_ema_fast), int(s.bot_ema_slow)
        trend = int(getattr(s, "bot_trend_period", 50))
        for alt_fast, alt_slow in ((9, 21), (12, 26)):
            if (alt_fast, alt_slow) == (fast, slow):
                continue
            pool.append(
                (
                    f"ema_{alt_fast}_{alt_slow}",
                    _ema_alt_factory(alt_fast, alt_slow, trend),
                )
            )

        pool.append(("donchian_55_20", lambda: DonchianBreakoutStrategy(55, 20)))
        pool.append(("donchian_20_8", lambda: DonchianBreakoutStrategy(20, 8)))
        pool.append(
            (
                "mean_reversion_14",
                lambda: MeanReversionStrategy(rsi_period=14, oversold_rsi="30", exit_rsi="55"),
            )
        )
        return pool

    # ------------------------------------------------------------------
    # Selection access
    # ------------------------------------------------------------------

    def selected_name(self, symbol: str) -> str:
        return self._selection.get(symbol.upper(), "baseline_ema")

    def strategy_for(self, symbol: str) -> Strategy:
        """Live strategy instance for a symbol (incumbent until switched)."""
        wanted = self.selected_name(symbol)
        for name, factory in self.candidates():
            if name == wanted:
                return factory()
        return self._baseline_factory()()

    # ------------------------------------------------------------------
    # Review cycle
    # ------------------------------------------------------------------

    def review_due(self, symbol: str) -> bool:
        if not bool(getattr(self.settings, "agent_autonomous", True)):
            return False
        minutes = max(1, int(getattr(self.settings, "agent_review_minutes", 240)))
        last = self._last_review.get(symbol.upper(), 0.0)
        return (time.monotonic() - last) >= minutes * 60

    def force_review(self, symbol: str) -> None:
        self._last_review[symbol.upper()] = 0.0

    def _score_candidate(
        self,
        symbol: str,
        name: str,
        factory: StrategyFactory,
        closed: list[Candle],
    ) -> CandidateScore:
        settings = self.settings
        strategy = factory()
        engine = BacktestEngine(
            strategy=strategy,
            initial_capital=settings.initial_paper_balance,
            settings=settings,
        )
        try:
            result = engine.run(closed)
            raw_ret = result.metrics.get("total_return_pct")
            ret = Decimal(str(raw_ret)) if raw_ret is not None else _ZERO
            trades = len(result.trades)
            wins = sum(1 for t in result.trades if t.pnl > 0)
        except Exception as exc:
            logger.debug("brain candidate %s failed on %s: %s", name, symbol, exc)
            ret, trades, wins = _ZERO, 0, 0

        # Live memory is keyed by the strategy's own name (what orders carry),
        # not the candidate key — keeps EMA variants distinguishable.
        live = self.memory.live_edge_pct(
            symbol,
            strategy.name,
            capital=settings.initial_paper_balance,
        )
        weight = Decimal(str(getattr(settings, "agent_live_pnl_weight", 0.3)))
        score = ret + weight * live
        return CandidateScore(
            name=name,
            backtest_return_pct=ret,
            trades=trades,
            wins=wins,
            live_edge_pct=live,
            score=score,
        )

    def review(self, symbol: str, candles: list[Candle]) -> dict[str, Any] | None:
        """Re-evaluate strategy for *symbol*; returns a review entry dict."""
        settings = self.settings
        sym = symbol.upper()
        bars = int(getattr(settings, "agent_backtest_bars", 400))
        min_bars = int(getattr(settings, "agent_min_bars_for_review", 200))
        closed = [c for c in candles if c.is_closed][-bars:]
        if len(closed) < min_bars:
            return None

        scored = [
            self._score_candidate(sym, name, factory, closed)
            for name, factory in self.candidates()
        ]
        self._last_review[sym] = time.monotonic()
        self._last_review_at[sym] = _now_iso()

        incumbent = self.selected_name(sym)
        min_trades = max(1, int(getattr(settings, "agent_min_trades", 3)))
        margin = Decimal(str(getattr(settings, "agent_switch_margin_pct", 1.5)))

        by_name = {c.name: c for c in scored}
        inc = by_name.get(incumbent)
        inc_score = inc.score if inc is not None else None

        # Challengers need enough trades to be taken seriously; the incumbent
        # is exempt (it is already live and risk-managed).
        challengers = [c for c in scored if c.name != incumbent and c.trades >= min_trades]
        best = max(challengers, key=lambda c: c.score) if challengers else None

        chosen, switched, reason = incumbent, False, "sem desafiante elegível"
        if best is not None:
            if inc_score is None or best.score > inc_score + margin:
                chosen, switched = best.name, True
                inc_txt = f"{inc_score}%" if inc_score is not None else "n/a"
                reason = (
                    f"{best.name} score {best.score}% supera {incumbent} "
                    f"({inc_txt}) + margem {margin}pp com {best.trades} trades"
                )
            else:
                reason = (
                    f"{best.name} score {best.score}% não supera incumbente "
                    f"{incumbent} ({inc_score}%) + margem {margin}pp — mantenho"
                )

        if switched:
            self._selection[sym] = chosen

        entry = ReviewEntry(
            symbol=sym,
            chosen=chosen,
            previous=incumbent,
            switched=switched,
            reason=reason,
            ts=_now_iso(),
            candidates=sorted(scored, key=lambda c: c.score, reverse=True),
        )
        self._review_log.appendleft(entry)
        log_fn = logger.info if switched else logger.debug
        log_fn("brain %s: %s (switched=%s) — %s", sym, chosen, switched, reason)
        return entry.to_dict()

    # ------------------------------------------------------------------
    # Visibility
    # ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "enabled": bool(getattr(self.settings, "agent_autonomous", True)),
            "review_minutes": int(getattr(self.settings, "agent_review_minutes", 240)),
            "switch_margin_pct": float(getattr(self.settings, "agent_switch_margin_pct", 1.5)),
            "min_trades": int(getattr(self.settings, "agent_min_trades", 3)),
            "backtest_bars": int(getattr(self.settings, "agent_backtest_bars", 400)),
            "selection": dict(self._selection),
            "last_review": dict(self._last_review_at),
            "reviews": [e.to_dict() for e in list(self._review_log)[:10]],
        }
