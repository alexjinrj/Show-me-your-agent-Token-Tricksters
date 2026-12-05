"""Explicit per-turn Agent runtime state and cross-turn conversation memory contracts."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field


class EvidenceDigest(BaseModel):
    """Compact structured summary (<300 chars) persisted for multi-turn ID/metric recall."""

    model_config = ConfigDict(extra="forbid")

    tool_name: str
    status: Literal["ok", "error"]
    reference_ids: dict[str, str] = Field(default_factory=dict)
    metrics: dict[str, str] = Field(default_factory=dict)
    summary: str = Field(default="", max_length=300)


class TurnRecord(BaseModel):
    """Completed or recorded conversation turn stored by ConversationMemoryStore."""

    model_config = ConfigDict(extra="forbid")

    agent_run_id: str
    conversation_id: str
    user_message: str
    reply: str
    status: Literal["running", "blocked", "disabled", "cancelled", "completed", "failed"]
    evidence_digests: list[EvidenceDigest] = Field(default_factory=list)


class AgentTurnState(TypedDict, total=False):
    """Typed in-turn state flowing through the bounded LangGraph workflow."""

    agent_run_id: str
    conversation_id: str
    snapshot_id: str
    snapshot_as_of_time: str | None
    snapshot_created_at: str | None
    user_message: str
    session_id: str | None
    run_id: str | None
    enabled: bool
    status: Literal["running", "blocked", "disabled", "cancelled", "completed", "failed"]
    reply: str
    active_skills: list[str]
    messages: list[dict[str, Any]]
    tool_definitions: list[dict[str, Any]]
    pending_tool_calls: list[dict[str, Any]]
    last_tool_outputs: list[dict[str, Any]]
    round_count: int
    seen_call_ids: list[str]
    started_monotonic: float
    deadline_monotonic: float
    events: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    evidence_digests: list[dict[str, Any]]
    model_usage: list[dict[str, Any]]
    prompt_security: dict[str, Any]
    security_events: list[dict[str, Any]]
    guardrails: dict[str, Any]
    observability: dict[str, Any]
