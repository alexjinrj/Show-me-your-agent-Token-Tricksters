"""Bounded Agent runtime orchestrating skills, tools, guardrails, and LangGraph turns."""

from __future__ import annotations

from datetime import UTC, datetime
from threading import Lock
from typing import Any
from uuid import uuid4

from agent.core.graph import (
    AgentGraphState,
    GraphDependencies,
    RuntimeStore,
    build_agent_graph,
    extract_run_payload,
)
from agent.core.llm import LLMClient, LLMHealthStatus
from agent.governance.policies import RuntimeLimits
from agent.skills import build_system_prompt
from agent.tools.executor import ToolExecutor

SYSTEM_RULES = build_system_prompt()


class AgentRuntime:
    """Thin facade compiling and invoking the bounded LangGraph StateGraph."""

    def __init__(
        self,
        executor: ToolExecutor,
        store: RuntimeStore,
        snapshot_id: str,
        llm_client: LLMClient | None,
        *,
        snapshot_as_of_time: str | None = None,
        snapshot_created_at: str | None = None,
        max_rounds: int = 8,
        max_tool_calls: int = 16,
    ) -> None:
        self.executor = executor
        self.store = store
        self.snapshot_id = snapshot_id
        self.snapshot_as_of_time = snapshot_as_of_time
        self.snapshot_created_at = snapshot_created_at
        self._llm_client: LLMClient | None = llm_client
        self._llm_health: dict[str, Any] | None = None
        self.max_rounds = max_rounds
        self.max_tool_calls = max_tool_calls
        self._lock = Lock()
        self.graph = build_agent_graph(
            GraphDependencies(
                executor=executor,
                store=store,
                snapshot_id=snapshot_id,
                get_llm_client=lambda: self.llm_client,
                get_limits=lambda: RuntimeLimits(
                    max_rounds=self.max_rounds,
                    max_tool_calls=self.max_tool_calls,
                ),
                system_prompt=SYSTEM_RULES,
                snapshot_as_of_time=snapshot_as_of_time,
                snapshot_created_at=snapshot_created_at,
            )
        )

    @property
    def llm_client(self) -> LLMClient | None:
        return self._llm_client

    @llm_client.setter
    def llm_client(self, value: LLMClient | None) -> None:
        # Invalidate cached connectivity status whenever the LLM client instance changes.
        self._llm_client = value
        self._llm_health = None

    def check_llm_health(self, *, force: bool = False) -> dict[str, Any]:
        """Validate LLM connectivity on startup or manual probe and cache the latest status."""

        client = self._llm_client
        if client is None:
            return LLMHealthStatus(
                status="disabled",
                provider="openai",
                model=None,
                checked_at=datetime.now(UTC).isoformat(),
                error="OPENAI_API_KEY is not configured",
            ).to_dict()

        if not force and self._llm_health is not None:
            return dict(self._llm_health)

        probe = getattr(client, "health_check", None)
        if callable(probe):
            result = probe()
            status_dict = (
                result.to_dict() if isinstance(result, LLMHealthStatus) else dict(result)
            )
        else:
            status_dict = LLMHealthStatus(
                status="unverified",
                provider="openai",
                model=getattr(client, "model", None),
                fallback_model=getattr(client, "fallback_model", None),
                checked_at=datetime.now(UTC).isoformat(),
            ).to_dict()
        self._llm_health = status_dict
        return dict(status_dict)

    def export_mermaid(self) -> str:
        """Render the compiled LangGraph topology as a Mermaid flowchart."""

        return str(self.graph.get_graph().draw_mermaid())

    def run(
        self,
        message: str,
        conversation_id: str | None = None,
        session_id: str | None = None,
        simulation_run_id: str | None = None,
    ) -> dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            raise ValueError("Runtime is busy; retry after the current turn finishes")
        try:
            initial_state: AgentGraphState = {
                "agent_run_id": str(uuid4()),
                "conversation_id": conversation_id or str(uuid4()),
                "snapshot_id": self.snapshot_id,
                "message": message,
                "session_id": session_id,
                "run_id": simulation_run_id,
                "status": "running",
                "reply": "",
                "events": [],
                "evidence": [],
                "model_usage": [],
                "security_events": [],
            }
            recursion_limit = max(32, self.max_rounds * 4 + 12)
            final_state = self.graph.invoke(
                initial_state,
                config={"recursion_limit": recursion_limit},
            )
            return extract_run_payload(final_state)
        finally:
            self._lock.release()
