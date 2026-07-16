"""Trading strategies (pure signal generation only)."""

from app.strategies.base import Strategy
from app.strategies.ema_cross import EmaCrossStrategy

__all__ = ["Strategy", "EmaCrossStrategy"]
