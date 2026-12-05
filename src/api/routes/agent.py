"""Agent assistant routes: chat execution, persisted run lookup, and runtime status."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.runtime import AgentRuntime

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


@assistant_router.post("/assistant")
def assistant(body: AssistantRequest, request: Request) -> dict[str, Any]:
    """Execute one bounded LangGraph Agent turn and persist its audited trace."""

    runtime: AgentRuntime = request.app.state.runtime
    try:
        return runtime.run(
            body.message,
            str(body.conversation_id) if body.conversation_id else None,
            str(body.session_id) if body.session_id else None,
            str(body.run_id) if body.run_id else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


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
    """Expose LLM readiness, connectivity health, bound snapshot ID, tools, and budgets."""

    runtime: AgentRuntime = request.app.state.runtime
    health = runtime.check_llm_health(force=verify)
    return {
        "enabled": runtime.llm_client is not None,
        "provider": "openai",
        "model": getattr(runtime.llm_client, "model", None),
        "fallback_model": getattr(runtime.llm_client, "fallback_model", None),
        "health": health,
        "snapshot_id": runtime.snapshot_id,
        "snapshot_as_of_time": runtime.snapshot_as_of_time,
        "tools": runtime.executor.registry.catalog(),
        "limits": {"max_rounds": runtime.max_rounds, "max_tool_calls": runtime.max_tool_calls},
    }
