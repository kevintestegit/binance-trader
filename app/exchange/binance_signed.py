"""Binance Spot **Testnet** signed REST client.

Safety
------
- Signed order endpoints are allowed **only** against testnet.binance.vision
- Mainnet api.binance.com is hard-rejected for any signed/trading call
- This is NOT real-money trading; funds on testnet are fake
"""

from __future__ import annotations

import hashlib
import hmac
import time
from decimal import Decimal, ROUND_DOWN
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from app.config.logging import get_logger

logger = get_logger(__name__)

_ALLOWED_HOSTS = frozenset({"testnet.binance.vision"})


class MainnetTradingForbiddenError(RuntimeError):
    """Raised when code attempts signed trading against mainnet."""


class BinanceTestnetSignedClient:
    """HMAC-signed client for Binance Spot Testnet only."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = "https://testnet.binance.vision",
        timeout: float = 30.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._assert_testnet_only(self._base_url)
        if not api_key or not api_secret:
            raise ValueError(
                "BINANCE_API_KEY and BINANCE_API_SECRET are required for testnet mode. "
                "Create keys at https://testnet.binance.vision"
            )
        self._api_key = api_key
        self._api_secret = api_secret.encode("utf-8")
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers={
                "X-MBX-APIKEY": api_key,
                "User-Agent": "binance-trader-edu-testnet/0.1.0",
            },
        )
        self._filters: dict[str, dict[str, Any]] = {}
        self._time_offset_ms = 0
        self._time_synced = False

    @staticmethod
    def _assert_testnet_only(base_url: str) -> None:
        host = (urlparse(base_url).hostname or "").lower()
        if host not in _ALLOWED_HOSTS:
            raise MainnetTradingForbiddenError(
                f"Refusing signed client for host {host!r}. "
                "Only testnet.binance.vision is allowed (no mainnet real money)."
            )
        if "api.binance.com" in base_url.lower():
            raise MainnetTradingForbiddenError(
                "Mainnet api.binance.com is forbidden for order execution."
            )

    def _sign(self, params: dict[str, Any]) -> str:
        query = urlencode(params, doseq=True)
        return hmac.new(self._api_secret, query.encode("utf-8"), hashlib.sha256).hexdigest()

    async def sync_time(self) -> None:
        """Align local clock with testnet server (avoids -1021 timestamp errors)."""
        r = await self._client.get("/api/v3/time")
        r.raise_for_status()
        server_ms = int(r.json()["serverTime"])
        local_ms = int(time.time() * 1000)
        self._time_offset_ms = server_ms - local_ms
        self._time_synced = True
        logger.info("Testnet time offset_ms=%s", self._time_offset_ms)

    def _timestamp_ms(self) -> int:
        return int(time.time() * 1000) + int(self._time_offset_ms)

    async def _signed_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> Any:
        self._assert_testnet_only(self._base_url)
        if not self._time_synced:
            await self.sync_time()
        p = dict(params or {})
        p["timestamp"] = self._timestamp_ms()
        p["recvWindow"] = 60000
        p["signature"] = self._sign(p)
        response = await self._client.request(method, path, params=p)
        if response.status_code >= 400:
            # One retry after re-sync on timestamp skew
            try:
                body = response.json()
            except Exception:
                body = {}
            if body.get("code") == -1021:
                await self.sync_time()
                p = dict(params or {})
                p["timestamp"] = self._timestamp_ms()
                p["recvWindow"] = 60000
                p["signature"] = self._sign(p)
                response = await self._client.request(method, path, params=p)
            if response.status_code >= 400:
                logger.warning(
                    "Testnet API error %s: %s", response.status_code, response.text
                )
                response.raise_for_status()
        return response.json()

    async def ping(self) -> bool:
        r = await self._client.get("/api/v3/ping")
        return r.status_code == 200

    async def get_ticker_price(self, symbol: str) -> Decimal:
        r = await self._client.get(
            "/api/v3/ticker/price", params={"symbol": symbol.upper()}
        )
        r.raise_for_status()
        return Decimal(str(r.json()["price"]))

    async def get_account(self) -> dict[str, Any]:
        return await self._signed_request("GET", "/api/v3/account")

    async def get_free_balance(self, asset: str) -> Decimal:
        acct = await self.get_account()
        asset_u = asset.upper()
        for b in acct.get("balances", []):
            if b.get("asset") == asset_u:
                return Decimal(str(b.get("free", "0")))
        return Decimal("0")

    async def load_symbol_filters(self, symbol: str) -> dict[str, Any]:
        symbol = symbol.upper()
        if symbol in self._filters:
            return self._filters[symbol]
        r = await self._client.get("/api/v3/exchangeInfo", params={"symbol": symbol})
        r.raise_for_status()
        data = r.json()
        symbols = data.get("symbols") or []
        if not symbols:
            return {}
        info = symbols[0]
        out: dict[str, Any] = {"symbol": symbol, "status": info.get("status")}
        for f in info.get("filters", []):
            out[f.get("filterType")] = f
        self._filters[symbol] = out
        return out

    def round_quantity(self, symbol: str, quantity: Decimal, filters: dict[str, Any]) -> Decimal:
        lot = filters.get("LOT_SIZE") or {}
        step = Decimal(str(lot.get("stepSize", "0.00000001")))
        min_qty = Decimal(str(lot.get("minQty", "0")))
        if step <= 0:
            step = Decimal("0.00000001")
        # floor to step
        steps = (quantity / step).to_integral_value(rounding=ROUND_DOWN)
        qty = steps * step
        if qty < min_qty:
            return Decimal("0")
        # strip trailing zeros via quantize to step precision
        return qty.normalize() if qty == qty.to_integral() else qty

    async def place_market_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: Decimal,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Place MARKET order on **testnet only**."""
        self._assert_testnet_only(self._base_url)
        params: dict[str, Any] = {
            "symbol": symbol.upper(),
            "side": side.upper(),
            "type": "MARKET",
            "quantity": format(quantity, "f"),
            "newOrderRespType": "FULL",
        }
        if client_order_id:
            params["newClientOrderId"] = client_order_id
        logger.info(
            "TESTNET order %s %s qty=%s (fake funds only)",
            side,
            symbol,
            quantity,
        )
        return await self._signed_request("POST", "/api/v3/order", params)

    async def close(self) -> None:
        await self._client.aclose()
