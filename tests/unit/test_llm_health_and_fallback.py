from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

from agent import (
    AgentRuntime,
    FallbackLLMClient,
    OpenAIClient,
    ToolRegistry,
    load_llm_client_from_env,
)
from agent.tools.executor import ToolExecutor


class _MemStore:
    def save(self, run: dict[str, Any]) -> None:
        pass

    def load(self, run_id: str) -> dict[str, Any] | None:
        return None

    def history(self, conversation_id: str) -> list[dict[str, Any]]:
        return []


def _serve_handler(handler_cls: type[BaseHTTPRequestHandler]) -> tuple[ThreadingHTTPServer, Thread]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_openai_client_health_check_statuses() -> None:
    status_code = 200

    class ProbeHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            assert self.path == "/v1/models"
            assert self.headers["Authorization"] == "Bearer test-key"
            body = json.dumps({"data": [{"id": "gpt-4o-mini"}]}).encode()
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server, thread = _serve_handler(ProbeHandler)
    client = OpenAIClient(
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        api_key="test-key",
        model="gpt-4o-mini",
    )
    try:
        ok = client.health_check()
        assert ok.status == "connected"
        assert isinstance(ok.latency_ms, int)

        status_code = 401
        auth_err = client.health_check()
        assert auth_err.status == "error"
        assert "401" in (auth_err.error or "")

        status_code = 404
        unverified = client.health_check()
        assert unverified.status == "unverified"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    unreachable = OpenAIClient(base_url="http://127.0.0.1:1/v1", api_key="test-key")
    err = unreachable.health_check(timeout_seconds=1.0)
    assert err.status == "error"
    assert err.error


def test_fallback_llm_client_failover_and_runtime_health_cache() -> None:
    class MockHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"data": [{"id": "fallback-model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if payload["model"] == "primary-down":
                err = json.dumps({"error": {"message": "overloaded"}}).encode()
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return
            reply = json.dumps(
                {
                    "choices": [{"message": {"role": "assistant", "content": "Fallback ok."}}],
                    "usage": {"total_tokens": 12},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server, thread = _serve_handler(MockHandler)
    try:
        env = {
            "OPENAI_API_KEY": "test-secret",
            "OPENAI_MODEL": "primary-down",
            "OPENAI_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "OPENAI_FALLBACK_MODEL": "fallback-model",
            "OPENAI_FALLBACK_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
        }
        loaded = load_llm_client_from_env(env)
        assert isinstance(loaded, FallbackLLMClient)

        completion = loaded.complete([{"role": "user", "content": "hi"}], [])
        assert completion["content"] == "Fallback ok."
        assert completion["_usage"]["fallback_used"] is True
        assert completion["_usage"]["served_by_model"] == "fallback-model"

        # Primary fails on unreachable port while fallback succeeds -> degraded_fallback.
        degraded = FallbackLLMClient(
            OpenAIClient(base_url="http://127.0.0.1:1/v1", api_key="k", model="primary-down"),
            OpenAIClient(
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
                api_key="k",
                model="fallback-model",
            ),
        )
        runtime = AgentRuntime(
            ToolExecutor(ToolRegistry(), lambda a, s: None),
            _MemStore(),
            "snap-1",
            None,
            snapshot_as_of_time="2026-12-04T00:00:00+00:00",
        )
        assert runtime.check_llm_health()["status"] == "disabled"
        runtime.llm_client = degraded
        health = runtime.check_llm_health(force=True)
        assert health["status"] == "degraded_fallback"
        assert health["fallback_model"] == "fallback-model"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
