"""A busy gateway's transient 503 is retried instead of failing the whole agent turn."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from agent.core.llm import LLMError, OpenAIClient

REPLY = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 0,
    "model": "fake",
    "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}
    ],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


def _serve(statuses: list[int]) -> Iterator[tuple[str, list[int]]]:
    seen: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server API
            self.rfile.read(int(self.headers["Content-Length"]))
            status = statuses[len(seen)] if len(seen) < len(statuses) else 200
            seen.append(status)
            body = json.dumps(REPLY if status == 200 else {"error": "busy"}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("retry-after-ms", "10")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", seen
    finally:
        server.shutdown()


@pytest.fixture
def one_503() -> Iterator[tuple[str, list[int]]]:
    yield from _serve([503])


@pytest.fixture
def always_503() -> Iterator[tuple[str, list[int]]]:
    yield from _serve([503] * 10)


def test_transient_503_is_retried(one_503: tuple[str, list[int]]) -> None:
    url, seen = one_503
    client = OpenAIClient(api_key="k", model="fake", base_url=url)
    result = client.complete([{"role": "user", "content": "hi"}], [])
    assert result["content"] == "ok"
    assert seen == [503, 200]


def test_persistent_503_still_fails_after_retries(always_503: tuple[str, list[int]]) -> None:
    url, seen = always_503
    client = OpenAIClient(api_key="k", model="fake", base_url=url)
    with pytest.raises(LLMError, match="503"):
        client.complete([{"role": "user", "content": "hi"}], [])
    assert seen == [503, 503, 503]
