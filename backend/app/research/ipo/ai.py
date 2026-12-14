"""The AI reader the IPO analyser may ask: Gemini. The code reader always reads first; the AI reader only fills what
the code missed, and every answer it gives is checked against the page text by code before it is used (see reader.py,
extract.py).

Calls are paced at least IPO_AI_MIN_INTERVAL_SECONDS apart (one in-process limiter shared by every caller), and a
rate limit or a transient provider error is retried with backoff before giving up, so a document's many sequential
questions do not burst past Gemini's shared per-minute quota and exhaust it mid-read."""
from __future__ import annotations

import logging
import random
import threading
import time
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

# Rate limits usually clear within the provider's quota window, so a 429 gets patient, spaced-out retries; a 5xx or
# network hiccup is usually gone in seconds, so it gets the original, shorter retry schedule.
_RATE_LIMIT_BACKOFF_S = (10.0, 25.0, 45.0)
_TRANSIENT_BACKOFF_S = (2.0, 5.0)
_RETRYABLE = {"ai_rate_limited", "ai_provider_overloaded", "ai_timeout", "ai_unreachable", "ai_provider_timeout", "ai_provider_internal_error"}
_sleep = time.sleep

_pace_lock = threading.Lock()
_last_call_at = 0.0
_used: set[str] = set()               # "gemini:<model>" once a call has answered since the last reset (a document read resets it)


class AiUnavailable(Exception):
    """The AI reader could not answer (not set up, or the call still failed after retrying)."""


def available() -> bool:
    from app.services import ai_analyst
    return bool(settings.ai_enabled and settings.ipo_ai_reader_enabled and settings.gemini_api_key is not None and ai_analyst.configured_model())


def reset_used() -> None:
    _used.clear()


def used_label() -> str | None:
    """The "gemini:<model>" label once something has answered since the last reset, else None."""
    return "+".join(sorted(_used)) or None


def label_for(name: str = "gemini") -> str:
    from app.services import ai_analyst
    return f"gemini:{ai_analyst.configured_model()}"


def providers() -> list[str]:
    """Kept for callers that ask which provider answered; there is only ever one."""
    return ["gemini"] if available() else []


def _pace() -> None:
    """Waits so this call starts at least IPO_AI_MIN_INTERVAL_SECONDS after the last one returned."""
    global _last_call_at
    with _pace_lock:
        wait = _last_call_at + float(settings.ipo_ai_min_interval_seconds) - time.monotonic()
        if wait > 0:
            _sleep(wait)
        _last_call_at = time.monotonic()


def call(payload: dict[str, Any]) -> dict[str, Any]:
    """Calls Gemini, paced, retrying a rate limit or other transient failure with backoff. Raises AiUnavailable when
    it is not set up, or still fails after retrying."""
    from app.services import ai_analyst
    from app.services.ai_analyst import AiAnalysisError
    if not available():
        raise AiUnavailable("No AI reader is set up (AI_ENABLED, IPO_AI_READER_ENABLED, GEMINI_API_KEY or GEMINI_MODEL missing).")
    model = ai_analyst.configured_model() or ""
    rate_attempt = transient_attempt = 0
    while True:
        _pace()
        try:
            body = ai_analyst._call_gemini(model, payload, settings.gemini_api_key.get_secret_value(), float(settings.gemini_timeout_seconds))  # type: ignore[union-attr]
            _used.add(label_for())
            return body
        except AiAnalysisError as exc:
            if exc.code == "ai_rate_limited" and rate_attempt < len(_RATE_LIMIT_BACKOFF_S):
                logger.info("ipo_ai_rate_limited retry=%d", rate_attempt + 1)
                _sleep(_RATE_LIMIT_BACKOFF_S[rate_attempt] + random.uniform(0, 3))
                rate_attempt += 1
                continue
            if exc.code in _RETRYABLE and exc.code != "ai_rate_limited" and transient_attempt < len(_TRANSIENT_BACKOFF_S):
                _sleep(_TRANSIENT_BACKOFF_S[transient_attempt] + random.uniform(0, 1))
                transient_attempt += 1
                continue
            raise AiUnavailable(str(exc)) from exc
