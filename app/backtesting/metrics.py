"""Backtest performance metrics — Decimal only on financial values."""

from __future__ import annotations

from decimal import Decimal
from typing import Any


def compute_metrics(
    equity_curve: list[Decimal],
    trade_pnls: list[Decimal],
    initial_capital: Decimal,
    *,
    final_equity: Decimal | None = None,
    buy_hold_return_pct: Decimal | None = None,
    total_fees: Decimal = Decimal("0"),
    total_slippage_cost: Decimal = Decimal("0"),
) -> dict[str, Any]:
    """Compute backtest performance statistics.

    Includes disclaimer field: past performance does not guarantee future results.
    """
    final = final_equity if final_equity is not None else (
        equity_curve[-1] if equity_curve else initial_capital
    )
    net_return = (final - initial_capital).quantize(Decimal("0.00000001"))
    total_return_pct = (
        ((final - initial_capital) / initial_capital * Decimal("100")).quantize(
            Decimal("0.01")
        )
        if initial_capital
        else Decimal("0")
    )

    wins = [p for p in trade_pnls if p > 0]
    losses = [p for p in trade_pnls if p < 0]
    n = len(trade_pnls)
    win_rate = (
        (Decimal(len(wins)) / Decimal(n) * Decimal("100")).quantize(Decimal("0.01"))
        if n
        else Decimal("0")
    )

    gross_profit = sum(wins, Decimal("0"))
    gross_loss = abs(sum(losses, Decimal("0")))
    profit_factor = (
        (gross_profit / gross_loss).quantize(Decimal("0.01"))
        if gross_loss > 0
        else (Decimal("999") if gross_profit > 0 else Decimal("0"))
    )

    max_dd = _max_drawdown_pct(equity_curve) if equity_curve else Decimal("0")
    avg_pnl = (
        (sum(trade_pnls, Decimal("0")) / Decimal(n)).quantize(Decimal("0.00000001"))
        if n
        else Decimal("0")
    )

    return {
        "initial_capital": str(initial_capital),
        "final_equity": str(final),
        "net_return": str(net_return),
        "total_return_pct": str(total_return_pct),
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": str(win_rate),
        "profit_factor": str(profit_factor),
        "max_drawdown_pct": str(max_dd),
        "avg_trade_pnl": str(avg_pnl),
        "gross_profit": str(gross_profit),
        "gross_loss": str(gross_loss),
        "total_fees": str(total_fees),
        "total_slippage_cost": str(total_slippage_cost),
        "buy_hold_return_pct": (
            str(buy_hold_return_pct) if buy_hold_return_pct is not None else None
        ),
        "disclaimer": (
            "Desempenho passado não garante resultados futuros. "
            "Past performance does not guarantee future results. "
            "Backtest simulation — not indicative of live trading results."
        ),
    }


def buy_hold_return_pct(
    first_close: Decimal,
    last_close: Decimal,
) -> Decimal:
    """Simple buy-and-hold return between first and last close."""
    if first_close <= 0:
        return Decimal("0")
    return ((last_close - first_close) / first_close * Decimal("100")).quantize(
        Decimal("0.01")
    )


def _max_drawdown_pct(equity_curve: list[Decimal]) -> Decimal:
    peak = equity_curve[0]
    max_dd = Decimal("0")
    for eq in equity_curve:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = ((peak - eq) / peak * Decimal("100")).quantize(Decimal("0.01"))
            if dd > max_dd:
                max_dd = dd
    return max_dd
