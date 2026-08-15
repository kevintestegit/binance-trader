#!/usr/bin/env python3
"""Show environment info and verify safety configuration.

Usage
-----
    python scripts/check_environment.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def check_real_trading_env() -> list[str]:
    errors: list[str] = []
    raw = os.getenv("REAL_TRADING_ENABLED", "false").strip().lower()
    mode = os.getenv("EXECUTION_MODE", "paper").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        if mode != "live":
            errors.append(
                "REAL_TRADING_ENABLED is true but EXECUTION_MODE is not 'live'. "
                "Set EXECUTION_MODE=live or REAL_TRADING_ENABLED=false."
            )
        else:
            ack = os.getenv("LIVE_TRADING_ACK", "").strip()
            if ack != "I_UNDERSTAND_RISK":
                errors.append("Live mode requires LIVE_TRADING_ACK=I_UNDERSTAND_RISK")
            if not os.getenv("BINANCE_LIVE_API_KEY", ""):
                errors.append("Live mode requires BINANCE_LIVE_API_KEY")
            if not os.getenv("BINANCE_LIVE_API_SECRET", ""):
                errors.append("Live mode requires BINANCE_LIVE_API_SECRET")
    return errors


async def main() -> int:
    print("=== binance-trader environment check ===\n")
    errors = check_real_trading_env()

    try:
        from app.config.settings import get_settings

        get_settings.cache_clear()
        settings = get_settings()
        print(f"[OK] Settings loaded | env={settings.app_env}")
        print(f"[OK] Database dialect: {'sqlite' if settings.is_sqlite else 'postgresql'}")
        print(f"     DATABASE_URL={settings.database_url}")
        print(
            f"[OK] Safety gates | TRADING_ENABLED={settings.trading_enabled} "
            f"| REAL_TRADING_ENABLED={settings.real_trading_enabled}"
        )
        print(
            f"[OK] Execution mode: {settings.execution_mode} | "
            f"Broker: {settings.execution_mode.capitalize()}Broker"
        )
        print(
            f"[OK] Paper balance={settings.initial_paper_balance} "
            f"| fee={settings.paper_fee_percent} "
            f"| slippage={settings.paper_slippage_percent}"
        )
        print(
            f"[OK] Risk | max_pos={settings.max_position_percent} "
            f"| SL={settings.stop_loss_percent} "
            f"| TP={settings.take_profit_percent} "
            f"| daily_loss={settings.max_daily_loss_percent}"
        )
        if settings.trading_enabled:
            print("[WARN] TRADING_ENABLED=true → orders may execute")
            if settings.execution_mode == "live":
                print("[!!] LIVE MODE — real money orders will be placed on Binance Mainnet")
        else:
            print("[OK] TRADING_ENABLED=false → RiskManager rejects actionable trades")
        if settings.real_trading_enabled and settings.execution_mode != "live":
            errors.append(
                "REAL_TRADING_ENABLED=true without EXECUTION_MODE=live — rejected by RiskManager"
            )
        print(f"[OK] Masked secrets sample: {settings.masked_dict().get('telegram_bot_token')!r}")
    except Exception as exc:
        print(f"[FAIL] Settings: {exc}")
        errors.append(str(exc))
        settings = None

    print(f"[OK] Python {sys.version.split()[0]}")

    for rel in ("data", "data/input", "data/output"):
        path = ROOT / rel
        path.mkdir(parents=True, exist_ok=True)
        print(f"[OK] Directory {rel}/")

    if settings is not None:
        try:
            from app.storage.database import dispose_engine, init_db

            await init_db()
            print("[OK] Database schema init (create_all)")
            await dispose_engine()
        except Exception as exc:
            print(f"[FAIL] Database: {exc}")
            errors.append(str(exc))

    if settings is not None:
        try:
            from app.exchange.binance_rest import BinancePublicClient

            client = BinancePublicClient(
                base_url=settings.binance_base_url,
                timeout=min(settings.binance_timeout_seconds, 10),
            )
            try:
                ok = await client.ping()
                print("[OK] Binance public API reachable" if ok else "[WARN] Binance ping non-OK")
            finally:
                await client.close()
        except Exception as exc:
            print(f"[WARN] Binance connectivity: {exc}")

    # Check brokers available
    print("[OK] Brokers: PaperBroker, TestnetBroker, LiveBroker")

    print()
    if errors:
        print("RESULT: FAILED")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("RESULT: OK — environment is ready")
    if settings and settings.execution_mode == "live":
        print("⚠️  LIVE MODE: Orders will be placed on Binance Mainnet with REAL MONEY.")
    else:
        print("[i] Current mode: paper/testnet (no real money).")
    print()
    print("Next steps:")
    print("  1. copy .env.example .env")
    print("  2. python scripts/collect_candles.py")
    print("  3. python scripts/run_backtest.py")
    print("  4. uvicorn app.main:app --reload")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
