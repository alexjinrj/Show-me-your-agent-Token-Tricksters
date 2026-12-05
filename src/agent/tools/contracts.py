"""Unified declarative tool contracts (`ToolSpec`, `ToolExecutionContext`, `RuntimeToolResult`)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AccessMode = Literal["read", "simulate"]
# external = public web content (web_search): never company state.
StateScope = Literal["actual", "simulated", "control", "external"]


class ToolExecutionContext(BaseModel):
    """Per-call dynamic execution context injected into every tool handler."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_id: str
    agent_run_id: str
    conversation_id: str


class RuntimeToolResult(BaseModel):
    """Framework-neutral result envelope returned by every runtime tool execution."""

    model_config = ConfigDict(extra="forbid")

    tool_call_id: str
    tool_name: str
    status: Literal["ok", "error"]
    access: AccessMode = "read"
    state_type: StateScope = "actual"
    snapshot_id: str | None = None
    reference_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class ToolSpec[InT: BaseModel]:
    """Declarative strongly-typed specification for one Agent capability."""

    name: str
    description: str
    input_model: type[InT]
    access: AccessMode
    handler: Callable[[InT, ToolExecutionContext], dict[str, Any]]
    skill_tags: tuple[str, ...] = ("core",)
    verifier: str | None = None
    state_type: StateScope = "actual"

    @property
    def input_schema(self) -> dict[str, Any]:
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        return dict(schema)

    def public_definition(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "access": self.access,
            "skill_tags": list(self.skill_tags),
            "verifier": self.verifier,
            "state_type": self.state_type,
        }

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }
