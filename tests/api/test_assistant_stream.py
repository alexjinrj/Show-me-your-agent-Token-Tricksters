from __future__ import annotations

import json
from collections.abc import Callable
from threading import Barrier, Event
from typing import Any

from fastapi.testclient import TestClient

from agent.core.llm import LLMError, OpenAIClient


class _ReferenceStreamingLLM(OpenAIClient):
    """Drives real inspect_snapshot -> activate_skill -> run_what_if_simulation in SSE stream."""

    def __init__(self) -> None:
        self.model = "fake-stream-model"
        self.fallback_model = None
        self.calls: list[list[dict[str, Any]]] = []

    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return self.stream_complete(messages, tools)

    def stream_complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: Callable[[str], None] | None = None,
        on_reset: Callable[[str], None] | None = None,
        cancel_event: Event | None = None,
    ) -> dict[str, Any]:
        _ = on_reset, cancel_event
        self.calls.append(messages)
        if len(self.calls) == 1:
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c-inspect",
                        "type": "function",
                        "function": {"name": "inspect_snapshot", "arguments": "{}"},
                    },
                    {
                        "id": "c-act",
                        "type": "function",
                        "function": {
                            "name": "activate_skill",
                            "arguments": '{"skill_name": "scenario-simulation"}',
                        },
                    },
                ],
                "_usage": {"total_tokens": 15},
            }
        if len(self.calls) == 2:
            assert any(t["function"]["name"] == "run_what_if_simulation" for t in tools)
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c-sim",
                        "type": "function",
                        "function": {
                            "name": "run_what_if_simulation",
                            "arguments": json.dumps(
                                {
                                    "changes": [
                                        {
                                            "type": "staff",
                                            "resource_type": "warehouse_staff",
                                            "delta": 1,
                                        }
                                    ],
                                    "horizon_days": 15,
                                }
                            ),
                        },
                    }
                ],
                "_usage": {"total_tokens": 18},
            }

        chunks = ["### What-If Result\n\n", "Adding **1 warehouse worker** ran cleanly."]
        for chunk in chunks:
            if on_token is not None:
                on_token(chunk)
        return {
            "role": "assistant",
            "content": "".join(chunks),
            "_usage": {"total_tokens": 22},
        }


def _parse_sse(raw_body: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for frame in raw_body.strip().split("\n\n"):
        if not frame.strip():
            continue
        data_lines = [line[5:].lstrip() for line in frame.splitlines() if line.startswith("data:")]
        if data_lines:
            events.append(json.loads("\n".join(data_lines)))
    return events


def test_assistant_stream_end_to_end_with_reference_tools(client: TestClient) -> None:
    runtime = client.app.state.runtime
    before_hash = client.app.state.context.base_manifest().content_hash
    fake_llm = _ReferenceStreamingLLM()
    orig = runtime.llm_client
    runtime.llm_client = fake_llm
    try:
        with client.stream(
            "POST",
            "/api/assistant/stream",
            json={"message": "Inspect snapshot and test +1 worker for 15 days"},
        ) as response:
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]
            body = "".join(response.iter_text())
    finally:
        runtime.llm_client = orig

    events = _parse_sse(body)
    types = [ev["type"] for ev in events]
    assert "status" in types
    assert types.count("tool_start") == 3
    assert types.count("tool_result") == 3
    assert "token" in types
    assert types[-1] == "done"

    done_payload = events[-1]["payload"]
    assert done_payload["status"] == "completed"
    assert done_payload["active_skills"] == ["scenario-simulation"]
    assert done_payload["guardrails"]["status"] == "passed"
    assert [e["tool_name"] for e in done_payload["evidence"]] == [
        "inspect_snapshot",
        "activate_skill",
        "run_what_if_simulation",
    ]
    assert done_payload["evidence"][2]["data"]["actual_state_unchanged"] is True
    assert client.app.state.context.base_manifest().content_hash == before_hash


def test_assistant_stream_emits_stream_reset_on_midstream_fallback(client: TestClient) -> None:
    class _ResetLLM(OpenAIClient):
        def __init__(self) -> None:
            self.model = "primary-mid-fail"
            self.fallback_model = "fallback-ok"

        def complete(
            self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
        ) -> dict[str, Any]:
            return {"role": "assistant", "content": "Recovered fallback reply"}

        def stream_complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            on_token: Callable[[str], None] | None = None,
            on_reset: Callable[[str], None] | None = None,
            cancel_event: Event | None = None,
        ) -> dict[str, Any]:
            _ = cancel_event
            if on_token is not None:
                on_token("Broken partial...")
            if on_reset is not None:
                on_reset("fallback_retry")
            if on_token is not None:
                on_token("Recovered fallback reply")
            return {
                "role": "assistant",
                "content": "Recovered fallback reply",
                "_usage": {"fallback_used": True, "served_by_model": "fallback-ok"},
            }

    runtime = client.app.state.runtime
    orig = runtime.llm_client
    runtime.llm_client = _ResetLLM()
    try:
        with client.stream("POST", "/api/assistant/stream", json={"message": "Hi"}) as response:
            events = _parse_sse("".join(response.iter_text()))
    finally:
        runtime.llm_client = orig

    assert [e["type"] for e in events if e["type"] in {"token", "stream_reset"}] == [
        "token",
        "stream_reset",
        "token",
    ]
    assert events[-1]["payload"]["reply"] == "Recovered fallback reply"


def test_per_conversation_409_vs_parallel_different_conversations(client: TestClient) -> None:
    runtime = client.app.state.runtime
    same_conv = "11111111-1111-1111-1111-111111111111"
    other_conv = "22222222-2222-2222-2222-222222222222"

    # Acquire lock on same_conv -> duplicate call on same_conv returns 409, other_conv succeeds!
    lock = runtime._acquire_turn_slot(same_conv)
    try:
        conflict = client.post(
            "/api/assistant/stream",
            json={"message": "Conflict", "conversation_id": same_conv},
        )
        assert conflict.status_code == 409

        other = client.post(
            "/api/assistant",
            json={"message": "Concurrent conversation", "conversation_id": other_conv},
        )
        assert other.status_code == 200
    finally:
        runtime._release_turn_slot(lock)


def test_stream_disconnect_sets_cancel_event_and_aborts_rounds(client: TestClient) -> None:
    runtime = client.app.state.runtime
    barrier = Barrier(2, timeout=3.0)
    captured_cancel: list[Event] = []

    class _CancelCheckLLM(OpenAIClient):
        def __init__(self) -> None:
            self.model = "cancel-probe"
            self.fallback_model = None

        def stream_complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
            on_token: Callable[[str], None] | None = None,
            on_reset: Callable[[str], None] | None = None,
            cancel_event: Event | None = None,
        ) -> dict[str, Any]:
            if cancel_event is not None:
                captured_cancel.append(cancel_event)
            if on_token is not None:
                on_token("First token")
            # Wait until consumer closes generator (which sets cancel_event).
            assert cancel_event is not None
            assert cancel_event.wait(timeout=3.0)
            raise LLMError("Cancelled after client disconnect")

    orig = runtime.llm_client
    runtime.llm_client = _CancelCheckLLM()
    try:
        gen = runtime.stream("Hello", snapshot_id=client.app.state.context.base_snapshot_id)
        first_event = next(gen)
        while first_event["type"] != "token":
            first_event = next(gen)
        gen.close()
        assert captured_cancel and captured_cancel[0].is_set()
    finally:
        _ = barrier
        runtime.llm_client = orig
