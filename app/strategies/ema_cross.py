"""EMA crossover strategy with optional quality confirmations.

No I/O, no broker, no risk, no settings access. Uses only the candles passed in.
Confirmations reduce false crosses (trend + RSI + EMA separation + volume).
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from app.domain.candles import Candle
from app.domain.signals import Signal, SignalAction, SignalStrength
from app.market.indicators import ema_series, rsi_series, sma
from app.strategies.base import Strategy


class EmaCrossStrategy(Strategy):
    """EMA fast/slow crossover on **closed** candles, with quality filters.

    Core rules
    ----------
    - **BUY** when EMA_fast crosses above EMA_slow
    - **SELL** when EMA_fast crosses below EMA_slow
    - otherwise **HOLD**

    When ``use_confirmations=True`` (default), a cross only becomes actionable if:
    1. **Trend** — BUY only if close ≥ EMA(trend); SELL only if close ≤ EMA(trend)
    2. **RSI** — BUY only if RSI ≤ buy_max (not overbought); SELL only if RSI ≥ sell_min
    3. **Separation** — |EMA_fast - EMA_slow| / price ≥ min_sep_percent (avoids micro-noise)
    4. **Volume** — last volume ≥ volume_ma * volume_factor (participation)
    5. **Body** — candle body not doji-like (directional conviction)

    Failed filters convert the cross into **HOLD** with an explicit reason
    (transparency) instead of a weak trade.
    """

    def __init__(
        self,
        fast_period: int = 9,
        slow_period: int = 21,
        *,
        trend_period: int = 50,
        rsi_period: int = 14,
        rsi_buy_max: Decimal | str | int = Decimal("68"),
        rsi_sell_min: Decimal | str | int = Decimal("32"),
        min_sep_percent: Decimal | str = Decimal("0.0004"),
        volume_ma_period: int = 20,
        volume_factor: Decimal | str = Decimal("0.60"),
        use_confirmations: bool = True,
    ) -> None:
        if fast_period < 1 or slow_period < 1:
            raise ValueError("EMA periods must be >= 1")
        if fast_period >= slow_period:
            raise ValueError("fast_period must be < slow_period")
        if trend_period < slow_period:
            # Trend should be slower than signal EMAs
            trend_period = max(trend_period, slow_period + 5)
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.trend_period = trend_period
        self.rsi_period = rsi_period
        self.rsi_buy_max = Decimal(str(rsi_buy_max))
        self.rsi_sell_min = Decimal(str(rsi_sell_min))
        self.min_sep_percent = Decimal(str(min_sep_percent))
        self.volume_ma_period = volume_ma_period
        self.volume_factor = Decimal(str(volume_factor))
        self.use_confirmations = use_confirmations

    @property
    def name(self) -> str:
        return f"ema_cross_{self.fast_period}_{self.slow_period}"

    @property
    def min_bars(self) -> int:
        base = self.slow_period + 1
        if not self.use_confirmations:
            return base
        return max(
            base,
            self.trend_period + 1,
            self.rsi_period + 2,
            self.volume_ma_period + 1,
        )

    def params(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "fast_period": self.fast_period,
            "slow_period": self.slow_period,
            "trend_period": self.trend_period,
            "rsi_period": self.rsi_period,
            "rsi_buy_max": str(self.rsi_buy_max),
            "rsi_sell_min": str(self.rsi_sell_min),
            "min_sep_percent": str(self.min_sep_percent),
            "volume_ma_period": self.volume_ma_period,
            "volume_factor": str(self.volume_factor),
            "use_confirmations": self.use_confirmations,
        }

    def generate(self, candles: Sequence[Candle]) -> Signal | None:
        """Return a signal or ``None`` if data is insufficient.

        Unclosed candles are ignored. Input list is not mutated.
        """
        closed = [c for c in candles if c.is_closed]
        if len(closed) < self.min_bars:
            return None

        fast = ema_series(closed, self.fast_period)
        slow = ema_series(closed, self.slow_period)

        prev_fast, prev_slow = fast[-2], slow[-2]
        curr_fast, curr_slow = fast[-1], slow[-1]
        if prev_fast is None or prev_slow is None or curr_fast is None or curr_slow is None:
            return None

        last = closed[-1]
        price = last.close
        if price <= 0:
            return None

        sep_pct = abs(curr_fast - curr_slow) / price
        meta: dict[str, Any] = {
            "ema_fast": str(curr_fast),
            "ema_slow": str(curr_slow),
            "prev_ema_fast": str(prev_fast),
            "prev_ema_slow": str(prev_slow),
            "sep_pct": str(sep_pct),
            "closed_bars": len(closed),
            "confirmations": self.use_confirmations,
            "bar_open_time": last.open_time.isoformat(),
        }

        bullish_cross = prev_fast <= prev_slow and curr_fast > curr_slow
        bearish_cross = prev_fast >= prev_slow and curr_fast < curr_slow

        if not bullish_cross and not bearish_cross:
            if curr_fast > curr_slow:
                reason = "Uptrend — sem novo cruzamento (aguardando setup)"
                bias = "bull"
            else:
                reason = "Downtrend — sem novo cruzamento (aguardando setup)"
                bias = "bear"
            meta["bias"] = bias
            return Signal(
                symbol=last.symbol,
                action=SignalAction.HOLD,
                strength=SignalStrength.WEAK,
                price=price,
                strategy=self.name,
                reason=reason,
                metadata=meta,
            )

        action = SignalAction.BUY if bullish_cross else SignalAction.SELL
        cross_label = (
            f"EMA{self.fast_period} cruzou acima EMA{self.slow_period}"
            if bullish_cross
            else f"EMA{self.fast_period} cruzou abaixo EMA{self.slow_period}"
        )

        if not self.use_confirmations:
            return Signal(
                symbol=last.symbol,
                action=action,
                strength=SignalStrength.MODERATE,
                price=price,
                strategy=self.name,
                reason=cross_label,
                metadata=meta,
            )

        # --- Quality confirmations ---
        fails: list[str] = []
        score = 0  # out of filters passed

        trend = ema_series(closed, self.trend_period)
        trend_now = trend[-1]
        meta["ema_trend"] = str(trend_now) if trend_now is not None else None
        if trend_now is None:
            fails.append("trend_warmup")
        elif bullish_cross and price < trend_now:
            fails.append(f"contra_tendencia (preço < EMA{self.trend_period})")
        elif bearish_cross and price > trend_now:
            fails.append(f"contra_tendencia (preço > EMA{self.trend_period})")
        else:
            score += 1

        rsi_vals = rsi_series(closed, self.rsi_period)
        rsi_now = rsi_vals[-1]
        meta["rsi"] = str(rsi_now) if rsi_now is not None else None
        if rsi_now is None:
            fails.append("rsi_warmup")
        elif bullish_cross and rsi_now > self.rsi_buy_max:
            fails.append(f"RSI overbought ({rsi_now} > {self.rsi_buy_max})")
        elif bearish_cross and rsi_now < self.rsi_sell_min:
            fails.append(f"RSI oversold ({rsi_now} < {self.rsi_sell_min})")
        else:
            score += 1
            # Extra score for healthy RSI zone
            if bullish_cross and Decimal("40") <= rsi_now <= Decimal("60"):
                score += 1
            if bearish_cross and Decimal("40") <= rsi_now <= Decimal("60"):
                score += 1

        if sep_pct < self.min_sep_percent:
            fails.append(f"cruzamento fraco (sep={sep_pct:.6f} < {self.min_sep_percent})")
        else:
            score += 1

        volumes = [c.volume for c in closed]
        vol_ma = sma(volumes, self.volume_ma_period)
        vol_avg = vol_ma[-1]
        meta["volume"] = str(last.volume)
        meta["volume_ma"] = str(vol_avg) if vol_avg is not None else None
        if vol_avg is None or vol_avg <= 0:
            fails.append("volume_warmup")
        elif last.volume < vol_avg * self.volume_factor:
            fails.append(f"volume baixo ({last.volume} < {vol_avg * self.volume_factor})")
        else:
            score += 1

        # Candle body conviction (avoid pure dojis on the signal bar)
        rng = last.high - last.low
        body = abs(last.close - last.open)
        body_ratio = (body / rng) if rng > 0 else Decimal("0")
        meta["body_ratio"] = str(body_ratio)
        if rng > 0 and body_ratio < Decimal("0.15"):
            fails.append("candle doji (sem convicção)")
        else:
            # Directional body agrees with cross
            if (bullish_cross and last.close >= last.open) or (
                bearish_cross and last.close <= last.open
            ):
                score += 1
            elif bullish_cross and last.close < last.open:
                fails.append("candle vermelho no cross de compra")
            elif bearish_cross and last.close > last.open:
                fails.append("candle verde no cross de venda")

        meta["filter_score"] = score
        meta["filter_fails"] = fails

        if fails:
            return Signal(
                symbol=last.symbol,
                action=SignalAction.HOLD,
                strength=SignalStrength.WEAK,
                price=price,
                strategy=self.name,
                reason=f"{cross_label} — bloqueado: {'; '.join(fails)}",
                metadata=meta,
            )

        # Strength from filter score
        # score: 0-6 (trend + rsi + sep + vol + body + body_direction)
        if score >= 5:
            strength = SignalStrength.STRONG
        elif score >= 3:
            strength = SignalStrength.MODERATE
        elif score >= 2:
            strength = SignalStrength.WEAK
        else:
            # score 0-1: too few filters pass, treat as no actionable signal
            return Signal(
                symbol=last.symbol,
                action=SignalAction.HOLD,
                strength=SignalStrength.WEAK,
                price=price,
                strategy=self.name,
                reason=f"{cross_label} — score muito baixo ({score}/6 filtros)",
                metadata=meta,
            )

        # Fire as BUY/SELL for WEAK/MODERATE/STRONG when a cross happened.
        # The trading loop's min_signal_strength setting controls final filtering.
        strength_label = (
            f" · confirmado (score={score}, RSI={meta.get('rsi')})"
            if strength != SignalStrength.WEAK
            else f" · fraco (score={score}, RSI={meta.get('rsi')})"
        )
        return Signal(
            symbol=last.symbol,
            action=action,
            strength=strength,
            price=price,
            strategy=self.name,
            reason=f"{cross_label}{strength_label}",
            metadata=meta,
        )
