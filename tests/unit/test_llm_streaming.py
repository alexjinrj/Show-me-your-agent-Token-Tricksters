from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from typing import Any

import pytest

from agent.core.llm import FallbackLLMClient, LLMError, OpenAIClient, StreamCancelledError


def _serve_sse(
    chunks_per_request: list[list[dict[str, Any]]],
) -> tuple[ThreadingHTTPServer, Thread]:
    state = {"count": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            idx = min(state["count"], len(chunks_per_request) - 1)
            state["count"] += 1
            frames = chunks_per_request[idx]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for payload in frames:
                line = f"data: {json.dumps(payload)}\n\n".encode()
                self.wfile.write(line)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_openai_client_stream_complete_assembles_tokens_and_tool_calls() -> None:
    frames = [
        [
            {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Checking "}}],
            },
            {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"content": "stock now."}}],
            },
            {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_abc",
                                    "type": "function",
                                    "function": {
                                        "name": "get_actual_state_summary",
                                        "arguments": '{"top_',
                                    },
                                }
                            ]
                        },
                    }
                ],
            },
            {
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": 'n": 5}'},
                                }
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            },
        ]
    ]
    server, thread = _serve_sse(frames)
    try:
        client = OpenAIClient(
            api_key="test-key",
            model="gpt-4o-mini",
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
        )
        deltas: list[str] = []
        result = client.stream_complete(
            [{"role": "user", "content": "Check stock"}],
            tools=[],
            on_token=deltas.append,
        )
    finally:
        server.shutdown()
        thread.join(timeout=2)

    assert "".join(deltas) == "Checking stock now."
    assert result["content"] == "Checking stock now."
    assert len(result["tool_calls"]) == 1
    assert result["tool_calls"][0]["function"]["name"] == "get_actual_state_summary"
    assert json.loads(result["tool_calls"][0]["function"]["arguments"]) == {"top_n": 5}


def test_fallback_client_stream_complete_failover() -> None:
    frames = [
        [
            {
                "id": "chatcmpl-fb",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Fallback ok"}}],
            },
            {
                "id": "chatcmpl-fb",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
        ]
    ]
    server, thread = _serve_sse(frames)
    try:
        # Unreachable closed port forces immediate primary connection error.
        broken_primary = OpenAIClient(
            api_key="k1",
            model="primary-m",
            base_url="http://127.0.0.1:9/v1",
            timeout_seconds=1.0,
        )
        healthy_fallback = OpenAIClient(
            api_key="k2",
            model="fallback-m",
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
            timeout_seconds=5.0,
        )
        client = FallbackLLMClient(broken_primary, healthy_fallback)
        deltas: list[str] = []
        result = client.stream_complete(
            [{"role": "user", "content": "Hi"}],
            tools=[],
            on_token=deltas.append,
        )
    finally:
        server.shutdown()
        thread.join(timeout=2)

    assert "".join(deltas) == "Fallback ok"
    assert result["content"] == "Fallback ok"
    assert result["_usage"]["fallback_used"] is True
    assert result["_usage"]["served_by_model"] == "fallback-m"


def test_fallback_stream_emits_reset_only_when_partial_tokens_already_streamed() -> None:
    class _PartialBrokenPrimary(OpenAIClient):
        def stream_complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            on_token: Any = None,
            on_reset: Any = None,
            cancel_event: Event | None = None,
        ) -> dict[str, Any]:
            if on_token is not None:
                on_token("Half answer...")
            raise LLMError("mid-stream disconnect")

    frames = [
        [
            {
                "id": "chatcmpl-fb2",
                "object": "chat.completion.chunk",
                "choices": [
                    {"index": 0, "delta": {"role": "assistant", "content": "Clean full answer"}}
                ],
            },
            {
                "id": "chatcmpl-fb2",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
        ]
    ]
    server, thread = _serve_sse(frames)
    try:
        primary = _PartialBrokenPrimary(
            api_key="k1", model="primary-m", base_url="http://127.0.0.1:1/v1"
        )
        fallback = OpenAIClient(
            api_key="k2",
            model="fallback-m",
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
        )
        client = FallbackLLMClient(primary, fallback)
        events: list[tuple[str, str]] = []
        result = client.stream_complete(
            [{"role": "user", "content": "Hi"}],
            tools=[],
            on_token=lambda d: events.append(("token", d)),
            on_reset=lambda r: events.append(("reset", r)),
        )
        client.close()
    finally:
        server.shutdown()
        thread.join(timeout=2)

    assert events == [
        ("token", "Half answer..."),
        ("reset", "fallback_retry"),
        ("token", "Clean full answer"),
    ]
    assert result["content"] == "Clean full answer"


def test_openai_stream_respects_cancel_event() -> None:
    frames = [
        [
            {
                "id": "chatcmpl-c",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "One "}}],
            },
            {
                "id": "chatcmpl-c",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"content": "Two"}}],
            },
        ]
    ]
    server, thread = _serve_sse(frames)
    cancel = Event()
    deltas: list[str] = []

    def _on_token(delta: str) -> None:
        deltas.append(delta)
        cancel.set()

    try:
        client = OpenAIClient(
            api_key="k", model="m", base_url=f"http://127.0.0.1:{server.server_port}/v1"
        )
        with pytest.raises(StreamCancelledError):
            client.stream_complete(
                [{"role": "user", "content": "Hi"}],
                tools=[],
                on_token=_on_token,
                cancel_event=cancel,
            )
        client.close()
    finally:
        server.shutdown()
        thread.join(timeout=2)

    assert deltas == ["One "]


def test_openai_client_stream_raises_llm_error_on_network_failure() -> None:
    client = OpenAIClient(
        api_key="k1",
        model="m1",
        base_url="http://127.0.0.1:9/v1",
        timeout_seconds=1.0,
    )
    with pytest.raises(LLMError):
        client.stream_complete([{"role": "user", "content": "Hi"}], tools=[])
