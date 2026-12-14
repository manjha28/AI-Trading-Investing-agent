"""The AI readers the IPO analyser may ask, in order: Gemini, then Z.ai (GLM), or the order set in IPO_AI_ORDER. The code reader always reads first; an AI
reader only fills what the code missed, and every answer it gives is checked against the page text by code before it is used (see reader.py, extract.py).

Requests are built in Gemini's shape (systemInstruction, contents, generationConfig with a response schema) and answers come back in Gemini's shape
(candidates[0].content.parts[0].text), so the callers are the same whichever provider answered. A provider whose quota or key fails is skipped for an hour,
so a read does not wait on it call after call."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

COOL_OFF_S = 3600                     # a provider whose quota ran out (or whose key was refused) is skipped this long
_cooled: dict[str, float] = {}
_used: set[str] = set()               # provider:model labels that answered since the last reset (a document read resets it)
_RETRY_NEXT = {"ai_rate_limited", "ai_auth_failed", "ai_model_unavailable", "ai_provider_precondition", "ai_provider_overloaded", "ai_timeout",
               "ai_unreachable", "ai_provider_timeout", "ai_provider_internal_error", "ai_provider_error"}
_COOL = {"ai_rate_limited", "ai_auth_failed", "ai_model_unavailable", "ai_provider_precondition"}
_ZAI_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,55}$")


class AiUnavailable(Exception):
    """No AI reader could answer (none set up, or every one failed)."""


def _gemini_ready() -> bool:
    from app.services import ai_analyst
    return settings.gemini_api_key is not None and bool(ai_analyst.configured_model())


def _zai_ready() -> bool:
    return settings.zai_api_key is not None and bool(_ZAI_MODEL.fullmatch((settings.zai_model or "").strip())) and settings.zai_base_url.startswith("https://")


_READY = {"gemini": _gemini_ready, "zai": _zai_ready}


def order() -> list[str]:
    names = [n.strip().lower().replace("z.ai", "zai") for n in (settings.ipo_ai_order or "").split(",")]
    out = [n for n in dict.fromkeys(names) if n in _READY]
    return out or ["gemini", "zai"]


def providers() -> list[str]:
    """Providers set up (key and model), in the order tried."""
    return [n for n in order() if _READY[n]()]


def available() -> bool:
    return bool(settings.ai_enabled and settings.ipo_ai_reader_enabled and providers())


def reset_used() -> None:
    _used.clear()


def used_label() -> str | None:
    """The provider:model labels that answered since the last reset, e.g. "gemini:gemini-2.5-flash+zai:glm-5.3-flash"."""
    return "+".join(sorted(_used)) or None


def label_for(name: str) -> str:
    from app.services import ai_analyst
    return f"gemini:{ai_analyst.configured_model()}" if name == "gemini" else f"zai:{settings.zai_model.strip()}"


def call(payload: dict[str, Any]) -> dict[str, Any]:
    """Asks the first provider that can answer. Raises AiUnavailable when none could."""
    from app.services.ai_analyst import AiAnalysisError
    now = time.monotonic()
    last: Exception | None = None
    for name in providers():
        if _cooled.get(name, 0.0) > now:
            continue
        try:
            body = _call_gemini(payload) if name == "gemini" else _call_zai(payload)
            _used.add(label_for(name))
            return body
        except AiAnalysisError as exc:
            last = exc
            if exc.code in _COOL:
                _cooled[name] = now + COOL_OFF_S
                logger.info("ipo_ai_provider_cooled provider=%s code=%s", name, exc.code)
            if exc.code not in _RETRY_NEXT:
                raise
    raise AiUnavailable(str(last) if last else "No AI reader is set up or every one is resting after a quota error.")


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
        out["type"] = [node["type"], "null"]
    return out


def zai_request(payload: dict[str, Any]) -> dict[str, Any]:
    """The Gemini-shaped request as a Z.ai chat request: the schema goes into the system message (Z.ai's JSON mode takes no schema)."""
    gen = payload.get("generationConfig") or {}
    system = " ".join(p.get("text", "") for p in ((payload.get("systemInstruction") or {}).get("parts") or []))
    schema = gen.get("responseSchema")
    if schema:
        system += ("\nReply with one JSON object only, no other text, that matches this JSON schema:\n"
                   + json.dumps(_plain_schema(schema), separators=(",", ":")))
    user = "\n".join(p.get("text", "") for c in payload.get("contents") or [] for p in c.get("parts") or [])
    return {"model": settings.zai_model.strip(), "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": float(gen.get("temperature", 0.0)), "max_tokens": int(gen.get("maxOutputTokens") or 4096),
            "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"}, "stream": False}


