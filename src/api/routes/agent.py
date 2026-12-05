"""Agent assistant routes: sync/SSE execution with live snapshot injection and status."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.runtime import AgentRuntime
from api.context import DemoContext

assistant_router = APIRouter(prefix="/api", tags=["assistant"])
ROUTERS = (assistant_router,)


class AssistantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=8000)
    conversation_id: UUID | None = None
    session_id: UUID | None = None
    run_id: UUID | None = None

    @field_validator("message")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message must not be blank")
        return value


def _live_snapshot_kwargs(context: DemoContext) -> dict[str, str]:
    manifest = context.base_manifest()
    return {
        "snapshot_id": manifest.snapshot_id,
        "snapshot_as_of_time": manifest.as_of_time.isoformat(),
        "snapshot_created_at": manifest.created_at.isoformat(),
    }


@assistant_router.post("/assistant")
def assistant(body: AssistantRequest, request: Request) -> dict[str, Any]:
    """Execute one bounded LangGraph Agent turn against the current live DataSnapshot."""

    runtime: AgentRuntime = request.app.state.runtime
    context: DemoContext = request.app.state.context
    try:
        return runtime.run(
            body.message,
            **_live_snapshot_kwargs(context),
            conversation_id=str(body.conversation_id) if body.conversation_id else None,
            session_id=str(body.session_id) if body.session_id else None,
            simulation_run_id=str(body.run_id) if body.run_id else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _encode_sse_events(event_stream: Iterator[dict[str, Any]]) -> Iterator[str]:
    """Format runtime event dictionaries into Server-Sent Events (SSE) wire frames."""

    try:
        for event in event_stream:
            event_type = str(event.get("type") or "message")
            encoded = json.dumps(event, ensure_ascii=False)
            yield f"event: {event_type}\ndata: {encoded}\n\n"
    finally:
        closer = getattr(event_stream, "close", None)
        if callable(closer):
            closer()


@assistant_router.post("/assistant/stream")
def assistant_stream(body: AssistantRequest, request: Request) -> StreamingResponse:
    """Stream live thinking, tool calls, token deltas, stream resets, and evidence via SSE."""

    runtime: AgentRuntime = request.app.state.runtime
    context: DemoContext = request.app.state.context
    try:
        event_stream = runtime.stream(
            body.message,
            **_live_snapshot_kwargs(context),
            conversation_id=str(body.conversation_id) if body.conversation_id else None,
            session_id=str(body.session_id) if body.session_id else None,
            simulation_run_id=str(body.run_id) if body.run_id else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return StreamingResponse(
        _encode_sse_events(event_stream),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@assistant_router.get("/assistant/runs/{agent_run_id}")
def get_agent_run(agent_run_id: UUID, request: Request) -> dict[str, Any]:
    """Fetch a previously persisted Agent run payload including guardrails and tool evidence."""

    runtime: AgentRuntime = request.app.state.runtime
    run = runtime.store.load(str(agent_run_id))
    if run is None:
        raise HTTPException(status_code=404, detail="Agent run not found")
    return run


@assistant_router.get("/assistant/status")
def assistant_status(
    request: Request,
    verify: bool = Query(default=False),
) -> dict[str, Any]:
    """Expose LLM readiness, connectivity health, current snapshot ID, tools, and budgets."""

    runtime: AgentRuntime = request.app.state.runtime
    context: DemoContext = request.app.state.context
    manifest = context.base_manifest()
    health = runtime.check_llm_health(force=verify)
    return {
        "enabled": runtime.llm_client is not None,
        "provider": "openai",
        "model": getattr(runtime.llm_client, "model", None),
        "fallback_model": getattr(runtime.llm_client, "fallback_model", None),
        "health": health,
        "snapshot_id": manifest.snapshot_id,
        "snapshot_as_of_time": manifest.as_of_time.isoformat(),
        "tools": runtime.executor.registry.catalog(),
        "limits": {"max_rounds": runtime.max_rounds, "max_tool_calls": runtime.max_tool_calls},
    }
