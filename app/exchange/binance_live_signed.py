"""Binance Spot **mainnet** signed REST client (real money).

Hard requirements before any order:
- Settings.execution_mode == "live"
- Settings.real_trading_enabled is True
- Settings.live_trading_ack == "I_UNDERSTAND_RISK"

This is dangerous. Prefer testnet for development.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from decimal import ROUND_DOWN, Decimal
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from app.config.logging import get_logger

logger = get_logger(__name__)

_ALLOWED_LIVE_HOSTS = frozenset(
    {"api.binance.com", "api1.binance.com", "api2.binance.com", "api3.binance.com"}
)
LIVE_ACK_PHRASE = "I_UNDERSTAND_RISK"


class LiveTradingNotArmedError(RuntimeError):
    """Raised when live trading gates are not fully armed."""


class BinanceLiveSignedClient:
    """HMAC-signed client for Binance Spot **mainnet** (real funds)."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        base_url: str = "https://api.binance.com",
        timeout: float = 30.0,
        *,
        real_trading_enabled: bool = False,
        live_trading_ack: str = "",
        trading_enabled: bool = False,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._assert_live_host(self._base_url)
        if not api_key or not api_secret:
            raise ValueError(
                "BINANCE_LIVE_API_KEY and BINANCE_LIVE_API_SECRET are required for live mode."
            )
        self._real_trading_enabled = bool(real_trading_enabled)
        self._live_trading_ack = (live_trading_ack or "").strip()
        self._trading_enabled = bool(trading_enabled)
        self._api_key = api_key
        self._api_secret = api_secret.encode("utf-8")
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers={
                "X-MBX-APIKEY": api_key,
                "User-Agent": "binance-trader-live/0.1.0",
            },
        )
        self._filters: dict[str, dict[str, Any]] = {}
        self._time_offset_ms = 0
        self._time_synced = False

    @staticmethod
    def _assert_live_host(base_url: str) -> None:
        host = (urlparse(base_url).hostname or "").lower()
        if host not in _ALLOWED_LIVE_HOSTS:
            raise ValueError(
                f"Live client host {host!r} is not an allowlisted Binance mainnet API host."
            )
        if "testnet" in base_url.lower():
            raise ValueError("Live client cannot use testnet URL.")

    def assert_orders_armed(self) -> None:
        if not self._trading_enabled:
            raise LiveTradingNotArmedError("TRADING_ENABLED=false — orders blocked")
        if not self._real_trading_enabled:
            raise LiveTradingNotArmedError(
                "REAL_TRADING_ENABLED=false — set true only if you accept real-money risk"
            )
        if self._live_trading_ack != LIVE_ACK_PHRASE:
            raise LiveTradingNotArmedError(
                f'LIVE_TRADING_ACK must be exactly "{LIVE_ACK_PHRASE}" to place real orders'
            )

    def _sign(self, params: dict[str, Any]) -> str:
        query = urlencode(params, doseq=True)
        return hmac.new(self._api_secret, query.encode("utf-8"), hashlib.sha256).hexdigest()

    async def sync_time(self) -> None:
        r = await self._client.get("/api/v3/time")
        r.raise_for_status()
        server_ms = int(r.json()["serverTime"])
        local_ms = int(time.time() * 1000)
        self._time_offset_ms = server_ms - local_ms
        self._time_synced = True
        logger.info("Live mainnet time offset_ms=%s", self._time_offset_ms)

    def _timestamp_ms(self) -> int:
        return int(time.time() * 1000) + int(self._time_offset_ms)

    async def _signed_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        require_armed: bool = False,
    ) -> Any:
        if require_armed:
            self.assert_orders_armed()
        if not self._time_synced:
            await self.sync_time()
        p = dict(params or {})
        p["timestamp"] = self._timestamp_ms()
        p["recvWindow"] = 60000
        p["signature"] = self._sign(p)
        response = await self._client.request(method, path, params=p)
        if response.status_code >= 400:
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
                logger.warning("Live API error %s: %s", response.status_code, response.text)
                response.raise_for_status()
        return response.json()

    async def ping(self) -> bool:
        r = await self._client.get("/api/v3/ping")
        return r.status_code == 200

    async def get_ticker_price(self, symbol: str) -> Decimal:
        r = await self._client.get("/api/v3/ticker/price", params={"symbol": symbol.upper()})
        r.raise_for_status()
        return Decimal(str(r.json()["price"]))

    async def get_account(self) -> dict[str, Any]:
        # Read-only account does not require order arming
        return dict(await self._signed_request("GET", "/api/v3/account", require_armed=False))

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
        steps = (quantity / step).to_integral_value(rounding=ROUND_DOWN)
        qty = steps * step
        if qty < min_qty:
            return Decimal("0")
        return qty.normalize() if qty == qty.to_integral() else qty

    async def place_market_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: Decimal,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Place MARKET order on **mainnet** — real money. Gates enforced."""
        self.assert_orders_armed()
        params: dict[str, Any] = {
            "symbol": symbol.upper(),
            "side": side.upper(),
            "type": "MARKET",
            "quantity": format(quantity, "f"),
            "newOrderRespType": "FULL",
        }
        if client_order_id:
            params["newClientOrderId"] = client_order_id
        logger.warning(
            "LIVE MAINNET ORDER %s %s qty=%s — REAL MONEY",
            side,
            symbol,
            quantity,
        )
        return dict(await self._signed_request("POST", "/api/v3/order", params, require_armed=True))

    async def place_oco_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: Decimal,
        price: Decimal,  # Limit price — TP leg (above market for SELL)
        stop_price: Decimal,  # Stop trigger — SL leg (below market for SELL)
        stop_limit_price: Decimal | None = None,
        list_client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Place an OCO (One-Cancels-Other) order on **mainnet** — real money.

        Parameters
        ----------
        symbol:
            Trading pair, e.g. ``BTCUSDT``.
        side:
            ``SELL`` for closing a long (the expected side).
        quantity:
            Base-asset quantity to sell.
        price:
            Limit price for the first leg. For a SELL OCO this is the
            **take-profit** leg (limit maker order above market).
        stop_price:
            Stop trigger price for the second leg. For a SELL OCO this
            is the **stop-loss** leg (stop-limit order below market).
        stop_limit_price:
            Optional limit price for the stop-loss leg. Defaults to
            ``stop_price`` if omitted.
        list_client_order_id:
            Optional client ID for the OCO list.
        """
        self.assert_orders_armed()
        params: dict[str, Any] = {
            "symbol": symbol.upper(),
            "side": side.upper(),
            "quantity": format(quantity, "f"),
            "price": format(price, "f"),
            "stopPrice": format(stop_price, "f"),
            "stopLimitTimeInForce": "GTC",
        }
        if stop_limit_price is not None:
            params["stopLimitPrice"] = format(stop_limit_price, "f")
        if list_client_order_id:
            params["listClientOrderId"] = list_client_order_id
        logger.warning(
            "LIVE MAINNET OCO %s %s qty=%s price=%s stop=%s — REAL MONEY",
            side.upper(),
            symbol.upper(),
            quantity,
            price,
            stop_price,
        )
        return dict(await self._signed_request("POST", "/api/v3/order", params, require_armed=True))

    async def get_open_oco_orders(self) -> list[dict[str, Any]]:
        """List all currently open OCO order lists (read-only)."""
        return list(await self._signed_request("GET", "/api/v3/openOrderList", require_armed=False))

    async def close(self) -> None:
        await self._client.aclose()
