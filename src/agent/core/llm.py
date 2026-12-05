"""Standard OpenAI-compatible Chat Completions client backed by LangChain ChatOpenAI."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Event
from time import perf_counter
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

import httpx
import openai
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.tool import ToolCall
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_LLM_TIMEOUT_SECONDS = 120.0
# The OpenAI SDK retries 408/409/429/5xx and connection errors with exponential backoff
# (about 0.5s, 1s, ...). Gateways return a transient 503 when busy; one retry usually succeeds.
# A streamed reply is only retried before its first token arrives.
LLM_MAX_RETRIES = 2
# Reasoning models spend part of this budget thinking before they write; 2048 was too small:
# a long investigation used all of it on reasoning and returned an empty answer.
DEFAULT_LLM_MAX_OUTPUT_TOKENS = 8192

logger = logging.getLogger("business_coordinator.llm")


class LLMError(RuntimeError):
    """Raised when an LLM request fails or returns an invalid response."""


class StreamCancelledError(RuntimeError):
    """Raised cleanly when an active stream is aborted by client disconnect."""


class LLMClient(Protocol):
    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class LLMHealthStatus:
    """Structured connectivity status for primary and optional fallback LLM endpoints."""

    status: Literal["connected", "degraded_fallback", "error", "disabled", "unverified"]
    provider: str
    model: str | None
    fallback_model: str | None = None
    latency_ms: int | None = None
    checked_at: str = ""
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "provider": self.provider,
            "model": self.model,
            "fallback_model": self.fallback_model,
            "latency_ms": self.latency_ms,
            "checked_at": self.checked_at,
            "error": self.error,
        }


def _to_langchain_messages(messages: list[dict[str, Any]]) -> list[BaseMessage]:
    converted: list[BaseMessage] = []
    for item in messages:
        role = item.get("role")
        content = item.get("content")
        text = content if isinstance(content, str) else ""
        if role == "system":
            converted.append(SystemMessage(content=text))
        elif role == "user":
            converted.append(HumanMessage(content=text))
        elif role == "assistant":
            raw_calls = item.get("tool_calls") or []
            parsed_calls: list[ToolCall] = []
            for raw in raw_calls:
                func = raw.get("function") or {}
                raw_args = func.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        args = json.loads(raw_args)
                    except ValueError:
                        args = {}
                elif isinstance(raw_args, dict):
                    args = raw_args
                else:
                    args = {}
                parsed_calls.append(
                    ToolCall(
                        name=str(func.get("name") or ""),
                        args=args if isinstance(args, dict) else {},
                        id=str(raw.get("id") or ""),
                    )
                )
            converted.append(AIMessage(content=text, tool_calls=parsed_calls))
        elif role == "tool":
            converted.append(
                ToolMessage(
                    content=text,
                    tool_call_id=str(item.get("tool_call_id") or ""),
                )
            )
    return converted


def _normalize_usage(ai_message: AIMessage) -> dict[str, Any]:
    token_usage = ai_message.response_metadata.get("token_usage")
    if isinstance(token_usage, dict):
        cleaned = {str(key): value for key, value in token_usage.items() if value is not None}
        if cleaned:
            return cleaned
    usage_meta = ai_message.usage_metadata
    if isinstance(usage_meta, dict):
        return {str(key): value for key, value in usage_meta.items() if value is not None}
    return {}


def _extract_text_content(raw_content: Any) -> str:
    """Extract plain text from string or structured content blocks."""

    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for block in raw_content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        return "".join(parts)
    return ""


def _format_ai_message(ai_message: BaseMessage) -> dict[str, Any]:
    """Convert an AIMessage or accumulated AIMessageChunk into OpenAI-style dict."""

    # Step 1: Validate message type (AIMessageChunk inherits from AIMessage).
    if not isinstance(ai_message, AIMessage):
        raise LLMError("Invalid assistant message from LLM")

    # Step 2: Normalize parsed tool calls into OpenAI function-call schema.
    formatted_calls: list[dict[str, Any]] = []
    for call in ai_message.tool_calls:
        formatted_calls.append(
            {
                "id": str(call.get("id") or ""),
                "type": "function",
                "function": {
                    "name": str(call.get("name") or ""),
                    "arguments": json.dumps(call.get("args") or {}, ensure_ascii=False),
                },
            }
        )

    # Step 3: Preserve text content (returning None for pure tool-call turns when blank).
    raw_content = ai_message.content
    text_content = _extract_text_content(raw_content)
    content: Any = text_content if isinstance(raw_content, list) else raw_content
    if formatted_calls and (content == "" or content is None):
        content = None

    result: dict[str, Any] = {
        "role": "assistant",
        "content": content,
        "_usage": _normalize_usage(ai_message),
    }
    if formatted_calls:
        result["tool_calls"] = formatted_calls
    return result


class OpenAIClient:
    """OpenAI-compatible `/chat/completions` client powered by `ChatOpenAI` (LangSmith-ready)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_OPENAI_MODEL,
        base_url: str = DEFAULT_OPENAI_BASE_URL,
        timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS,
        max_output_tokens: int = DEFAULT_LLM_MAX_OUTPUT_TOKENS,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("OPENAI_API_KEY must not be empty")
        if not model or not model.strip():
            raise ValueError("OPENAI_MODEL must not be empty")
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Invalid OpenAI base URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("OpenAI base URL must not contain credentials or query parameters")
        if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Non-loopback OpenAI base URL requires HTTPS")
        if not 1 <= timeout_seconds <= 300:
            raise ValueError("LLM timeout must be between 1 and 300 seconds")

        stripped = base_url.rstrip("/")
        if stripped.endswith("/chat/completions"):
            self.url = stripped
            self._sdk_base_url = stripped[: -len("/chat/completions")]
        else:
            self._sdk_base_url = stripped
            self.url = f"{stripped}/chat/completions"

        self.api_key = api_key.strip()
        self.model = model.strip()
        self.timeout_seconds = timeout_seconds
        self._http_client = httpx.Client(follow_redirects=False, timeout=timeout_seconds)
        self._chat_model = ChatOpenAI(
            model=self.model,
            api_key=SecretStr(self.api_key),
            base_url=self._sdk_base_url,
            timeout=timeout_seconds,
            max_retries=LLM_MAX_RETRIES,
            max_completion_tokens=max_output_tokens,
            http_client=self._http_client,
        )

    def health_check(self, *, timeout_seconds: float = 5.0) -> LLMHealthStatus:
        """Probe GET /models without spending tokens to verify key & endpoint reachability."""

        checked_at = datetime.now(UTC).isoformat()
        started = perf_counter()
        models_url = f"{self._sdk_base_url}/models"
        try:
            # Step 1: Send a lightweight GET /models with redirects disabled.
            with httpx.Client(follow_redirects=False, timeout=timeout_seconds) as probe:
                response = probe.get(
                    models_url,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            latency_ms = int((perf_counter() - started) * 1000)

            # Step 2: Interpret HTTP status cleanly without ever exposing credentials.
            if 300 <= response.status_code < 400:
                return LLMHealthStatus(
                    status="error",
                    provider="openai",
                    model=self.model,
                    latency_ms=latency_ms,
                    checked_at=checked_at,
                    error="LLM redirects are not permitted",
                )
            if response.status_code in {401, 403}:
                return LLMHealthStatus(
                    status="error",
                    provider="openai",
                    model=self.model,
                    latency_ms=latency_ms,
                    checked_at=checked_at,
                    error=f"Authentication failed (HTTP {response.status_code}): check API key",
                )
            if response.status_code in {404, 405}:
                return LLMHealthStatus(
                    status="unverified",
                    provider="openai",
                    model=self.model,
                    latency_ms=latency_ms,
                    checked_at=checked_at,
                    error="Endpoint does not expose /models; will verify on first chat turn",
                )
            if response.status_code >= 400:
                return LLMHealthStatus(
                    status="error",
                    provider="openai",
                    model=self.model,
                    latency_ms=latency_ms,
                    checked_at=checked_at,
                    error=f"LLM health probe returned HTTP {response.status_code}",
                )

            # Step 3: Validate JSON body when available; treat 200 OK as connected.
            try:
                response.json()
            except ValueError:
                return LLMHealthStatus(
                    status="error",
                    provider="openai",
                    model=self.model,
                    latency_ms=latency_ms,
                    checked_at=checked_at,
                    error="LLM /models returned invalid JSON",
                )
            return LLMHealthStatus(
                status="connected",
                provider="openai",
                model=self.model,
                latency_ms=latency_ms,
                checked_at=checked_at,
            )
        except (httpx.HTTPError, TimeoutError, OSError):
            latency_ms = int((perf_counter() - started) * 1000)
            return LLMHealthStatus(
                status="error",
                provider="openai",
                model=self.model,
                latency_ms=latency_ms,
                checked_at=checked_at,
                error="LLM endpoint unreachable or timed out",
            )

    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        runnable = self._chat_model.bind_tools(tools) if tools else self._chat_model
        lc_messages = _to_langchain_messages(messages)
        try:
            ai_message = runnable.invoke(lc_messages)
        except openai.APIStatusError as exc:
            if 300 <= exc.status_code < 400:
                raise LLMError("LLM redirects are not permitted") from None
            raise LLMError(f"LLM API returned HTTP {exc.status_code}") from None
        except (
            openai.APIConnectionError,
            openai.APITimeoutError,
            httpx.HTTPError,
            TimeoutError,
            OSError,
        ) as exc:
            raise LLMError("LLM API unavailable or timed out") from exc
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError("Invalid LLM API response") from exc

        return _format_ai_message(ai_message)

    def close(self) -> None:
        """Close underlying HTTP connection pool gracefully on application shutdown."""

        self._http_client.close()

    def stream_complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: Callable[[str], None] | None = None,
        on_reset: Callable[[str], None] | None = None,
        cancel_event: Event | None = None,
    ) -> dict[str, Any]:
        """Stream token deltas to `on_token`, honoring cancellation and assembling tool calls."""

        _ = on_reset
        # Step 1: Prepare bound LangChain runnable and convert message history.
        runnable = self._chat_model.bind_tools(tools) if tools else self._chat_model
        lc_messages = _to_langchain_messages(messages)
        merged: AIMessageChunk | None = None

        # Step 2: Consume SSE chunks from ChatOpenAI, checking cancellation on each chunk.
        try:
            for chunk in runnable.stream(lc_messages):
                if cancel_event is not None and cancel_event.is_set():
                    raise StreamCancelledError("LLM stream cancelled")
                if isinstance(chunk, AIMessageChunk):
                    merged = chunk if merged is None else merged + chunk
                if on_token is not None:
                    delta = _extract_text_content(chunk.content)
                    if delta:
                        on_token(delta)
        except StreamCancelledError:
            raise
        except openai.APIStatusError as exc:
            if 300 <= exc.status_code < 400:
                raise LLMError("LLM redirects are not permitted") from None
            raise LLMError(f"LLM API returned HTTP {exc.status_code}") from None
        except (
            openai.APIConnectionError,
            openai.APITimeoutError,
            httpx.HTTPError,
            TimeoutError,
            OSError,
        ) as exc:
            raise LLMError("LLM API unavailable or timed out") from exc
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError("Invalid LLM API response") from exc

        # Step 3: Normalize the accumulated message (including merged tool_call_chunks).
        if merged is None:
            raise LLMError("Invalid assistant message from LLM")
        return _format_ai_message(merged)


