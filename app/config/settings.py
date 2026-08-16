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

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Only these hosts may receive signed order requests (never mainnet).
ALLOWED_TESTNET_HOSTS = frozenset(
    {
        "testnet.binance.vision",
        "testnet.binance.vision:443",
    }
)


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
        raise TypeError("float is not allowed for monetary settings; use string or Decimal")
    return Decimal(str(value).strip())


def write_env_keys(updates: dict[str, str]) -> None:
    """Best-effort merge of keys into the project .env file (never logs secrets)."""
    from pathlib import Path

    env_path = Path(__file__).resolve().parents[2] / ".env"
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    keys_done: set[str] = set()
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


LIVE_ACK_REQUIRED = "I_UNDERSTAND_RISK"


class Settings(BaseSettings):
    """Runtime settings loaded from environment / ``.env`` file.

    Defaults are paper-safe. Live mainnet requires triple opt-in:
    EXECUTION_MODE=live + REAL_TRADING_ENABLED=true + LIVE_TRADING_ACK=I_UNDERSTAND_RISK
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

    # Public market data (mainnet read-only is OK for charts)
    binance_base_url: str = "https://api.binance.com"
    binance_timeout_seconds: float = 30.0

    # Execution mode: paper | testnet (fake) | live (REAL MONEY mainnet)
    execution_mode: Literal["paper", "testnet", "live"] = "paper"

    # Binance Spot Testnet (https://testnet.binance.vision)
    binance_testnet_base_url: str = "https://testnet.binance.vision"
    binance_api_key: str = ""
    binance_api_secret: str = ""

    # Binance Spot mainnet keys (REAL MONEY) — prefer separate keys from testnet
    binance_live_base_url: str = "https://api.binance.com"
    binance_live_api_key: str = ""
    binance_live_api_secret: str = ""

    # -------------------------------------------------------------------------
    # Safety gates (defaults MUST remain false for mainnet real money)
    # -------------------------------------------------------------------------
    trading_enabled: bool = Field(
        default=False,
        description="Master switch for bot order activity. Default: false.",
    )
    real_trading_enabled: bool = Field(
        default=False,
        description=(
            "Must be true together with EXECUTION_MODE=live and LIVE_TRADING_ACK "
            "to place mainnet real-money orders. Default: false."
        ),
    )
    live_trading_ack: str = Field(
        default="",
        description=f'Must equal "{LIVE_ACK_REQUIRED}" to arm live mainnet orders.',
    )

    # -------------------------------------------------------------------------
    # Paper capital & risk (Decimal)
    # -------------------------------------------------------------------------
    initial_paper_balance: Decimal = Field(default=Decimal("10000.00"))
    paper_quote_asset: str = "USDT"

    max_position_percent: Decimal = Field(default=Decimal("0.95"))
    stop_loss_percent: Decimal = Field(
        default=Decimal("0.05"),
        description="Wide stop for aggressive mode (5%).",
    )
    take_profit_percent: Decimal = Field(
        default=Decimal("0.10"),
        description="Wide TP for aggressive mode (10%).",
    )
    paper_fee_percent: Decimal = Field(default=Decimal("0.001"))
    paper_slippage_percent: Decimal = Field(default=Decimal("0.0005"))

    max_daily_loss_percent: Decimal = Field(
        default=Decimal("0.15"),
        description="Max daily loss before kill switch (15% for aggressive mode).",
    )
    max_open_positions: int = Field(default=10, ge=0)
    max_orders_per_hour: int = Field(default=12, ge=0)
    max_candle_age_seconds: int = Field(
        default=7200,
        ge=0,
        description="Reject signals if the reference candle is older than this.",
    )

    # -------------------------------------------------------------------------
    # WebSocket real-time data
    # -------------------------------------------------------------------------
    ws_enabled: bool = Field(
        default=True,
        description="Enable WebSocket for real-time price data (faster stop checks).",
    )
    ws_base_url: str = Field(
        default="wss://stream.binance.com:9443",
        description="Binance WebSocket base URL (mainnet).",
    )
    ws_max_reconnect_delay: float = Field(
        default=60.0,
        description="Max reconnection backoff for WebSocket.",
    )

    # Bot / agent loop — realtime on local machine
    bot_enabled: bool = False
    bot_symbol: str = "BTCUSDT"
    bot_interval: str = "15m"
    bot_poll_seconds: int = 5
    bot_realtime: bool = Field(
        default=True,
        description="Align polls near candle closes and keep continuous loop.",
    )
    bot_auto_start: bool = Field(
        default=False,
        description="If true (or BOT_ENABLED), start agent loop when the API boots.",
    )
    # Slightly slower EMAs = fewer false crosses than 9/21 on noisy bars
    bot_ema_fast: int = 7
    bot_ema_slow: int = 14
    bot_trend_period: int = 50
    bot_rsi_period: int = 14
    bot_rsi_buy_max: Decimal = Field(default=Decimal("68"))
    bot_rsi_sell_min: Decimal = Field(default=Decimal("32"))
    bot_min_sep_percent: Decimal = Field(
        default=Decimal("0.0001"),
        description="Min EMA separation to accept a cross (reduced from 0.0004 to avoid over-filtering).",
    )
    bot_volume_ma_period: int = 20
    bot_use_confirmations: bool = Field(
        default=False,
        description="Require trend/RSI/volume filters before agent trades.",
    )
    bot_min_signal_strength: str = Field(
        default="WEAK",
        description="Minimum strength to execute: WEAK|MODERATE|STRONG (WEAK allows more trades).",
    )
    # Multi-pair universe (paper): top USDT by 24h volume, score-ranked
    bot_universe_enabled: bool = Field(
        default=False,
        description="If true, agent ranks top USDT pairs and may switch bot_symbol.",
    )
    bot_universe_size: int = Field(default=20, ge=3, le=50)
    bot_universe_quote: str = Field(default="USDT")
    bot_scan_minutes: int = Field(
        default=15,
        ge=1,
        le=240,
        description="Minutes between full universe rescans.",
    )
    bot_scan_interval: str = Field(
        default="1h",
        description="Kline interval for universe scoring (longer history than trade interval).",
    )
    bot_score_bars: int = Field(default=300, ge=80, le=1000)
    bot_min_pick_score: float = Field(
        default=55.0,
        description="Minimum composite score (0-100) to adopt a pair.",
    )
    bot_require_positive_micro_bt: bool = Field(
        default=True,
        description="Selective: only pick pairs with micro-backtest return > 0.",
    )
    bot_universe_adaptive_min_score: float = Field(
        default=40.0,
        description="Fallback tier: if no pair scores >= bot_min_pick_score, pairs scoring >= this with micro_bt > 0 are eligible.",
    )
    bot_time_stop_bars: int = Field(
        default=0,
        ge=0,
        le=500,
        description="Paper exit after N bars if still open (0=off).",
    )
    bot_atr_period: int = Field(default=14, ge=2, le=100)
    bot_atr_sizing: bool = Field(
        default=True,
        description="Scale position size inversely with ATR% (cap at max_position_percent).",
    )
    bot_atr_ref_percent: Decimal = Field(
        default=Decimal("0.015"),
        description="Reference ATR/price for full size (higher vol → smaller size).",
    )
    bot_chop_atr_max: Decimal = Field(
        default=Decimal("0.004"),
        description="If ATR% below this AND EMA sep tight → chop (skip pair).",
    )
    bot_chop_sep_max: Decimal = Field(
        default=Decimal("0.0008"),
        description="EMA separation threshold for chop filter.",
    )

    # -------------------------------------------------------------------------
    # Autonomous agent (strategy self-selection + multi-pair watchlist)
    # -------------------------------------------------------------------------
    agent_autonomous: bool = Field(
        default=True,
        description=(
            "Agent picks which strategy trades each symbol via periodic "
            "no-look-ahead backtests blended with live performance memory. "
            "Risk gates always apply regardless."
        ),
    )
    agent_review_minutes: int = Field(
        default=240,
        ge=5,
        le=1440,
        description="Minutes between strategy reviews per symbol.",
    )
    agent_switch_margin_pct: float = Field(
        default=1.5,
        ge=0.0,
        le=50.0,
        description=(
            "Hysteresis: challenger must beat incumbent score by this many "
            "percentage points to take over (avoids strategy thrash)."
        ),
    )
    agent_min_bars_for_review: int = Field(
        default=200,
        ge=50,
        le=2000,
        description="Minimum closed bars before a strategy review can run.",
    )
    agent_backtest_bars: int = Field(
        default=400,
        ge=100,
        le=1000,
        description="Closed bars used by each candidate review backtest.",
    )
    agent_min_trades: int = Field(
        default=3,
        ge=1,
        le=50,
        description="Minimum backtest trades for a challenger to be eligible.",
    )
    agent_live_pnl_weight: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="Weight of clamped live realized PnL% blended into scores.",
    )
    agent_watchlist_size: int = Field(
        default=3,
        ge=1,
        le=10,
        description=(
            "How many top eligible universe pairs the agent trades "
            "simultaneously (1 = legacy single-symbol behavior)."
        ),
    )
    agent_memory_path: str = Field(
        default="data/agent_memory.json",
        description="JSON file with the agent's live performance memory.",
    )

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
        "bot_rsi_buy_max",
        "bot_rsi_sell_min",
        "bot_min_sep_percent",
        "bot_atr_ref_percent",
        "bot_chop_atr_max",
        "bot_chop_sep_max",
        mode="before",
    )
    @classmethod
    def _parse_decimals(cls, value: object) -> Decimal:
        return _decimal_from_str(value)

    @model_validator(mode="after")
    def _validate_execution_safety(self) -> Settings:
        """Hard gates for testnet host allowlist and live triple opt-in."""
        if self.real_trading_enabled and self.execution_mode != "live":
            raise ValueError(
                "REAL_TRADING_ENABLED=true is only allowed with EXECUTION_MODE=live. "
                "Also set LIVE_TRADING_ACK=I_UNDERSTAND_RISK. "
                "Prefer EXECUTION_MODE=testnet for fake funds."
            )
        if self.execution_mode == "live":
            if not self.real_trading_enabled:
                raise ValueError(
                    "EXECUTION_MODE=live requires REAL_TRADING_ENABLED=true "
                    "(real money). Use testnet for practice."
                )
            if self.live_trading_ack != LIVE_ACK_REQUIRED:
                raise ValueError(
                    f"EXECUTION_MODE=live requires LIVE_TRADING_ACK={LIVE_ACK_REQUIRED}"
                )
            host = self._host_from_url(self.binance_live_base_url)
            if "testnet" in host or host not in {
                "api.binance.com",
                "api1.binance.com",
                "api2.binance.com",
                "api3.binance.com",
            }:
                raise ValueError(f"Live base URL host {host!r} is not allowlisted mainnet API.")
        if self.execution_mode == "testnet":
            host = self._host_from_url(self.binance_testnet_base_url)
            if host not in ALLOWED_TESTNET_HOSTS and not host.endswith("testnet.binance.vision"):
                raise ValueError(
                    f"Testnet base URL host {host!r} is not allowed. "
                    "Use https://testnet.binance.vision only."
                )
            if "api.binance.com" in self.binance_testnet_base_url.lower():
                raise ValueError("Mainnet api.binance.com cannot be used for testnet execution.")
        return self

    @staticmethod
    def _host_from_url(url: str) -> str:
        from urllib.parse import urlparse

        parsed = urlparse(url if "://" in url else f"https://{url}")
        return (parsed.hostname or "").lower()

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def is_testnet_mode(self) -> bool:
        return self.execution_mode == "testnet"

    @property
    def is_live_mode(self) -> bool:
        return self.execution_mode == "live"

    @property
    def live_orders_armed(self) -> bool:
        return (
            self.execution_mode == "live"
            and self.trading_enabled
            and self.real_trading_enabled
            and self.live_trading_ack == LIVE_ACK_REQUIRED
        )

    @property
    def market_data_base_url(self) -> str:
        """Public klines/price for charts (mainnet public, read-only)."""
        return self.binance_base_url.rstrip("/")

    def masked_dict(self) -> dict[str, Any]:
        """Return settings as a dict with secrets masked for safe logging."""
        secret_keys = {
            "telegram_bot_token",
            "telegram_chat_id",
            "binance_api_key",
            "binance_api_secret",
            "binance_live_api_key",
            "binance_live_api_secret",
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
