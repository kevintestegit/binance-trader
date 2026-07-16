"""Optional Telegram notifications (paper events only)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

from app.config.logging import get_logger

if TYPE_CHECKING:
    from app.config.settings import Settings

logger = get_logger(__name__)


class TelegramNotifier:
    """Sends messages via Telegram Bot API when enabled and configured."""

    def __init__(
        self,
        enabled: bool = False,
        bot_token: str = "",
        chat_id: str = "",
        timeout: float = 15.0,
    ) -> None:
        self.enabled = enabled and bool(bot_token) and bool(chat_id)
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.timeout = timeout

    @classmethod
    def from_settings(cls, settings: Settings) -> TelegramNotifier:
        return cls(
            enabled=settings.telegram_enabled,
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
        )

    async def send(self, text: str) -> bool:
        if not self.enabled:
            logger.debug("Telegram disabled; skip: %s", text[:80])
            return False

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text[:4000],
            "disable_web_page_preview": True,
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, json=payload)
                response.raise_for_status()
            return True
        except Exception as exc:
            logger.warning("Telegram send failed: %s", exc)
            return False