class FallbackLLMClient:
    """Wrap a primary OpenAIClient with automatic failover to a secondary model/endpoint."""

    def __init__(self, primary: OpenAIClient, fallback: OpenAIClient) -> None:
        self.primary = primary
        self.fallback = fallback
        self.model = primary.model
        self.fallback_model = fallback.model

    def health_check(self, *, timeout_seconds: float = 5.0) -> LLMHealthStatus:
        """Probe primary first; fall back cleanly if primary fails while fallback is healthy."""

        primary_status = self.primary.health_check(timeout_seconds=timeout_seconds)
        if primary_status.status in {"connected", "unverified"}:
            return LLMHealthStatus(
                status=primary_status.status,
                provider=primary_status.provider,
                model=self.primary.model,
                fallback_model=self.fallback.model,
                latency_ms=primary_status.latency_ms,
                checked_at=primary_status.checked_at,
                error=primary_status.error,
            )

        fallback_status = self.fallback.health_check(timeout_seconds=timeout_seconds)
        if fallback_status.status in {"connected", "unverified"}:
            return LLMHealthStatus(
                status="degraded_fallback",
                provider="openai",
                model=self.primary.model,
                fallback_model=self.fallback.model,
                latency_ms=fallback_status.latency_ms,
                checked_at=fallback_status.checked_at,
                error=(
                    f"Primary failed ({primary_status.error}); fallback {self.fallback.model} ready"
                ),
            )

        return LLMHealthStatus(
            status="error",
            provider="openai",
            model=self.primary.model,
            fallback_model=self.fallback.model,
            latency_ms=primary_status.latency_ms,
            checked_at=primary_status.checked_at,
            error=(
                f"Primary ({primary_status.error}) and fallback ({fallback_status.error}) failed"
            ),
        )

    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Attempt completion on primary model and transparently fail over on LLMError."""

        try:
            return self.primary.complete(messages, tools)
        except LLMError as primary_exc:
            logger.warning(
                "Primary model %s failed (%s); switching to fallback model %s",
                self.primary.model,
                primary_exc,
                self.fallback.model,
            )
            result = self.fallback.complete(messages, tools)
            usage = dict(result.get("_usage") or {})
            usage["fallback_used"] = True
            usage["served_by_model"] = self.fallback.model
            usage["primary_error"] = str(primary_exc)
            result["_usage"] = usage
            return result

    def close(self) -> None:
        """Close both primary and fallback OpenAI HTTP clients cleanly."""

        self.primary.close()
        self.fallback.close()

    def stream_complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: Callable[[str], None] | None = None,
        on_reset: Callable[[str], None] | None = None,
        cancel_event: Event | None = None,
    ) -> dict[str, Any]:
        """Stream on primary; emit `on_reset` before fallback if tokens already streamed."""

        emitted_any = False

        def _tracked_token(delta: str) -> None:
            nonlocal emitted_any
            if delta:
                emitted_any = True
                if on_token is not None:
                    on_token(delta)

        try:
            return self.primary.stream_complete(
                messages,
                tools,
                on_token=_tracked_token,
                cancel_event=cancel_event,
            )
        except StreamCancelledError:
            raise
        except LLMError as primary_exc:
            if cancel_event is not None and cancel_event.is_set():
                raise StreamCancelledError("LLM stream cancelled") from primary_exc
            logger.warning(
                "Primary model %s failed (%s); switching to fallback model %s",
                self.primary.model,
                primary_exc,
                self.fallback.model,
            )
            # Clear partial primary output on the UI side before re-streaming from fallback.
            if emitted_any and on_reset is not None:
                on_reset("fallback_retry")
            result = self.fallback.stream_complete(
                messages,
                tools,
                on_token=on_token,
                cancel_event=cancel_event,
            )
            usage = dict(result.get("_usage") or {})
            usage["fallback_used"] = True
            usage["served_by_model"] = self.fallback.model
            usage["primary_error"] = str(primary_exc)
            result["_usage"] = usage
            return result


def load_llm_client_from_env(
    environ: Mapping[str, str] | None = None,
) -> OpenAIClient | FallbackLLMClient | None:
    """Build primary (and optional fallback) OpenAIClient from environment variables."""

    env = os.environ if environ is None else environ
    api_key = env.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return None
    base_url = (
        env.get("OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL).strip() or DEFAULT_OPENAI_BASE_URL
    )
    model = env.get("OPENAI_MODEL", DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL
    raw_timeout = env.get("LLM_TIMEOUT_SECONDS", str(DEFAULT_LLM_TIMEOUT_SECONDS)).strip()
    timeout_seconds = float(raw_timeout) if raw_timeout else DEFAULT_LLM_TIMEOUT_SECONDS
    raw_tokens = env.get("LLM_MAX_OUTPUT_TOKENS", "").strip()
    max_output_tokens = int(raw_tokens) if raw_tokens else DEFAULT_LLM_MAX_OUTPUT_TOKENS

    primary = OpenAIClient(
        api_key=api_key,
        model=model,
        base_url=base_url,
        timeout_seconds=timeout_seconds,
        max_output_tokens=max_output_tokens,
    )
    fallback_model = env.get("OPENAI_FALLBACK_MODEL", "").strip()
    if not fallback_model:
        return primary

    fallback_base = env.get("OPENAI_FALLBACK_BASE_URL", "").strip() or base_url
    fallback_key = env.get("OPENAI_FALLBACK_API_KEY", "").strip() or api_key
    fallback = OpenAIClient(
        api_key=fallback_key,
        model=fallback_model,
        base_url=fallback_base,
        timeout_seconds=timeout_seconds,
        max_output_tokens=max_output_tokens,
    )
    return FallbackLLMClient(primary, fallback)
