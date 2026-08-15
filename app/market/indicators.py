"""Technical indicators using **only** :class:`~decimal.Decimal`.

No NumPy/Pandas on the financial path. Lists passed in are never mutated.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from app.domain.candles import Candle

# Consistent 8 decimal places for indicator values
_QUANT = Decimal("0.00000001")


def _q(value: Decimal) -> Decimal:
    return value.quantize(_QUANT, rounding=ROUND_HALF_UP)


def ema(prices: Sequence[Decimal], period: int) -> list[Decimal | None]:
    """Compute EMA of a price series (classic seed = SMA of first ``period`` bars).

    Formula
    -------
    multiplier = 2 / (period + 1)

    EMA_t = (price_t - EMA_{t-1}) * multiplier + EMA_{t-1}

    While fewer than ``period`` prices are available, the corresponding output
    is ``None``. The input sequence is not modified.

    Parameters
    ----------
    prices:
        Sequence of Decimal prices (oldest → newest).
    period:
        EMA length (must be >= 1).

    Returns
    -------
    list[Decimal | None]
        Same length as ``prices``.
    """
    if period < 1:
        raise ValueError("EMA period must be >= 1")

    n = len(prices)
    if n == 0:
        return []

    # Defensive copy of values as Decimal (reject float)
    series: list[Decimal] = []
    for i, p in enumerate(prices):
        if isinstance(p, float):
            raise TypeError(f"prices[{i}] is float; use Decimal")
        if not isinstance(p, Decimal):
            series.append(Decimal(str(p)))
        else:
            series.append(p)

    out: list[Decimal | None] = [None] * n
    if n < period:
        return out

    multiplier = Decimal(2) / (Decimal(period) + Decimal(1))
    # Seed: SMA of first `period` prices
    seed = sum(series[:period], Decimal("0")) / Decimal(period)
    out[period - 1] = _q(seed)

    prev = seed
    for i in range(period, n):
        prev = (series[i] - prev) * multiplier + prev
        out[i] = _q(prev)

    return out


def ema_series(candles: Sequence[Candle], period: int) -> list[Decimal | None]:
    """EMA of candle **close** prices (does not mutate ``candles``)."""
    closes = [c.close for c in candles]
    return ema(closes, period)


def sma(prices: Sequence[Decimal], period: int) -> list[Decimal | None]:
    """Simple moving average (Decimal). Input is not mutated."""
    if period < 1:
        raise ValueError("SMA period must be >= 1")
    n = len(prices)
    out: list[Decimal | None] = [None] * n
    if n < period:
        return out
    window = Decimal("0")
    for i, p in enumerate(prices):
        if isinstance(p, float):
            raise TypeError(f"prices[{i}] is float; use Decimal")
        val = p if isinstance(p, Decimal) else Decimal(str(p))
        window += val
        if i >= period:
            old = prices[i - period]
            old_v = old if isinstance(old, Decimal) else Decimal(str(old))
            window -= old_v
        if i >= period - 1:
            out[i] = _q(window / Decimal(period))
    return out


def rsi(prices: Sequence[Decimal], period: int = 14) -> list[Decimal | None]:
    """Wilder RSI (0-100). Seed = average gain/loss of first ``period`` changes."""
    if period < 1:
        raise ValueError("RSI period must be >= 1")
    n = len(prices)
    out: list[Decimal | None] = [None] * n
    if n < period + 1:
        return out

    series: list[Decimal] = []
    for i, p in enumerate(prices):
        if isinstance(p, float):
            raise TypeError(f"prices[{i}] is float; use Decimal")
        series.append(p if isinstance(p, Decimal) else Decimal(str(p)))

    gains = Decimal("0")
    losses = Decimal("0")
    for i in range(1, period + 1):
        delta = series[i] - series[i - 1]
        if delta >= 0:
            gains += delta
        else:
            losses -= delta  # positive magnitude

    avg_gain = gains / Decimal(period)
    avg_loss = losses / Decimal(period)

    def _rsi_from_avgs(ag: Decimal, al: Decimal) -> Decimal:
        if al == 0 and ag == 0:
            return Decimal("50")
        if al == 0:
            return Decimal("100")
        rs = ag / al
        return _q(Decimal("100") - (Decimal("100") / (Decimal("1") + rs)))

    out[period] = _rsi_from_avgs(avg_gain, avg_loss)

    for i in range(period + 1, n):
        delta = series[i] - series[i - 1]
        gain = delta if delta > 0 else Decimal("0")
        loss = -delta if delta < 0 else Decimal("0")
        avg_gain = (avg_gain * (period - 1) + gain) / Decimal(period)
        avg_loss = (avg_loss * (period - 1) + loss) / Decimal(period)
        out[i] = _rsi_from_avgs(avg_gain, avg_loss)

    return out


def rsi_series(candles: Sequence[Candle], period: int = 14) -> list[Decimal | None]:
    """RSI of candle closes."""
    return rsi([c.close for c in candles], period)


def true_range(candles: Sequence[Candle]) -> list[Decimal]:
    """True range per bar (high-low, |high-prev_close|, |low-prev_close|)."""
    out: list[Decimal] = []
    prev_close: Decimal | None = None
    for c in candles:
        hl = c.high - c.low
        if prev_close is None:
            out.append(_q(hl if hl > 0 else Decimal("0")))
        else:
            tr = max(hl, abs(c.high - prev_close), abs(c.low - prev_close))
            out.append(_q(tr))
        prev_close = c.close
    return out


def atr_series(candles: Sequence[Candle], period: int = 14) -> list[Decimal | None]:
    """Wilder ATR. First value at index period-1 is SMA of TR; then Wilder smooth."""
    if period < 1:
        raise ValueError("ATR period must be >= 1")
    n = len(candles)
    out: list[Decimal | None] = [None] * n
    if n < period:
        return out
    trs = true_range(candles)
    seed = sum(trs[:period], Decimal("0")) / Decimal(period)
    out[period - 1] = _q(seed)
    prev = seed
    for i in range(period, n):
        prev = (prev * (period - 1) + trs[i]) / Decimal(period)
        out[i] = _q(prev)
    return out


def atr_percent(candles: Sequence[Candle], period: int = 14) -> Decimal | None:
    """Latest ATR / close (0..). None if warm-up incomplete or price <= 0."""
    closed = [c for c in candles if c.is_closed]
    if len(closed) < period:
        return None
    atrs = atr_series(closed, period)
    last = atrs[-1]
    price = closed[-1].close
    if last is None or price <= 0:
        return None
    return _q(last / price)


def sma_series(candles: Sequence[Candle], period: int) -> list[Decimal | None]:
    """SMA of candle volumes (or closes — pass via volume property)."""
    return sma([c.volume for c in candles], period)


# Backward-compatible alias used by API / older call sites
def compute_ema(candles: Sequence[Candle], period: int) -> list[Decimal | None]:
    """Alias for :func:`ema_series`."""
    return ema_series(candles, period)


def add_ema_columns(
    candles: Sequence[Candle],
    fast: int = 9,
    slow: int = 21,
) -> list[dict[str, str | None]]:
    """Build serializable rows with close + EMA fast/slow (Decimal → str)."""
    fast_vals = ema_series(candles, fast)
    slow_vals = ema_series(candles, slow)
    rows: list[dict[str, str | None]] = []
    for c, ef, es in zip(candles, fast_vals, slow_vals, strict=True):
        rows.append(
            {
                "open_time": c.open_time.isoformat(),
                "close": str(c.close),
                "ema_fast": str(ef) if ef is not None else None,
                "ema_slow": str(es) if es is not None else None,
            }
        )
    return rows
