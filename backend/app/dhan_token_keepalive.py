"""Keeps the Dhan session alive without anyone opening the app, and tells the owner by Telegram when it cannot.

Dhan access tokens last about 24 h. A token generated on web.dhan.co can be renewed (RenewToken) while it is still valid: it is renewed once less than
RENEW_WITHIN is left, so an unbroken server keeps it alive indefinitely. A token from the app's login button (API-key consent) cannot be renewed at all
(DH-905), and an expired token of either kind cannot either: those need the owner, who gets one alert before expiry and one after. Read-only broker
calls; no order endpoint is involved.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.broker_adapters import BrokerReconnectRequired, dhan_token_renewable, jwt_expiry
from app.config import settings
from app.db import engine
from app.services import telegram

logger = logging.getLogger(__name__)
RENEW_WITHIN = timedelta(hours=12)
WARN_WITHIN = timedelta(hours=2)
CYCLE_SECONDS = 1800


def _when(moment: datetime) -> str:
    return moment.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%d %b %H:%M IST")


def _alert(db: Session, credential, tokens: dict[str, str], kind: str, expiry: datetime, text: str) -> None:
    """One Telegram message per kind and per token. The marker is kept with the credential, so a restart does not repeat it."""
    from app.api.brokers import encrypt_tokens
    marker = f"{kind}:{int(expiry.timestamp())}"
    sent = tokens.get("alerted", "").split(",")
    if marker in sent:
        return
    link = f" {settings.frontend_origin}/#brokers" if settings.frontend_origin.startswith("https://") else ""
    if telegram.send(text + link):
        tokens["alerted"] = ",".join([item for item in sent if item][-3:] + [marker])
        credential.encrypted_tokens = encrypt_tokens(tokens)
        db.commit()


def run_cycle(now: datetime | None = None) -> dict[str, int]:
    from app.api.brokers import decrypt_tokens, encrypt_tokens
    from app.broker_adapters import DhanAdapter
    from app.models import BrokerCredential
    now = now or datetime.now(timezone.utc)
    summary = {"checked": 0, "renewed": 0, "needs_reconnect": 0, "failed": 0}
    with Session(engine) as db:
        for credential in db.scalars(select(BrokerCredential).where(BrokerCredential.broker == "dhan")):
            summary["checked"] += 1
            try:
                tokens = decrypt_tokens(credential.encrypted_tokens)
                actual = jwt_expiry(tokens.get("access_token", ""))
                if actual is None:
                    continue
                stored = credential.expires_at if credential.expires_at.tzinfo else credential.expires_at.replace(tzinfo=timezone.utc)
                if min(actual, stored) <= now:          # past its own expiry, or already refused by Dhan
                    summary["needs_reconnect"] += 1
                    credential.expires_at = min(actual, stored)          # make the stored state honest: the session is over
                    db.commit()
                    logger.warning("Dhan session ended: reconnect Dhan in the app (an expired token cannot be renewed).")
                    _alert(db, credential, tokens, "expired", actual,
                           f"Nexus: Dhan connection expired ({_when(min(actual, stored))}). Dhan data is stopped until you reconnect.")
                    continue
                if not dhan_token_renewable(tokens["access_token"]):
                    if actual - now <= WARN_WITHIN:
                        _alert(db, credential, tokens, "expiring", actual,
                               f"Nexus: Dhan connection expires {_when(actual)} and this login type cannot be renewed. Reconnect, or paste a web.dhan.co token to stay connected.")
                    continue
                if actual - now > RENEW_WITHIN:
                    continue
                try:
                    renewed, expires_at = DhanAdapter().refresh_token(tokens)
                except Exception:
                    if actual - now <= WARN_WITHIN * 3:
                        _alert(db, credential, tokens, "renewal_failing", actual,
                               f"Nexus: Dhan renewal is failing and the connection expires {_when(actual)}. Paste a new web.dhan.co token.")
                    raise
                credential.encrypted_tokens = encrypt_tokens(renewed)
                credential.expires_at = expires_at
                db.commit()
                summary["renewed"] += 1
                logger.info("Dhan session renewed; valid until %s UTC", expires_at.strftime("%Y-%m-%d %H:%M"))
            except BrokerReconnectRequired:
                db.rollback()
                summary["needs_reconnect"] += 1
                logger.warning("Dhan refused the renewal: reconnect Dhan in the app.")
            except Exception as exc:  # noqa: BLE001 - one credential must never stop the loop
                db.rollback()
                summary["failed"] += 1
                logger.warning("Dhan session renewal failed error_class=%s", type(exc).__name__)
    return summary


async def dhan_token_keepalive_loop() -> None:
    await asyncio.sleep(45)
    while True:
        try:
            result = await asyncio.to_thread(run_cycle)
            if result["renewed"] or result["needs_reconnect"] or result["failed"]:
                logger.info("dhan_token_keepalive %s", result)
        except Exception as exc:  # noqa: BLE001
            logger.warning("dhan_token_keepalive_failed error_class=%s", type(exc).__name__)
        await asyncio.sleep(CYCLE_SECONDS)
