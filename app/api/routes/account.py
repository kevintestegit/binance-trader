"""Account balances + connect Binance testnet/live keys."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.dependencies import SettingsDep
from app.config.settings import LIVE_ACK_REQUIRED, get_settings
from app.execution.factory import get_active_broker, reset_all_brokers
from app.exchange.binance_signed import BinanceTestnetSignedClient

router = APIRouter()

# Assets always highlighted when present (plus quote + open-position bases)
_PRIORITY_ASSETS = ("USDT", "BTC", "ETH", "BNB", "BRL", "FDUSD", "USDC", "USD")


def _dec(v: object) -> Decimal:
    return Decimal(str(v or "0"))


class ConnectAccountRequest(BaseModel):
    """Connect / switch execution venue and API keys (runtime)."""

    mode: str = Field(description="paper | testnet | live")
    api_key: str = ""
    api_secret: str = ""
    trading_enabled: bool = True
    real_trading_enabled: bool = False
    live_trading_ack: str = ""
    persist_env: bool = False
    quote_asset: str = "USDT"


class ConnectAccountResponse(BaseModel):
    ok: bool
    mode: str
    real_money: bool
    message: str
    quote_free: str | None = None
    can_trade: bool = False


def _write_env_keys(updates: dict[str, str]) -> None:
    """Best-effort merge of keys into project .env (never logs secrets)."""
    env_path = Path(__file__).resolve().parents[3] / ".env"
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    keys_done = set()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out.append(line)
            continue
        k = stripped.split("=", 1)[0].strip()
        if k in updates:
            out.append(f"{k}={updates[k]}")
            keys_done.add(k)
        else:
            out.append(line)
    for k, v in updates.items():
        if k not in keys_done:
            out.append(f"{k}={v}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


@router.post("/connect")
async def connect_account(
    body: ConnectAccountRequest,
    settings: SettingsDep,
) -> dict[str, Any]:
    """Test API keys and switch execution mode (paper/testnet/live).

    Live (REAL MONEY) requires:
    - mode=live
    - real_trading_enabled=true
    - live_trading_ack=I_UNDERSTAND_RISK
    """
    mode = (body.mode or "paper").lower().strip()
    if mode not in ("paper", "testnet", "live"):
        return {
            "ok": False,
            "mode": mode,
            "real_money": False,
            "message": "mode must be paper|testnet|live",
            "can_trade": False,
        }

    # Apply mode first with safety
    if mode == "live":
        if not body.real_trading_enabled:
            return {
                "ok": False,
                "mode": "live",
                "real_money": True,
                "message": "For live mode check real_trading_enabled=true",
                "can_trade": False,
            }
        if body.live_trading_ack.strip() != LIVE_ACK_REQUIRED:
            return {
                "ok": False,
                "mode": "live",
                "real_money": True,
                "message": f'Type exactly {LIVE_ACK_REQUIRED} in live_trading_ack',
                "can_trade": False,
            }

    quote_free = None
    can_trade = False
    message = ""

    try:
        if mode == "paper":
            settings.execution_mode = "paper"
            settings.real_trading_enabled = False
            settings.live_trading_ack = ""
            settings.trading_enabled = body.trading_enabled
            settings.paper_quote_asset = body.quote_asset.upper() or "USDT"
            broker = get_active_broker(settings)
            bal = await broker.get_balance()
            quote_free = str(bal)
            can_trade = settings.trading_enabled
            message = "Paper local connected (simulated funds)"
        elif mode == "testnet":
            key = body.api_key.strip() or settings.binance_api_key
            secret = body.api_secret.strip() or settings.binance_api_secret
            if not key or not secret:
                return {
                    "ok": False,
                    "mode": "testnet",
                    "real_money": False,
                    "message": "Informe API key/secret da Testnet",
                    "can_trade": False,
                }
            client = BinanceTestnetSignedClient(
                api_key=key,
                api_secret=secret,
                base_url=settings.binance_testnet_base_url,
                timeout=settings.binance_timeout_seconds,
            )
            try:
                await client.sync_time()
                quote_free = str(
                    await client.get_free_balance(body.quote_asset.upper() or "USDT")
                )
            finally:
                await client.close()
            settings.execution_mode = "testnet"
            settings.binance_api_key = key
            settings.binance_api_secret = secret
            settings.trading_enabled = body.trading_enabled
            settings.real_trading_enabled = False
            settings.live_trading_ack = ""
            settings.paper_quote_asset = body.quote_asset.upper() or "USDT"
            can_trade = settings.trading_enabled
            message = f"Testnet connected · {body.quote_asset} free={quote_free} (fake funds)"
        else:  # live
            key = body.api_key.strip() or getattr(settings, "binance_live_api_key", "") or settings.binance_api_key
            secret = (
                body.api_secret.strip()
                or getattr(settings, "binance_live_api_secret", "")
                or settings.binance_api_secret
            )
            if not key or not secret:
                return {
                    "ok": False,
                    "mode": "live",
                    "real_money": True,
                    "message": "Informe API key/secret da conta REAL (mainnet)",
                    "can_trade": False,
                }
            from app.exchange.binance_live_signed import BinanceLiveSignedClient

            client = BinanceLiveSignedClient(
                api_key=key,
                api_secret=secret,
                base_url=getattr(settings, "binance_live_base_url", "https://api.binance.com"),
                timeout=settings.binance_timeout_seconds,
                real_trading_enabled=True,
                live_trading_ack=LIVE_ACK_REQUIRED,
                trading_enabled=body.trading_enabled,
            )
            try:
                await client.sync_time()
                # Read-only check first
                quote_free = str(
                    await client.get_free_balance(body.quote_asset.upper() or "USDT")
                )
            finally:
                await client.close()

            # Mutate settings carefully so validator logic holds
            settings.live_trading_ack = LIVE_ACK_REQUIRED
            settings.real_trading_enabled = True
            settings.execution_mode = "live"
            settings.binance_live_api_key = key
            settings.binance_live_api_secret = secret
            settings.trading_enabled = body.trading_enabled
            settings.paper_quote_asset = body.quote_asset.upper() or "USDT"
            can_trade = settings.live_orders_armed
            message = (
                f"LIVE mainnet connected · {body.quote_asset} free={quote_free} · "
                f"ORDERS={'ARMED' if can_trade else 'READ-ONLY until TRADING_ENABLED'}"
            )

        reset_all_brokers()
        # Keep runtime settings on the agent loop (do not reload .env yet)
        try:
            from app.services.trading_loop import get_trading_loop

            get_trading_loop().settings = settings
        except Exception:
            pass

        if body.persist_env:
            updates: dict[str, str] = {
                "EXECUTION_MODE": mode,
                "TRADING_ENABLED": "true" if body.trading_enabled else "false",
                "PAPER_QUOTE_ASSET": body.quote_asset.upper() or "USDT",
            }
            if mode == "testnet":
                updates["BINANCE_API_KEY"] = settings.binance_api_key
                updates["BINANCE_API_SECRET"] = settings.binance_api_secret
                updates["REAL_TRADING_ENABLED"] = "false"
                updates["LIVE_TRADING_ACK"] = ""
            elif mode == "live":
                updates["BINANCE_LIVE_API_KEY"] = settings.binance_live_api_key
                updates["BINANCE_LIVE_API_SECRET"] = settings.binance_live_api_secret
                updates["REAL_TRADING_ENABLED"] = "true"
                updates["LIVE_TRADING_ACK"] = LIVE_ACK_REQUIRED
            else:
                updates["REAL_TRADING_ENABLED"] = "false"
                updates["LIVE_TRADING_ACK"] = ""
            try:
                _write_env_keys(updates)
                message += " · .env updated"
            except Exception as exc:
                message += f" · .env not written ({exc})"

        return {
            "ok": True,
            "mode": mode,
            "real_money": mode == "live",
            "message": message,
            "quote_free": quote_free,
            "can_trade": can_trade,
            "warning": (
                "LIVE MODE USES REAL MONEY. Losses are permanent."
                if mode == "live"
                else None
            ),
        }
    except Exception as exc:
        return {
            "ok": False,
            "mode": mode,
            "real_money": mode == "live",
            "message": str(exc),
            "can_trade": False,
        }


@router.get("/connection")
async def connection_status(settings: SettingsDep) -> dict[str, object]:
    return {
        "mode": settings.execution_mode,
        "trading_enabled": settings.trading_enabled,
        "real_trading_enabled": settings.real_trading_enabled,
        "live_ack_set": getattr(settings, "live_trading_ack", "") == LIVE_ACK_REQUIRED,
        "live_orders_armed": getattr(settings, "live_orders_armed", False),
        "has_testnet_keys": bool(settings.binance_api_key and settings.binance_api_secret),
        "has_live_keys": bool(
            getattr(settings, "binance_live_api_key", "")
            or settings.binance_api_key
        )
        and bool(
            getattr(settings, "binance_live_api_secret", "")
            or settings.binance_api_secret
        ),
        "real_money": settings.execution_mode == "live",
        "bot_realtime": getattr(settings, "bot_realtime", True),
        "bot_poll_seconds": settings.bot_poll_seconds,
        "bot_symbol": settings.bot_symbol,
        "bot_interval": settings.bot_interval,
    }


async def _format_exchange_balances(
    settings: SettingsDep,
    *,
    mode: str,
    real_money: bool,
    venue: str,
    acct: dict[str, Any],
    client: Any,
) -> dict[str, object]:
    quote = settings.paper_quote_asset.upper()
    clean: dict[str, dict[str, str]] = {}
    for b in acct.get("balances", []):
        asset = str(b.get("asset") or "")
        free = _dec(b.get("free", "0"))
        locked = _dec(b.get("locked", "0"))
        if free > 0 or locked > 0:
            clean[asset] = {
                "free": format(free, "f"),
                "locked": format(locked, "f"),
                "total": format(free + locked, "f"),
            }

    q = clean.get(quote) or {"free": "0", "locked": "0", "total": "0"}
    quote_free = _dec(q["free"])
    quote_locked = _dec(q["locked"])

    highlight: list[dict[str, str]] = []
    seen: set[str] = set()
    for asset in _PRIORITY_ASSETS:
        if asset in clean and asset not in seen:
            row = clean[asset]
            highlight.append(
                {
                    "asset": asset,
                    "free": row["free"],
                    "locked": row["locked"],
                    "total": row["total"],
                }
            )
            seen.add(asset)
    others = sorted(
        (
            (a, _dec(v["free"]))
            for a, v in clean.items()
            if a not in seen and _dec(v["free"]) > 0
        ),
        key=lambda x: x[1],
        reverse=True,
    )
    for asset, _ in others[:12]:
        row = clean[asset]
        highlight.append(
            {
                "asset": asset,
                "free": row["free"],
                "locked": row["locked"],
                "total": row["total"],
            }
        )
        seen.add(asset)

    broker = get_active_broker(settings)
    equity = quote_free + quote_locked
    open_bases: list[dict[str, str]] = []
    positions: list[Any] = []
    try:
        positions = await broker.get_positions()
        for p in positions:
            base = p.symbol
            if base.endswith(quote):
                base = base[: -len(quote)]
            base_row = clean.get(base) or {"free": "0", "locked": "0", "total": "0"}
            try:
                mark = await client.get_ticker_price(p.symbol)
            except Exception:
                mark = p.entry_price
            base_total = _dec(base_row["total"])
            if base_total > 0:
                equity += base_total * mark
            else:
                equity += p.quantity * mark
            open_bases.append(
                {
                    "symbol": p.symbol,
                    "base": base,
                    "position_qty": str(p.quantity),
                    "wallet_free": base_row["free"],
                    "wallet_locked": base_row["locked"],
                    "mark": str(mark),
                }
            )
    except Exception:
        positions = []

    if real_money:
        hint = "CONTA REAL (mainnet). Compra gasta USDT real. Opere com risco consciente."
    else:
        hint = (
            "Saldo testnet ao vivo (fake funds)."
            if quote_free > 0
            else "USDT livre = 0. Faucet: https://testnet.binance.vision"
        )

    return {
        "ok": True,
        "mode": mode,
        "real_money": real_money,
        "venue": venue,
        "quote": quote,
        "quote_free": format(quote_free, "f"),
        "quote_locked": format(quote_locked, "f"),
        "quote_total": format(quote_free + quote_locked, "f"),
        "equity_estimate": format(equity, "f"),
        "open_positions": len(positions),
        "open_bases": open_bases,
        "highlight": highlight,
        "balances": clean,
        "asset_count": len(clean),
        "hint": hint,
    }


@router.get("/balances")
async def account_balances(settings: SettingsDep) -> dict[str, object]:
    """Return free/locked balances for the active execution mode."""
    mode = settings.execution_mode
    quote = settings.paper_quote_asset.upper()

    if mode == "live":
        from app.exchange.binance_live_signed import BinanceLiveSignedClient

        key = getattr(settings, "binance_live_api_key", "") or settings.binance_api_key
        secret = (
            getattr(settings, "binance_live_api_secret", "") or settings.binance_api_secret
        )
        if not key or not secret:
            return {
                "ok": False,
                "mode": "live",
                "real_money": True,
                "error": "Live API keys missing",
                "hint": "Conecte a conta real no painel",
                "balances": {},
            }
        client = BinanceLiveSignedClient(
            api_key=key,
            api_secret=secret,
            base_url=getattr(settings, "binance_live_base_url", "https://api.binance.com"),
            timeout=settings.binance_timeout_seconds,
            real_trading_enabled=settings.real_trading_enabled,
            live_trading_ack=getattr(settings, "live_trading_ack", ""),
            trading_enabled=settings.trading_enabled,
        )
        try:
            await client.sync_time()
            acct = await client.get_account()
            return await _format_exchange_balances(
                settings,
                mode="live",
                real_money=True,
                venue="api.binance.com",
                acct=acct,
                client=client,
            )
        except Exception as exc:
            return {
                "ok": False,
                "mode": "live",
                "real_money": True,
                "error": str(exc),
                "balances": {},
            }
        finally:
            await client.close()

    if mode == "testnet":
        if not settings.binance_api_key or not settings.binance_api_secret:
            return {
                "ok": False,
                "mode": "testnet",
                "real_money": False,
                "error": "API keys missing in .env",
                "hint": "Create keys at https://testnet.binance.vision",
                "balances": {},
            }
        client = BinanceTestnetSignedClient(
            api_key=settings.binance_api_key,
            api_secret=settings.binance_api_secret,
            base_url=settings.binance_testnet_base_url,
            timeout=settings.binance_timeout_seconds,
        )
        try:
            await client.sync_time()
            acct = await client.get_account()
            return await _format_exchange_balances(
                settings,
                mode="testnet",
                real_money=False,
                venue="testnet.binance.vision",
                acct=acct,
                client=client,
            )
        except Exception as exc:
            return {
                "ok": False,
                "mode": "testnet",
                "real_money": False,
                "error": str(exc),
                "hint": "Verifique chaves API da Testnet e relógio do PC.",
                "balances": {},
            }
        finally:
            await client.close()

    # Paper mode
    broker = get_active_broker(settings)
    try:
        bal = await broker.get_balance()
        positions = await broker.get_positions()
        equity = bal
        if hasattr(broker, "get_equity"):
            try:
                equity = await broker.get_equity({})  # type: ignore[misc]
            except Exception:
                equity = bal
        return {
            "ok": True,
            "mode": "paper",
            "real_money": False,
            "venue": "local",
            "quote": quote,
            "quote_free": str(bal),
            "quote_locked": "0",
            "quote_total": str(bal),
            "equity_estimate": str(equity),
            "open_positions": len(positions),
            "open_bases": [
                {
                    "symbol": p.symbol,
                    "base": p.symbol.replace(quote, ""),
                    "position_qty": str(p.quantity),
                    "wallet_free": str(p.quantity),
                    "wallet_locked": "0",
                    "mark": str(p.entry_price),
                }
                for p in positions
            ],
            "highlight": [
                {
                    "asset": quote,
                    "free": str(bal),
                    "locked": "0",
                    "total": str(bal),
                }
            ],
            "balances": {
                quote: {"free": str(bal), "locked": "0", "total": str(bal)},
            },
            "asset_count": 1,
            "hint": "Paper local — saldo simulado no SQLite (não é testnet).",
        }
    except Exception as exc:
        return {
            "ok": False,
            "mode": "paper",
            "real_money": False,
            "error": str(exc),
            "balances": {},
        }
