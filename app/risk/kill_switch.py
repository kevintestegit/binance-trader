"""Global kill switch — highest priority halt for all trading activity.

When active, :class:`~app.risk.manager.RiskManager` rejects every signal
before any other rule is considered. Works across all modes (paper, testnet, live).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock
from typing import Any


@dataclass
class KillSwitch:
    """Thread-safe process-wide kill switch.

    Priority: **maximum**. While active, no paper order may be approved.

    Methods
    -------
    activate:
        Engage the switch with a reason.
    reset:
        Disengage only when ``confirm=True`` (safety against accidental reset).
    is_active:
        Property — whether trading is halted.
    status:
        Snapshot dict suitable for APIs and logs.
    """

    _active: bool = False
    reason: str = ""
    activated_at: datetime | None = None
    _lock: Lock = field(default_factory=Lock, repr=False)

    def activate(self, reason: str = "Manual kill switch") -> None:
        """Engage the kill switch (idempotent)."""
        with self._lock:
            self._active = True
            self.reason = reason
            self.activated_at = datetime.now(UTC)

    def reset(self, confirm: bool = True) -> bool:
        """Reset the kill switch.

        Parameters
        ----------
        confirm:
            Must be ``True`` to actually reset. If ``False``, the call is a
            no-op and returns ``False`` (prevents accidental re-enable).

        Returns
        -------
        bool
            ``True`` if the switch was reset, ``False`` otherwise.
        """
        if not confirm:
            return False
        with self._lock:
            self._active = False
            self.reason = ""
            self.activated_at = None
            return True

    @property
    def is_active(self) -> bool:
        """Whether the kill switch is currently engaged."""
        with self._lock:
            return self._active

    def status(self) -> dict[str, Any]:
        """Return a serializable status snapshot."""
        with self._lock:
            return {
                "active": self._active,
                "engaged": self._active,  # alias for older dashboard code
                "reason": self.reason or None,
                "activated_at": (
                    self.activated_at.isoformat() if self.activated_at else None
                ),
                "engaged_at": (
                    self.activated_at.isoformat() if self.activated_at else None
                ),
                "priority": "maximum",
            }

    # ------------------------------------------------------------------
    # Compatibility aliases (Phase 1 scaffolding)
    # ------------------------------------------------------------------
    def engage(self, reason: str = "Manual kill switch") -> None:
        """Alias for :meth:`activate`."""
        self.activate(reason)

    def is_engaged(self) -> bool:
        """Alias for :attr:`is_active`."""
        return self.is_active


_global_kill_switch = KillSwitch()


def get_kill_switch() -> KillSwitch:
    """Return the process-wide kill switch singleton."""
    return _global_kill_switch
