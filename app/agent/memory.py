"""Persistent live-performance memory for the autonomous agent.

Tracks realized outcomes per (symbol, strategy) so the brain can blend
backtest evidence with what actually happened in live/paper trading.
Survives restarts via a small JSON file under ``data/``.

Money values are stored as Decimal strings (never float).
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config.logging import get_logger

logger = get_logger(__name__)

_ZERO = Decimal("0")


@dataclass
class StrategyStat:
    """Aggregated live outcome for one (symbol, strategy) pair."""

    trades: int = 0
    wins: int = 0
    realized_pnl: str = "0"
    last_outcome_at: str | None = None
    last_pnl: str | None = None

    @property
    def realized_pnl_d(self) -> Decimal:
        return Decimal(self.realized_pnl)

    def record(self, pnl: Decimal) -> None:
        self.trades += 1
        if pnl > 0:
            self.wins += 1
        self.realized_pnl = str(self.realized_pnl_d + pnl)
        self.last_pnl = str(pnl)
        self.last_outcome_at = datetime.now(UTC).isoformat()

    def to_dict(self) -> dict[str, Any]:
        return {
            "trades": self.trades,
            "wins": self.wins,
            "losses": self.trades - self.wins,
            "win_rate_pct": round(100.0 * self.wins / self.trades, 1) if self.trades else None,
            "realized_pnl": self.realized_pnl,
            "last_pnl": self.last_pnl,
            "last_outcome_at": self.last_outcome_at,
        }


@dataclass
class AgentMemoryData:
    """Root document persisted to disk."""

    stats: dict[str, StrategyStat] = field(default_factory=dict)
    symbol_strategy: dict[str, str] = field(default_factory=dict)
    updated_at: str | None = None


class PerformanceMemory:
    """File-backed per-(symbol, strategy) outcome store.

    The agent loop runs on a single asyncio loop; a lock still guards file
    writes against concurrent API-triggered reads on other threads.
    """

    def __init__(self, path: str | Path = "data/agent_memory.json") -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._data = AgentMemoryData()
        self._load()

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            stats_raw = raw.get("stats") or {}
            self._data.stats = {
                str(k): StrategyStat(**{f: v for f, v in s.items()})
                for k, s in stats_raw.items()
            }
            self._data.symbol_strategy = {str(k): str(v) for k, v in (raw.get("symbol_strategy") or {}).items()}
            self._data.updated_at = raw.get("updated_at")
        except Exception as exc:
            logger.warning("agent memory load failed (%s) — starting empty", exc)
            self._data = AgentMemoryData()

    def _save(self) -> None:
        self._data.updated_at = datetime.now(UTC).isoformat()
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "stats": {k: asdict(v) for k, v in self._data.stats.items()},
                "symbol_strategy": self._data.symbol_strategy,
                "updated_at": self._data.updated_at,
            }
            self._path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.warning("agent memory save failed: %s", exc)

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------

    @staticmethod
    def _key(symbol: str, strategy: str) -> str:
        return f"{symbol.upper()}|{strategy}"

    def record_outcome(self, symbol: str, strategy: str, pnl: Decimal) -> None:
        """Record one closed round-trip outcome and persist."""
        if not strategy or strategy == "unknown":
            return
        with self._lock:
            key = self._key(symbol, strategy)
            stat = self._data.stats.get(key)
            if stat is None:
                stat = StrategyStat()
                self._data.stats[key] = stat
            stat.record(pnl)
            self._data.symbol_strategy[symbol.upper()] = strategy
            self._save()

    def note_symbol_strategy(self, symbol: str, strategy: str) -> None:
        """Remember which strategy opened the current position on a symbol."""
        if not strategy:
            return
        with self._lock:
            self._data.symbol_strategy[symbol.upper()] = strategy
            self._save()

    def strategy_for_symbol(self, symbol: str) -> str | None:
        return self._data.symbol_strategy.get(symbol.upper())

    def stats(self, symbol: str, strategy: str) -> StrategyStat | None:
        return self._data.stats.get(self._key(symbol, strategy))

    def live_edge_pct(
        self,
        symbol: str,
        strategy: str,
        *,
        capital: Decimal,
        clamp_pct: Decimal = Decimal("10"),
    ) -> Decimal:
        """Live realized PnL for (symbol, strategy) as % of capital, clamped.

        Positive → the strategy is actually working live (small bonus);
        negative → it is bleeding (penalty). Clamped so one lucky/unlucky
        trade cannot dominate backtest evidence.
        """
        stat = self.stats(symbol, strategy)
        if stat is None or stat.trades == 0 or capital <= 0:
            return _ZERO
        pct = (stat.realized_pnl_d / capital) * Decimal("100")
        if pct > clamp_pct:
            return clamp_pct
        if pct < -clamp_pct:
            return -clamp_pct
        return pct

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self._path),
            "updated_at": self._data.updated_at,
            "symbol_strategy": dict(self._data.symbol_strategy),
            "stats": {k: v.to_dict() for k, v in self._data.stats.items()},
        }
