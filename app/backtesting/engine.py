"""Event-driven backtest engine (long-only Spot paper simulation).

Anti look-ahead bias
-------------------
A signal generated on candle **N** (using only data up to N) is executed at the
**open** of candle **N+1**, never at the close of N.

Deterministic: pure Decimal arithmetic, no network, no wall-clock randomness.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Sequence
from uuid import uuid4

from app.backtesting.metrics import buy_hold_return_pct, compute_metrics
from app.config.settings import Settings, get_settings
from app.domain.candles import Candle
from app.domain.orders import OrderSide
from app.domain.positions import Position, PositionSide, PositionStatus
from app.domain.signals import Signal, SignalAction
from app.risk.kill_switch import KillSwitch
from app.risk.manager import RiskManager
from app.strategies.base import Strategy

_Q = Decimal("0.00000001")
_ZERO = Decimal("0")


def _q(value: Decimal) -> Decimal:
    return value.quantize(_Q, rounding=ROUND_HALF_UP)


def _q_down(value: Decimal) -> Decimal:
    return value.quantize(_Q, rounding=ROUND_DOWN)


@dataclass
class BacktestTrade:
    """Closed round-trip (or forced end-of-data exit)."""

    symbol: str
    side: str
    entry_price: Decimal
    exit_price: Decimal
    quantity: Decimal
    pnl: Decimal
    fees: Decimal
    slippage_cost: Decimal
    entry_time: str
    exit_time: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "entry_price": str(self.entry_price),
            "exit_price": str(self.exit_price),
            "quantity": str(self.quantity),
            "pnl": str(self.pnl),
            "fees": str(self.fees),
            "slippage_cost": str(self.slippage_cost),
            "entry_time": self.entry_time,
            "exit_time": self.exit_time,
            "reason": self.reason,
        }


@dataclass
class BacktestResult:
    """Full backtest output with metrics and optional export paths."""

    run_id: str
    symbol: str
    strategy: str
    initial_capital: Decimal
    final_equity: Decimal
    metrics: dict[str, Any]
    trades: list[BacktestTrade] = field(default_factory=list)
    equity_curve: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    operations: list[dict[str, Any]] = field(default_factory=list)
    export_paths: dict[str, str] = field(default_factory=dict)
    disclaimer: str = (
        "Desempenho passado não garante resultados futuros. "
        "Past performance does not guarantee future results."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "symbol": self.symbol,
            "strategy": self.strategy,
            "initial_capital": str(self.initial_capital),
            "final_equity": str(self.final_equity),
            "metrics": self.metrics,
            "trades": [t.to_dict() for t in self.trades],
            "equity_curve": self.equity_curve,
            "params": self.params,
            "operations": self.operations,
            "export_paths": self.export_paths,
            "disclaimer": self.disclaimer,
        }


class BacktestEngine:
    """Long-only paper backtest with RiskManager + fee/slippage model.

    Signal on bar N → fill at open of bar N+1 (no look-ahead).
    """

    def __init__(
        self,
        strategy: Strategy,
        initial_capital: Decimal = Decimal("10000"),
        position_pct: Decimal | None = None,
        stop_loss_pct: Decimal | None = None,
        take_profit_pct: Decimal | None = None,
        fee_rate: Decimal | None = None,
        slippage_percent: Decimal | None = None,
        settings: Settings | None = None,
        risk_manager: RiskManager | None = None,
    ) -> None:
        base = settings or get_settings()
        # Backtest risk: paper trading enabled, ignore candle age
        self.settings = base.model_copy(
            update={
                "trading_enabled": True,
                "real_trading_enabled": False,
                "max_candle_age_seconds": 0,
                "max_position_percent": position_pct or base.max_position_percent,
                "stop_loss_percent": stop_loss_pct or base.stop_loss_percent,
                "take_profit_percent": take_profit_pct or base.take_profit_percent,
                "paper_fee_percent": fee_rate or base.paper_fee_percent,
                "paper_slippage_percent": slippage_percent or base.paper_slippage_percent,
            }
        )
        self.strategy = strategy
        self.initial_capital = initial_capital
        self.position_pct = self.settings.max_position_percent
        self.stop_loss_pct = self.settings.stop_loss_percent
        self.take_profit_pct = self.settings.take_profit_percent
        self.fee_rate = self.settings.paper_fee_percent
        self.slippage_percent = self.settings.paper_slippage_percent
        self.risk = risk_manager or RiskManager(
            settings=self.settings,
            kill_switch=KillSwitch(),
        )

    def run(
        self,
        candles: Sequence[Candle],
        *,
        export_dir: Path | str | None = None,
    ) -> BacktestResult:
        ordered = self._validate_and_sort(list(candles))
        cash = self.initial_capital
        position: Position | None = None
        entry_fees = _ZERO
        entry_slip = _ZERO
        trades: list[BacktestTrade] = []
        ops: list[dict[str, Any]] = []
        equity_curve: list[Decimal] = []
        total_fees = _ZERO
        total_slip = _ZERO
        pending: Signal | None = None
        symbol = ordered[0].symbol

        for i, bar in enumerate(ordered):
            # 1) Execute signal scheduled from previous closed bar (at this open)
            if pending is not None:
                cash, position, entry_fees, entry_slip, fee_i, slip_i, op = (
                    self._execute_pending(
                        pending=pending,
                        bar=bar,
                        cash=cash,
                        position=position,
                        entry_fees=entry_fees,
                        entry_slip=entry_slip,
                    )
                )
                total_fees += fee_i
                total_slip += slip_i
                if op:
                    ops.append(op)
                    if op.get("trade"):
                        trades.append(op["trade"])
                        position = None
                        entry_fees = _ZERO
                        entry_slip = _ZERO
                pending = None

            # 2) Intrabar stop / take-profit using high/low (after open fill)
            if position is not None and position.status == PositionStatus.OPEN:
                hit = self._check_stops(position, bar)
                if hit is not None:
                    exit_px, reason = hit
                    cash, trade, fee_i, slip_i = self._close_position(
                        cash=cash,
                        position=position,
                        exit_ref=exit_px,
                        bar=bar,
                        reason=reason,
                        entry_fees=entry_fees,
                        entry_slip=entry_slip,
                        is_buy_side_exit=False,
                    )
                    trades.append(trade)
                    ops.append(
                        {
                            "bar": bar.open_time.isoformat(),
                            "event": "exit",
                            "reason": reason,
                            "trade": trade,
                        }
                    )
                    total_fees += fee_i
                    total_slip += slip_i
                    position = None
                    entry_fees = _ZERO
                    entry_slip = _ZERO

            # 3) Mark equity at close
            mark = bar.close
            eq = cash
            if position is not None and position.status == PositionStatus.OPEN:
                eq += _q(position.quantity * mark)
            equity_curve.append(eq)

            # 4) Generate signal on this bar only — schedule for next open
            window = ordered[: i + 1]
            if len(window) >= self.strategy.min_bars:
                signal = self.strategy.generate(window)
                if signal is not None and signal.action in (
                    SignalAction.BUY,
                    SignalAction.SELL,
                ):
                    # Only schedule if actionable vs current position state
                    if signal.action == SignalAction.BUY and position is None:
                        pending = signal
                    elif (
                        signal.action == SignalAction.SELL
                        and position is not None
                        and position.status == PositionStatus.OPEN
                    ):
                        pending = signal

        # Force close at end of data
        if position is not None and position.status == PositionStatus.OPEN:
            last = ordered[-1]
            cash, trade, fee_i, slip_i = self._close_position(
                cash=cash,
                position=position,
                exit_ref=last.close,
                bar=last,
                reason="end_of_data",
                entry_fees=entry_fees,
                entry_slip=entry_slip,
                is_buy_side_exit=False,
            )
            trades.append(trade)
            ops.append(
                {
                    "bar": last.open_time.isoformat(),
                    "event": "exit",
                    "reason": "end_of_data",
                    "trade": trade,
                }
            )
            total_fees += fee_i
            total_slip += slip_i
            equity_curve[-1] = cash

        final = equity_curve[-1] if equity_curve else cash
        bh = buy_hold_return_pct(ordered[0].close, ordered[-1].close)
        metrics = compute_metrics(
            equity_curve,
            [t.pnl for t in trades],
            self.initial_capital,
            final_equity=final,
            buy_hold_return_pct=bh,
            total_fees=total_fees,
            total_slippage_cost=total_slip,
        )

        result = BacktestResult(
            run_id=str(uuid4()),
            symbol=symbol,
            strategy=self.strategy.name,
            initial_capital=self.initial_capital,
            final_equity=final,
            metrics=metrics,
            trades=trades,
            equity_curve=[str(e) for e in equity_curve],
            params={
                **self.strategy.params(),
                "position_pct": str(self.position_pct),
                "stop_loss_pct": str(self.stop_loss_pct),
                "take_profit_pct": str(self.take_profit_pct),
                "fee_rate": str(self.fee_rate),
                "slippage_percent": str(self.slippage_percent),
                "bars": len(ordered),
                "execution": "signal_on_N_fill_open_N_plus_1",
                "look_ahead_bias": False,
            },
            operations=[
                {
                    k: (v.to_dict() if isinstance(v, BacktestTrade) else v)
                    for k, v in op.items()
                }
                for op in ops
            ],
        )

        if export_dir is not None:
            result.export_paths = self.export_results(result, Path(export_dir))

        return result

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_and_sort(candles: list[Candle]) -> list[Candle]:
        if not candles:
            raise ValueError("No candles provided for backtest")
        # Sort oldest → newest
        ordered = sorted(candles, key=lambda c: c.open_time)
        seen: set[tuple[str, str, datetime]] = set()
        cleaned: list[Candle] = []
        prev_time: datetime | None = None
        for c in ordered:
            key = (c.symbol, c.interval.value, c.open_time)
            if key in seen:
                raise ValueError(
                    f"Duplicate candle: {c.symbol} {c.interval.value} @ {c.open_time}"
                )
            seen.add(key)
            if prev_time is not None and c.open_time < prev_time:
                raise ValueError("Candles out of chronological order after sort")
            if prev_time is not None and c.open_time == prev_time:
                raise ValueError(f"Duplicate open_time {c.open_time}")
            prev_time = c.open_time
            cleaned.append(c)
        symbols = {c.symbol for c in cleaned}
        if len(symbols) != 1:
            raise ValueError(f"Backtest requires a single symbol, got {symbols}")
        return cleaned

    # ------------------------------------------------------------------
    # Execution helpers (PaperBroker-compatible model)
    # ------------------------------------------------------------------

    def _slippage_rate(self) -> Decimal:
        raw = self.slippage_percent
        if raw < Decimal("0.01"):
            return raw
        return raw / Decimal("100")

    def _apply_slippage(self, price: Decimal, side: OrderSide) -> Decimal:
        rate = self._slippage_rate()
        if side == OrderSide.BUY:
            return _q(price * (Decimal("1") + rate))
        return _q(price * (Decimal("1") - rate))

    def _execute_pending(
        self,
        *,
        pending: Signal,
        bar: Candle,
        cash: Decimal,
        position: Position | None,
        entry_fees: Decimal,
        entry_slip: Decimal,
    ) -> tuple[
        Decimal,
        Position | None,
        Decimal,
        Decimal,
        Decimal,
        Decimal,
        dict[str, Any] | None,
    ]:
        open_positions = (
            [position]
            if position is not None and position.status == PositionStatus.OPEN
            else []
        )
        equity = cash
        if position is not None and position.status == PositionStatus.OPEN:
            equity += _q(position.quantity * bar.open)

        # Risk evaluates with reference candle = previous logic uses bar as closed context
        # For backtest we pass current bar (open of N+1) with is_closed True for sizing price
        decision = self.risk.evaluate(
            pending,
            candle=bar,
            equity=equity,
            quote_balance=cash,
            open_positions=open_positions,
            daily_pnl=_ZERO,
            orders_last_hour=0,
            now=bar.open_time,
        )
        if not decision.approved or decision.quantity <= 0:
            return (
                cash,
                position,
                entry_fees,
                entry_slip,
                _ZERO,
                _ZERO,
                {
                    "bar": bar.open_time.isoformat(),
                    "event": "risk_reject",
                    "reason": decision.reason,
                    "rule": decision.rule_violated,
                },
            )

        if pending.action == SignalAction.BUY and position is None:
            ref = bar.open
            fill = self._apply_slippage(ref, OrderSide.BUY)
            slip_cost = _q((fill - ref) * decision.quantity)
            notional = _q(decision.quantity * fill)
            fee = _q(notional * self.fee_rate)
            total = notional + fee
            if total > cash:
                return cash, position, entry_fees, entry_slip, _ZERO, _ZERO, {
                    "bar": bar.open_time.isoformat(),
                    "event": "skip_insufficient_cash",
                }
            cash = _q(cash - total)
            stop = decision.stop_loss_price or _q(
                fill * (Decimal("1") - self.stop_loss_pct)
            )
            take = decision.take_profit_price or _q(
                fill * (Decimal("1") + self.take_profit_pct)
            )
            position = Position(
                symbol=bar.symbol,
                quantity=decision.quantity,
                entry_price=fill,
                side=PositionSide.LONG,
                stop_loss=stop,
                take_profit=take,
                opened_at=bar.open_time,
            )
            return (
                cash,
                position,
                fee,
                slip_cost,
                fee,
                slip_cost,
                {
                    "bar": bar.open_time.isoformat(),
                    "event": "entry",
                    "fill": str(fill),
                    "qty": str(decision.quantity),
                    "fee": str(fee),
                    "slippage_cost": str(slip_cost),
                },
            )

        if (
            pending.action == SignalAction.SELL
            and position is not None
            and position.status == PositionStatus.OPEN
        ):
            cash, trade, fee_i, slip_i = self._close_position(
                cash=cash,
                position=position,
                exit_ref=bar.open,
                bar=bar,
                reason="signal_sell",
                entry_fees=entry_fees,
                entry_slip=entry_slip,
                is_buy_side_exit=False,
            )
            return (
                cash,
                None,
                _ZERO,
                _ZERO,
                fee_i,
                slip_i,
                {
                    "bar": bar.open_time.isoformat(),
                    "event": "exit",
                    "reason": "signal_sell",
                    "trade": trade,
                },
            )

        return cash, position, entry_fees, entry_slip, _ZERO, _ZERO, None

    def _check_stops(
        self, position: Position, bar: Candle
    ) -> tuple[Decimal, str] | None:
        if position.stop_loss is not None and bar.low <= position.stop_loss:
            return position.stop_loss, "stop_loss"
        if position.take_profit is not None and bar.high >= position.take_profit:
            return position.take_profit, "take_profit"
        return None

    def _close_position(
        self,
        *,
        cash: Decimal,
        position: Position,
        exit_ref: Decimal,
        bar: Candle,
        reason: str,
        entry_fees: Decimal,
        entry_slip: Decimal,
        is_buy_side_exit: bool,
    ) -> tuple[Decimal, BacktestTrade, Decimal, Decimal]:
        fill = self._apply_slippage(exit_ref, OrderSide.SELL)
        slip_cost = _q((exit_ref - fill) * position.quantity)  # adverse for sell
        notional = _q(position.quantity * fill)
        fee = _q(notional * self.fee_rate)
        proceeds = _q(notional - fee)
        cost_basis = _q(position.quantity * position.entry_price)
        pnl = _q(proceeds - cost_basis - entry_fees)
        cash = _q(cash + proceeds)
        trade = BacktestTrade(
            symbol=bar.symbol,
            side="LONG",
            entry_price=position.entry_price,
            exit_price=fill,
            quantity=position.quantity,
            pnl=pnl,
            fees=_q(fee + entry_fees),
            slippage_cost=_q(slip_cost + entry_slip),
            entry_time=position.opened_at.isoformat(),
            exit_time=bar.open_time.isoformat(),
            reason=reason,
        )
        position.close(fill)
        position.realized_pnl = pnl
        return cash, trade, fee, slip_cost

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    @staticmethod
    def export_results(result: BacktestResult, output_dir: Path) -> dict[str, str]:
        """Write JSON + CSV under ``output_dir`` with timestamped filenames."""
        output_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        base = f"backtest_{result.symbol}_{result.strategy}_{ts}"
        json_path = output_dir / f"{base}.json"
        csv_path = output_dir / f"{base}_trades.csv"

        payload = result.to_dict()
        # Cap equity curve in file if huge
        if len(payload["equity_curve"]) > 2000:
            step = max(len(payload["equity_curve"]) // 2000, 1)
            payload["equity_curve"] = payload["equity_curve"][::step]

        json_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=[
                    "symbol",
                    "side",
                    "entry_price",
                    "exit_price",
                    "quantity",
                    "pnl",
                    "fees",
                    "slippage_cost",
                    "entry_time",
                    "exit_time",
                    "reason",
                ],
            )
            writer.writeheader()
            for t in result.trades:
                writer.writerow(t.to_dict())

        # Metrics summary sidecar
        metrics_path = output_dir / f"{base}_metrics.json"
        metrics_path.write_text(
            json.dumps(
                {
                    "metrics": result.metrics,
                    "disclaimer": result.disclaimer,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        return {
            "json": str(json_path),
            "csv": str(csv_path),
            "metrics": str(metrics_path),
        }
