"""Risk domain models — decisions and limit snapshots.

``RiskDecision`` is the only approval artifact that may precede an order
in any execution mode (paper, testnet, live).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """Outcome of a pre-trade risk evaluation.

    When ``approved`` is False, ``quantity`` is always ``Decimal("0")``.

    Attributes
    ----------
    approved:
        Whether the trade may proceed to the broker.
    quantity:
        Sized base-asset quantity (Decimal). Zero when rejected.
    stop_loss_price:
        Absolute stop price for a new long (None when not applicable).
    take_profit_price:
        Absolute take-profit price for a new long (None when not applicable).
    reason:
        Human-readable explanation of approval or rejection.
    rule_violated:
        Machine-readable rule id when rejected (e.g. ``kill_switch``), else None.
    """

    approved: bool
    quantity: Decimal
    stop_loss_price: Decimal | None
    take_profit_price: Decimal | None
    reason: str
    rule_violated: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.quantity, Decimal):
            if isinstance(self.quantity, float):
                raise TypeError("RiskDecision.quantity must not be float")
            object.__setattr__(self, "quantity", Decimal(str(self.quantity)))
        if not self.approved and self.quantity != Decimal("0"):
            object.__setattr__(self, "quantity", Decimal("0"))

    @classmethod
    def reject(cls, reason: str, rule_violated: str) -> RiskDecision:
        """Factory for a rejected decision with zero quantity."""
        return cls(
            approved=False,
            quantity=Decimal("0"),
            stop_loss_price=None,
            take_profit_price=None,
            reason=reason,
            rule_violated=rule_violated,
        )

    @classmethod
    def approve(
        cls,
        quantity: Decimal,
        stop_loss_price: Decimal | None,
        take_profit_price: Decimal | None,
        reason: str = "Risk checks passed",
    ) -> RiskDecision:
        """Factory for an approved decision."""
        if quantity <= 0:
            raise ValueError("Approved quantity must be positive")
        return cls(
            approved=True,
            quantity=quantity,
            stop_loss_price=stop_loss_price,
            take_profit_price=take_profit_price,
            reason=reason,
            rule_violated=None,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "quantity": str(self.quantity),
            "stop_loss_price": (
                str(self.stop_loss_price) if self.stop_loss_price is not None else None
            ),
            "take_profit_price": (
                str(self.take_profit_price) if self.take_profit_price is not None else None
            ),
            "reason": self.reason,
            "rule_violated": self.rule_violated,
        }


# Backward-compatible alias used by earlier scaffolding / external docs
RiskCheckResult = RiskDecision
