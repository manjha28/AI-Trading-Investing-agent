"""Owner alerts by Telegram. Off until TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set on the server. Never raises: an alert must not disturb the
action it reports. The token is part of Telegram's URL, so it is masked out of every log line."""
from __future__ import annotations

import logging
import os
import re

import httpx

from app.config import settings

logger = logging.getLogger("telegram")


class _Mask(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if "api.telegram.org/bot" in text:
            record.msg, record.args = re.sub(r"(api\.telegram\.org/bot)[^/\s\"']+", r"\1***", text), ()
        return True


logging.getLogger("httpx").addFilter(_Mask())


def configured() -> bool:
    return bool(settings.telegram_bot_token and settings.telegram_chat_id)


def send(text: str, *, transport: httpx.BaseTransport | None = None) -> bool:
    if not configured() or (transport is None and os.environ.get("PYTEST_CURRENT_TEST")):
        return False
    try:
        with httpx.Client(timeout=5.0, transport=transport) as http:
            reply = http.post(f"https://api.telegram.org/bot{settings.telegram_bot_token.get_secret_value()}/sendMessage",
                              json={"chat_id": settings.telegram_chat_id, "text": text[:1000]})
        if reply.is_success:
            return True
        logger.warning("telegram_send_failed status=%s", reply.status_code)
    except Exception as error:  # noqa: BLE001 - the error text can carry the URL, so only its class is logged
        logger.warning("telegram_send_failed error_class=%s", type(error).__name__)
    return False
