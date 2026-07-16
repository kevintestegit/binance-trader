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
    if raw in {"1", "true", "yes", "on"}:
        errors.append(
            "REAL_TRADING_ENABLED is truthy — not supported. "
            "Set REAL_TRADING_ENABLED=false."
        )
    return errors


async def main() -> int:
    print("=== binance-trader environment check ===\n")
    errors = check_real_trading_env()

    try:
        from app.config.settings import get_settings

        get_settings.cache_clear()
        settings = get_settings()
        print(f"[OK] Settings loaded | env={settings.app_env}")
        print(
            f"[OK] Database dialect: "
            f"{'sqlite' if settings.is_sqlite else 'postgresql'}"
        )
        print(f"     DATABASE_URL={settings.database_url}")
        print(
            f"[OK] Safety gates | TRADING_ENABLED={settings.trading_enabled} "
            f"| REAL_TRADING_ENABLED={settings.real_trading_enabled}"
        )
        print("[OK] Broker policy: PaperBroker only (no RealBroker exists)")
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
            print("[WARN] TRADING_ENABLED=true → paper orders may execute (still no real money)")
        else:
            print("[OK] TRADING_ENABLED=false → RiskManager rejects actionable trades")
        if settings.real_trading_enabled:
            errors.append(
                "REAL_TRADING_ENABLED=true — RiskManager rejects; set false"
            )
        print(f"[OK] Masked secrets sample: {settings.masked_dict().get('telegram_bot_token')!r}")
    except Exception as exc:
        print(f"[FAIL] Settings: {exc}")
        errors.append(str(exc))
        settings = None

    if sys.version_info < (3, 11):
        errors.append(f"Python 3.11+ required, found {sys.version}")
    else:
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
                print(
                    "[OK] Binance public API reachable"
                    if ok
                    else "[WARN] Binance ping non-OK"
                )
            finally:
                await client.close()
        except Exception as exc:
            print(f"[WARN] Binance connectivity: {exc}")

    # Prove no RealBroker module
    try:
        import importlib

        importlib.import_module("app.execution.real_broker")
        errors.append("Unexpected app.execution.real_broker module found")
    except ModuleNotFoundError:
        print("[OK] No RealBroker module")

    print()
    if errors:
        print("RESULT: FAILED")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("RESULT: OK — educational paper-trading environment is ready")
    print("Reminder: real trading, Futures, margin and leverage are NOT supported.")
    print()
    print("Next steps:")
    print("  1. copy .env.example .env")
    print("  2. python scripts/collect_candles.py")
    print("  3. python scripts/run_backtest.py")
    print("  4. uvicorn app.main:app --reload")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
