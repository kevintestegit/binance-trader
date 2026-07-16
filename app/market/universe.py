"""Spot USDT universe: top-N by 24h quote volume (public Binance data)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.exchange.binance_rest import BinancePublicClient

# Quote-stable / junk bases we never trade as "edge" pairs
_STABLE_BASES = frozenset(
    {
        "USDT",
        "USDC",
        "BUSD",
        "TUSD",
        "FDUSD",
        "DAI",
        "USDP",
        "USDD",
        "EUR",
        "AEUR",
        "USD1",
        "XUSD",
    }
)


def _is_leveraged_or_junk(symbol: str, base: str) -> bool:
    u = symbol.upper()
    b = base.upper()
    if b in _STABLE_BASES:
        return True
    for tag in ("UP", "DOWN", "BULL", "BEAR"):
        if b.endswith(tag) and len(b) > len(tag):
            return True
    if u.endswith("UPUSDT") or u.endswith("DOWNUSDT"):
        return True
    return False


async def top_usdt_by_volume(
    client: BinancePublicClient,
    *,
    size: int = 20,
    quote: str = "USDT",
) -> list[dict[str, Any]]:
    """Return top ``size`` spot pairs by 24h quote volume for ``quote`` asset.

    Each row: symbol, base, quote, quote_volume_24h, price_change_pct.
    """
    quote_u = quote.upper().strip() or "USDT"
    n = max(3, min(int(size), 50))
    rows = await client.get_ticker_24hr()
    scored: list[dict[str, Any]] = []
    for row in rows:
        sym = str(row.get("symbol") or "").upper()
        if not sym.endswith(quote_u):
            continue
        base = sym[: -len(quote_u)] if sym.endswith(quote_u) else ""
        if not base or _is_leveraged_or_junk(sym, base):
            continue
        try:
            qv = Decimal(str(row.get("quoteVolume") or "0"))
        except Exception:
            continue
        if qv <= 0:
            continue
        try:
            chg = Decimal(str(row.get("priceChangePercent") or "0"))
        except Exception:
            chg = Decimal("0")
        scored.append(
            {
                "symbol": sym,
                "base": base,
                "quote": quote_u,
                "quote_volume_24h": str(qv),
                "price_change_pct": str(chg),
            }
        )
    scored.sort(key=lambda r: Decimal(r["quote_volume_24h"]), reverse=True)
    return scored[:n]
