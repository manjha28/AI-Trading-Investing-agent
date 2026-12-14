"""The AI readers the IPO analyser may ask: Gemini, then ModelScope (an OpenAI-compatible endpoint serving Qwen models)
when Gemini is not set up or still fails after retrying. The code reader always reads first; the AI reader only fills what
the code missed, and every answer it gives is checked against the page text by code before it is used (see reader.py,
extract.py).

Calls are paced at least IPO_AI_MIN_INTERVAL_SECONDS apart (one in-process limiter shared by every caller), and a
rate limit or a transient provider error is retried with backoff before giving up, so a document's many sequential
questions do not burst past Gemini's shared per-minute quota and exhaust it mid-read."""
from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from typing import Any

import httpx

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
_used: set[str] = set()               # "provider:<model>" once a call has answered since the last reset (a document read resets it)


class AiUnavailable(Exception):
    """The AI reader could not answer (not set up, or the call still failed after retrying)."""


def _gemini_ready() -> bool:
    from app.services import ai_analyst
    return settings.gemini_api_key is not None and bool(ai_analyst.configured_model())


def _modelscope_ready() -> bool:
    return (settings.modelscope_api_key is not None and bool((settings.modelscope_model or "").strip())
            and settings.modelscope_base_url.startswith("https://"))


_READY = {"gemini": _gemini_ready, "modelscope": _modelscope_ready}


def order() -> list[str]:
    """IPO_AI_ORDER as known provider names, in order, without repeats (default: gemini, then modelscope)."""
    out: list[str] = []
    for name in (settings.ipo_ai_order or "").split(","):
        name = name.strip().lower()
        if name in _READY and name not in out:
            out.append(name)
    return out or ["gemini", "modelscope"]


def providers() -> list[str]:
    """The providers that are set up, in the order they are tried."""
    if not (settings.ai_enabled and settings.ipo_ai_reader_enabled):
        return []
    return [n for n in order() if _READY[n]()]


def available() -> bool:
    return bool(providers())


def reset_used() -> None:
    _used.clear()


def used_label() -> str | None:
    """The provider:model labels that answered since the last reset, e.g. "gemini:gemini-2.5-flash+modelscope:Qwen/…"."""
    return "+".join(sorted(_used)) or None


def label_for(name: str = "gemini") -> str:
    from app.services import ai_analyst
    if name == "modelscope":
        return f"modelscope:{settings.modelscope_model.strip()}"
    return f"gemini:{ai_analyst.configured_model()}"


def _pace() -> None:
    """Waits so this call starts at least IPO_AI_MIN_INTERVAL_SECONDS after the last one returned."""
    global _last_call_at
    with _pace_lock:
        wait = _last_call_at + float(settings.ipo_ai_min_interval_seconds) - time.monotonic()
        if wait > 0:
            _sleep(wait)
        _last_call_at = time.monotonic()


def call(payload: dict[str, Any]) -> dict[str, Any]:
    """Asks each set-up provider in IPO_AI_ORDER, paced, retrying a rate limit or other transient failure with backoff,
    and moves on to the next provider when one still fails. Every provider's answer comes back in Gemini's shape.
    Raises AiUnavailable when none is set up, or all still fail."""
    names = providers()
    if not names:
        raise AiUnavailable("No AI reader is set up (AI_ENABLED, IPO_AI_READER_ENABLED, and GEMINI_API_KEY with GEMINI_MODEL or MODELSCOPE_API_KEY).")
    last: AiUnavailable | None = None
    for name in names:
        try:
            body = _with_retries(name, payload)
            _used.add(label_for(name))
            return body
        except AiUnavailable as exc:
            logger.info("ipo_ai_provider_failed provider=%s next=%s", name, "yes" if name != names[-1] else "no")
            last = exc
    raise last or AiUnavailable("No AI reader answered.")


def _with_retries(name: str, payload: dict[str, Any]) -> dict[str, Any]:
    from app.services.ai_analyst import AiAnalysisError
    rate_attempt = transient_attempt = 0
    while True:
        _pace()
        try:
            return _call_gemini(payload) if name == "gemini" else _call_modelscope(payload)
        except AiAnalysisError as exc:
            if exc.code == "ai_rate_limited" and rate_attempt < len(_RATE_LIMIT_BACKOFF_S):
                logger.info("ipo_ai_rate_limited provider=%s retry=%d", name, rate_attempt + 1)
                _sleep(_RATE_LIMIT_BACKOFF_S[rate_attempt] + random.uniform(0, 3))
                rate_attempt += 1
                continue
            if exc.code in _RETRYABLE and exc.code != "ai_rate_limited" and transient_attempt < len(_TRANSIENT_BACKOFF_S):
                _sleep(_TRANSIENT_BACKOFF_S[transient_attempt] + random.uniform(0, 1))
                transient_attempt += 1
                continue
            raise AiUnavailable(str(exc)) from exc


def _call_gemini(payload: dict[str, Any]) -> dict[str, Any]:
    from app.services import ai_analyst
    return ai_analyst._call_gemini(ai_analyst.configured_model() or "", payload, settings.gemini_api_key.get_secret_value(),  # type: ignore[union-attr]
                                   float(settings.gemini_timeout_seconds))


