"""Pydantic Settings — single source of configuration.

Safety defaults:
- TRADING_ENABLED=false
- REAL_TRADING_ENABLED=false

All monetary / percentage fields are ``Decimal`` and parsed from strings
without intermediate ``float`` conversion.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _decimal_from_str(value: object) -> Decimal:
    """Convert env/input values to Decimal without float."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("Boolean cannot be converted to Decimal money value")
    # int is exact; str preserves env text. Never use float(value).
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # Guard: env should send strings; if a float sneaks in, re-stringify carefully
        # via repr is still lossy — reject float inputs for money.
        raise TypeError(
            "float is not allowed for monetary settings; use string or Decimal"
        )
    return Decimal(str(value).strip())


class Settings(BaseSettings):
    """Runtime settings loaded from environment / ``.env`` file.

    Educational paper-trading platform only. Real-money trading is never
    supported operationally — see :class:`app.risk.manager.RiskManager`.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "binance-trader"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = True
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    # Database — SQLite default (local); PostgreSQL via DATABASE_URL
    database_url: str = "sqlite+aiosqlite:///./data/trader.db"

    # Binance public Spot REST only
    binance_base_url: str = "https://api.binance.com"
    binance_timeout_seconds: float = 30.0

    # -------------------------------------------------------------------------
    # Safety gates (defaults MUST remain false)
    # -------------------------------------------------------------------------
    trading_enabled: bool = Field(
        default=False,
        description="Master switch for paper trading activity. Default: false.",
    )
    real_trading_enabled: bool = Field(
        default=False,
        description=(
            "Must remain false. Even if set true, RiskManager rejects real trading "
            "because this version has no RealBroker."
        ),
    )

    # -------------------------------------------------------------------------
    # Paper capital & risk (Decimal)
    # -------------------------------------------------------------------------
    initial_paper_balance: Decimal = Field(default=Decimal("10000.00"))
    paper_quote_asset: str = "USDT"

    max_position_percent: Decimal = Field(default=Decimal("0.10"))
    stop_loss_percent: Decimal = Field(default=Decimal("0.02"))
    take_profit_percent: Decimal = Field(default=Decimal("0.04"))
    paper_fee_percent: Decimal = Field(default=Decimal("0.001"))
    paper_slippage_percent: Decimal = Field(default=Decimal("0.0005"))

    max_daily_loss_percent: Decimal = Field(default=Decimal("0.03"))
    max_open_positions: int = Field(default=3, ge=0)
    max_orders_per_hour: int = Field(default=10, ge=0)
    max_candle_age_seconds: int = Field(
        default=7200,
        ge=0,
        description="Reject signals if the reference candle is older than this.",
    )

    # Bot / trading loop (paper only) — wiring used by later phases
    bot_enabled: bool = False
    bot_symbol: str = "BTCUSDT"
    bot_interval: str = "1h"
    bot_poll_seconds: int = 60
    bot_ema_fast: int = 9
    bot_ema_slow: int = 21

    # Optional Telegram
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    @field_validator(
        "initial_paper_balance",
        "max_position_percent",
        "stop_loss_percent",
        "take_profit_percent",
        "paper_fee_percent",
        "paper_slippage_percent",
        "max_daily_loss_percent",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object) -> Decimal:
        return _decimal_from_str(value)

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    def masked_dict(self) -> dict[str, Any]:
        """Return settings as a dict with secrets masked for safe logging."""
        secret_keys = {
            "telegram_bot_token",
            "telegram_chat_id",
        }
        raw = self.model_dump()
        out: dict[str, Any] = {}
        for key, value in raw.items():
            if key in secret_keys:
                out[key] = self._mask_secret(value)
            elif isinstance(value, Decimal):
                out[key] = str(value)
            else:
                out[key] = value
        return out

    @staticmethod
    def _mask_secret(value: object) -> str:
        if value is None:
            return ""
        text = str(value)
        if not text:
            return ""
        if len(text) <= 4:
            return "****"
        return f"{text[:2]}***{text[-2:]}"


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton. Call ``get_settings.cache_clear()`` in tests."""
    return Settings()
