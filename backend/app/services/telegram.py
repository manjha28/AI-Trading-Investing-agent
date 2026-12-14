"""Owner alerts by Telegram. Off until TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set on the server. Never raises: an alert must not disturb the
action it reports. The token is part of Telegram's URL, so it is masked out of every log line."""
from __future__ import annotations

import html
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
    return _post({"text": text[:1000]}, transport)


MESSAGE_LIMIT = 3800        # Telegram allows 4096 characters a message; this leaves room for the <pre> wrapper and escaping


def send_lines(lines: list[str], *, header: str = "", monospace: bool = False, transport: httpx.BaseTransport | None = None) -> bool:
    """Send ``lines`` as one or more messages, split only between lines. With ``monospace`` the lines go in a <pre> block (HTML), so a table keeps its columns;
    the header is sent above the block in every part. True when every part was delivered."""
    chunks: list[list[str]] = [[]]
    size = 0
    for line in lines:
        line = line[:(MESSAGE_LIMIT - len(header)) // 6]                # an escaped character takes up to 6 (&quot;-sized), so even a worst-case line fits
        cost = len(html.escape(line, quote=False) if monospace else line) + 1
        if chunks[-1] and size + cost > MESSAGE_LIMIT - len(header):
            chunks.append([])
            size = 0
        chunks[-1].append(line)
        size += cost
    ok = True
    for n, chunk in enumerate(chunks, start=1):
        head = header + (f" ({n}/{len(chunks)})" if len(chunks) > 1 else "")
        if monospace:
            body = "\n".join(html.escape(x, quote=False) for x in chunk)
            ok = _post({"text": f"{html.escape(head, quote=False)}\n<pre>{body}</pre>" if head else f"<pre>{body}</pre>", "parse_mode": "HTML"}, transport) and ok
        else:
            ok = _post({"text": "\n".join(([head] if head else []) + chunk)}, transport) and ok
    return ok


def _post(message: dict, transport: httpx.BaseTransport | None) -> bool:
    if not configured() or (transport is None and os.environ.get("PYTEST_CURRENT_TEST")):
        return False
    try:
        with httpx.Client(timeout=5.0, transport=transport) as http:
            reply = http.post(f"https://api.telegram.org/bot{settings.telegram_bot_token.get_secret_value()}/sendMessage",
                              json={"chat_id": settings.telegram_chat_id, **message})
        if reply.is_success:
            return True
        logger.warning("telegram_send_failed status=%s", reply.status_code)
    except Exception as error:  # noqa: BLE001 - the error text can carry the URL, so only its class is logged
        logger.warning("telegram_send_failed error_class=%s", type(error).__name__)
    return False