def _plain_schema(node: Any) -> Any:
    """Gemini's schema written back as plain JSON schema for the prompt (nullable flag to a type list)."""
    if isinstance(node, list):
        return [_plain_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: _plain_schema(v) for k, v in node.items() if k != "nullable"}
    if node.get("nullable") and isinstance(node.get("type"), str):
        out["type"] = [node["type"].lower(), "null"]
    elif isinstance(out.get("type"), str):
        out["type"] = out["type"].lower()
    return out


def chat_request(payload: dict[str, Any], model: str) -> dict[str, Any]:
    """The Gemini-shaped request as an OpenAI-style chat request: the schema goes into the system message, because
    not every model behind an OpenAI-compatible endpoint takes a response schema."""
    gen = payload.get("generationConfig") or {}
    system = " ".join(p.get("text", "") for p in ((payload.get("systemInstruction") or {}).get("parts") or []))
    schema = gen.get("responseSchema")
    if schema:
        system += ("\nReply with one JSON object only, no other text, that matches this JSON schema:\n"
                   + json.dumps(_plain_schema(schema), separators=(",", ":")))
    user = "\n".join(p.get("text", "") for c in payload.get("contents") or [] for p in c.get("parts") or [])
    request: dict[str, Any] = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                               "temperature": float(gen.get("temperature", 0.0)), "max_tokens": int(gen.get("maxOutputTokens") or 4096),
                               "stream": False}
    if "instruct" not in model.lower():
        request["enable_thinking"] = False                   # Qwen3 hybrid models think by default, which a non-streamed call refuses
    return request


_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")
_THINK = re.compile(r"<think>.*?</think>", re.S)


def chat_answer(body: dict[str, Any], who: str = "ModelScope") -> dict[str, Any]:
    """An OpenAI-style chat answer in Gemini's shape (thinking and code fences removed)."""
    from app.services.ai_analyst import AiAnalysisError
    try:
        choice = (body.get("choices") or [])[0]
        text = str((choice.get("message") or {}).get("content") or "")
    except (IndexError, AttributeError, TypeError) as exc:
        raise AiAnalysisError("ai_invalid_response", f"{who}'s answer had no choice.", 502) from exc
    if choice.get("finish_reason") in {"content_filter", "sensitive"}:
        raise AiAnalysisError("ai_refused", f"{who} stopped the answer ({choice.get('finish_reason')}).", 502)
    text = _FENCE.sub("", _THINK.sub("", text).strip())
    reason = {"stop": "STOP", "length": "MAX_TOKENS"}.get(str(choice.get("finish_reason") or ""), str(choice.get("finish_reason") or ""))
    return {"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": reason}]}


def _call_modelscope(payload: dict[str, Any]) -> dict[str, Any]:
    """The only place the ModelScope key is used: it travels in a header, never in the URL, payload, logs or errors."""
    from app.services.ai_analyst import AiAnalysisError
    model = settings.modelscope_model.strip()
    request = chat_request(payload, model)
    started = time.monotonic()
    timeout = float(settings.modelscope_timeout_seconds)

    def log(outcome: str, **extra: Any) -> None:
        logger.info("modelscope_call model=%s outcome=%s duration_ms=%d %s", model, outcome, (time.monotonic() - started) * 1000,
                    " ".join(f"{k}={v}" for k, v in extra.items()))
    try:
        response = httpx.post(settings.modelscope_base_url.rstrip("/") + "/chat/completions", json=request, timeout=timeout, trust_env=False,
                              headers={"Authorization": f"Bearer {settings.modelscope_api_key.get_secret_value()}",  # type: ignore[union-attr]
                                       "Content-Type": "application/json"})
    except httpx.TimeoutException as exc:
        log("backend_timeout")
        raise AiAnalysisError("ai_timeout", f"ModelScope did not answer within {int(timeout)} s.", 504) from exc
    except httpx.HTTPError as exc:
        log("network_error", error_class=type(exc).__name__)
        raise AiAnalysisError("ai_unreachable", "Could not reach ModelScope.", 502) from exc
    status = response.status_code
    if status >= 400:
        log("http_error", http_status=status)
        if status in {401, 403}:
            raise AiAnalysisError("ai_auth_failed", f"ModelScope refused the key (HTTP {status}). Check MODELSCOPE_API_KEY.", 502)
        if status == 429:
            raise AiAnalysisError("ai_rate_limited", "ModelScope's rate limit or daily quota was reached (HTTP 429).", 429)
        if status == 404:
            raise AiAnalysisError("ai_model_unavailable", f"ModelScope model '{model}' is not available (HTTP 404). Check MODELSCOPE_MODEL.", 502)
        if status >= 500:
            raise AiAnalysisError("ai_provider_overloaded", f"ModelScope returned HTTP {status}.", 503)
        raise AiAnalysisError("ai_provider_error", f"ModelScope returned HTTP {status}.", 502)
    log("ok", http_status=status)
    try:
        return chat_answer(response.json())
    except ValueError as exc:
        raise AiAnalysisError("ai_invalid_response", "ModelScope returned a non-JSON response.", 502) from exc
