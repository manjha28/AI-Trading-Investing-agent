"""Keeps the Dhan session alive without anyone opening the app, and tells the owner by Telegram when it cannot.

Dhan access tokens last about 24 h. A token generated on web.dhan.co can be renewed (RenewToken) while it is still valid: it is renewed once less than
RENEW_WITHIN is left, so an unbroken server keeps it alive indefinitely. A token from the app's login button (API-key consent) cannot be renewed at all
(DH-905), and an expired token of either kind cannot either.

When the owner has turned on hands-free login (MPIN and TOTP secret, stored encrypted; approved 1 Dec 2026), a new token is generated instead,
before the old one expires or as soon as Dhan has refused it. Without it, or if it stops working, the owner is told by Telegram. Dhan locks accounts
on repeated wrong details, so after MAX_REFUSALS refusals it is not tried again until the owner saves the details afresh. No order endpoint is involved.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.broker_adapters import BrokerReconnectRequired, dhan_pin_login, dhan_token_renewable, jwt_expiry
from app.config import settings
from app.db import engine
from app.services import telegram

logger = logging.getLogger(__name__)
RENEW_WITHIN = timedelta(hours=12)
WARN_WITHIN = timedelta(hours=2)
CYCLE_SECONDS = 300
LOGIN_SPACING = timedelta(minutes=10)
MAX_REFUSALS = 2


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


def _auto_login(db: Session, credential, tokens: dict[str, str], now: datetime, expiry: datetime, dead: bool) -> bool:
    """True when this cycle needs nothing more: a new token is stored, or an attempt was made too recently to repeat."""
    from app.api.brokers import encrypt_tokens
    if int(tokens.get("login_refusals", "0")) >= MAX_REFUSALS:
        return False
    if now.timestamp() - float(tokens.get("login_tried", "0")) < LOGIN_SPACING.total_seconds():
        return True
    tokens["login_tried"] = str(now.timestamp())
    try:
        token, expires_at = dhan_pin_login(tokens["client_id"], tokens["login_pin"], tokens["totp_secret"])
    except BrokerReconnectRequired:
        tokens["login_refusals"] = str(int(tokens.get("login_refusals", "0")) + 1)
        credential.encrypted_tokens = encrypt_tokens(tokens)
        db.commit()
        logger.warning("Dhan refused the automatic login.")
        if int(tokens["login_refusals"]) >= MAX_REFUSALS:
            _alert(db, credential, tokens, "login_refused", expiry,
                   "Nexus: Dhan refused the automatic login twice, so it is switched off to avoid locking your account. Save your MPIN and TOTP key again.")
        return True
    except Exception as error:          # transient: network, rate limit, Dhan down
        credential.encrypted_tokens = encrypt_tokens(tokens)
        db.commit()
        logger.warning("Dhan automatic login failed error_class=%s", type(error).__name__)
        if dead:
            _alert(db, credential, tokens, "login_failing", expiry, "Nexus: Dhan connection has ended and automatic login is failing. It keeps retrying.")
        return True
    tokens.pop("login_refusals", None)
    tokens["access_token"] = token
    credential.encrypted_tokens = encrypt_tokens(tokens)
    credential.expires_at = expires_at
    db.commit()
    from app.api.market_data import reset_provider_circuit_breaker
    reset_provider_circuit_breaker("dhan")
    logger.info("Dhan automatic login done; valid until %s UTC", expires_at.strftime("%Y-%m-%d %H:%M"))
    return True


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
                auto = bool(tokens.get("login_pin") and tokens.get("totp_secret"))
                if min(actual, stored) <= now:          # past its own expiry, or already refused by Dhan
                    credential.expires_at = min(actual, stored)          # make the stored state honest: the session is over
                    db.commit()
                    if auto and _auto_login(db, credential, tokens, now, actual, True):
                        summary["renewed"] += jwt_expiry(tokens["access_token"]) != actual
                        continue
                    summary["needs_reconnect"] += 1
                    logger.warning("Dhan session ended: reconnect Dhan in the app (an expired token cannot be renewed).")
                    _alert(db, credential, tokens, "expired", actual,
                           f"Nexus: Dhan connection expired ({_when(min(actual, stored))}). Dhan data is stopped until you reconnect.")
                    continue
                if not dhan_token_renewable(tokens["access_token"]):
                    if actual - now <= WARN_WITHIN:
                        if auto and _auto_login(db, credential, tokens, now, actual, False):
                            summary["renewed"] += jwt_expiry(tokens["access_token"]) != actual
                            continue
                        _alert(db, credential, tokens, "expiring", actual,
                               f"Nexus: Dhan connection expires {_when(actual)} and this login type cannot be renewed. Reconnect, or paste a web.dhan.co token to stay connected.")
                    continue
                if actual - now > RENEW_WITHIN:
                    continue
                try:
                    renewed, expires_at = DhanAdapter().refresh_token(tokens)
                except Exception:
                    if auto and actual - now <= WARN_WITHIN and _auto_login(db, credential, tokens, now, actual, False):
                        continue
                    if not auto and actual - now <= WARN_WITHIN * 3:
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