_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


def zai_answer(body: dict[str, Any]) -> dict[str, Any]:
    """Z.ai's chat answer in Gemini's shape."""
    from app.services.ai_analyst import AiAnalysisError
    try:
        choice = (body.get("choices") or [])[0]
        text = str((choice.get("message") or {}).get("content") or "")
    except (IndexError, AttributeError, TypeError) as exc:
        raise AiAnalysisError("ai_invalid_response", "Z.ai's answer had no choice.", 502) from exc
    if choice.get("finish_reason") in {"sensitive", "network_error"}:
        raise AiAnalysisError("ai_provider_error", f"Z.ai stopped the answer ({choice.get('finish_reason')}).", 502)
    return {"candidates": [{"content": {"parts": [{"text": _FENCE.sub("", text)}]}, "finishReason": str(choice.get("finish_reason") or "")}]}


def _call_zai(payload: dict[str, Any]) -> dict[str, Any]:
    """The only place the Z.ai key is used: it travels in a header, never in the URL, payload, logs or errors."""
    from app.services.ai_analyst import AiAnalysisError
    model = settings.zai_model.strip()
    request = zai_request(payload)
    started = time.monotonic()
    timeout = float(settings.zai_timeout_seconds)

    def log(outcome: str, **extra: Any) -> None:
        logger.info("zai_call model=%s outcome=%s duration_ms=%d %s", model, outcome, (time.monotonic() - started) * 1000,
                    " ".join(f"{k}={v}" for k, v in extra.items()))
    try:
        response = httpx.post(settings.zai_base_url.rstrip("/") + "/chat/completions", json=request, timeout=timeout, trust_env=False,
                              headers={"Authorization": f"Bearer {settings.zai_api_key.get_secret_value()}", "Content-Type": "application/json",  # type: ignore[union-attr]
                                       "Accept-Language": "en-US,en"})
    except httpx.TimeoutException as exc:
        log("backend_timeout")
        raise AiAnalysisError("ai_timeout", f"Z.ai did not answer within {int(timeout)} s.", 504) from exc
    except httpx.HTTPError as exc:
        log("network_error", error_class=type(exc).__name__)
        raise AiAnalysisError("ai_unreachable", "Could not reach Z.ai.", 502) from exc
    status = response.status_code
    if status >= 400:
        try:
            err = response.json().get("error") or {}
            code = str(err.get("code") or "")
        except (ValueError, AttributeError):
            code = ""
        log("http_error", http_status=status, zai_code=code or "-")
        if status in {401, 403}:
            raise AiAnalysisError("ai_auth_failed", f"Z.ai refused the key (HTTP {status}). Check ZAI_API_KEY.", 502)
        if status == 429 or code in {"1113", "1302", "1303", "1304", "1305", "1308", "1309", "1310"}:
            raise AiAnalysisError("ai_rate_limited", f"Z.ai's rate limit, quota or balance was reached (HTTP {status}, code {code or '-'}).", 429)
        if status == 404 or code in {"1211", "1220"}:
            raise AiAnalysisError("ai_model_unavailable", f"Z.ai model '{model}' is not available to this key (HTTP {status}). Check ZAI_MODEL.", 502)
        if status >= 500:
            raise AiAnalysisError("ai_provider_overloaded", f"Z.ai returned HTTP {status}.", 503)
        raise AiAnalysisError("ai_provider_error", f"Z.ai returned HTTP {status} (code {code or '-'}).", 502)
    log("ok", http_status=status)
    try:
        return zai_answer(response.json())
    except ValueError as exc:
        raise AiAnalysisError("ai_invalid_response", "Z.ai returned a non-JSON response.", 502) from exc
