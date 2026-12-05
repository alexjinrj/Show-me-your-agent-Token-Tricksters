"""Stateless singleton AgentRuntime with conversation-level locks and stream cancellation."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from queue import Queue
from threading import BoundedSemaphore, Event, Lock, Thread
from time import perf_counter
from typing import Any
from uuid import uuid4

from agent.core.graph import (
    GraphDependencies,
    build_agent_graph,
    extract_run_payload,
    reset_cancel_event,
    reset_event_sink,
    set_cancel_event,
    set_event_sink,
)
from agent.core.llm import LLMClient, LLMHealthStatus
from agent.guardrails import RuntimeLimits
from agent.memory import ConversationMemoryStore
from agent.skills import build_system_prompt
from agent.state import AgentTurnState
from agent.tools.executor import ToolExecutor

SYSTEM_RULES = build_system_prompt()


class AgentRuntime:
    """Stateless process-wide facade orchestrating bounded LangGraph Agent turns."""

    def __init__(
        self,
        executor: ToolExecutor,
        store: ConversationMemoryStore,
        llm_client: LLMClient | None,
        *,
        max_rounds: int = 8,
        max_tool_calls: int = 16,
        max_concurrent_turns: int = 4,
    ) -> None:
        self.executor = executor
        self.store = store
        self._llm_client: LLMClient | None = llm_client
        self._llm_health: dict[str, Any] | None = None
        self.max_rounds = max_rounds
        self.max_tool_calls = max_tool_calls

        # Per-conversation non-blocking locks + global bounded concurrency semaphore.
        self._registry_lock = Lock()
        self._conv_locks: dict[str, Lock] = {}
        self._semaphore = BoundedSemaphore(max(1, max_concurrent_turns))

        self.graph = build_agent_graph(
            GraphDependencies(
                executor=executor,
                memory=store,
                get_llm_client=lambda: self.llm_client,
                get_limits=lambda: RuntimeLimits(
                    max_rounds=self.max_rounds,
                    max_tool_calls=self.max_tool_calls,
                ),
                system_prompt=SYSTEM_RULES,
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

    def close(self) -> None:
        """Release underlying HTTP pools held by LLM clients on shutdown."""

        closer = getattr(self._llm_client, "close", None)
        if callable(closer):
            closer()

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

    def _acquire_turn_slot(self, conversation_id: str) -> Lock:
        """Acquire global capacity semaphore and non-blocking per-conversation mutex."""

        if not self._semaphore.acquire(blocking=False):
            raise ValueError("Runtime concurrency capacity reached; retry shortly")
        with self._registry_lock:
            conv_lock = self._conv_locks.setdefault(conversation_id, Lock())
        if not conv_lock.acquire(blocking=False):
            self._semaphore.release()
            raise ValueError("Conversation turn already in progress; retry after it finishes")
        return conv_lock

    def _release_turn_slot(self, conv_lock: Lock) -> None:
        conv_lock.release()
        self._semaphore.release()

    def _initial_state(
        self,
        message: str,
        *,
        snapshot_id: str,
        snapshot_as_of_time: str | None = None,
        snapshot_created_at: str | None = None,
        conversation_id: str | None = None,
        session_id: str | None = None,
        simulation_run_id: str | None = None,
    ) -> tuple[AgentTurnState, int]:
        """Build per-turn AgentTurnState injecting live snapshot metadata cleanly."""

        resolved_conv = conversation_id or str(uuid4())
        initial_state: AgentTurnState = {
            "agent_run_id": str(uuid4()),
            "conversation_id": resolved_conv,
            "snapshot_id": snapshot_id,
            "snapshot_as_of_time": snapshot_as_of_time,
            "snapshot_created_at": snapshot_created_at,
            "user_message": message,
            "session_id": session_id,
            "run_id": simulation_run_id,
            "status": "running",
            "reply": "",
            "active_skills": [],
            "started_monotonic": perf_counter(),
            "events": [],
            "evidence": [],
            "evidence_digests": [],
            "model_usage": [],
            "security_events": [],
        }
        recursion_limit = max(32, self.max_rounds * 4 + 12)
        return initial_state, recursion_limit

    def run(
        self,
        message: str,
        *,
        snapshot_id: str,
        snapshot_as_of_time: str | None = None,
        snapshot_created_at: str | None = None,
        conversation_id: str | None = None,
        session_id: str | None = None,
        simulation_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute one synchronous bounded turn using live request-time snapshot context."""

        initial_state, recursion_limit = self._initial_state(
            message,
            snapshot_id=snapshot_id,
            snapshot_as_of_time=snapshot_as_of_time,
            snapshot_created_at=snapshot_created_at,
            conversation_id=conversation_id,
            session_id=session_id,
            simulation_run_id=simulation_run_id,
        )
        conv_lock = self._acquire_turn_slot(initial_state["conversation_id"])
        try:
            final_state = self.graph.invoke(
                initial_state,
                config={"recursion_limit": recursion_limit},
            )
            return extract_run_payload(final_state)
        finally:
            self._release_turn_slot(conv_lock)

    def stream(
        self,
        message: str,
        *,
        snapshot_id: str,
        snapshot_as_of_time: str | None = None,
        snapshot_created_at: str | None = None,
        conversation_id: str | None = None,
        session_id: str | None = None,
        simulation_run_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream live events for one turn and abort cleanly if the client disconnects."""

        # Step 1: Build live turn state and acquire per-conversation & global locks upfront.
        initial_state, recursion_limit = self._initial_state(
            message,
            snapshot_id=snapshot_id,
            snapshot_as_of_time=snapshot_as_of_time,
            snapshot_created_at=snapshot_created_at,
            conversation_id=conversation_id,
            session_id=session_id,
            simulation_run_id=simulation_run_id,
        )
        conv_lock = self._acquire_turn_slot(initial_state["conversation_id"])
        event_queue: Queue[dict[str, Any] | None] = Queue()
        cancel_event = Event()

        # Step 2: Run LangGraph in a daemon worker thread with sink + cancel_event bound.
        def _worker() -> None:
            sink_token = set_event_sink(event_queue.put)
            cancel_token = set_cancel_event(cancel_event)
            try:
                final_state = self.graph.invoke(
                    initial_state,
                    config={"recursion_limit": recursion_limit},
                )
                if not cancel_event.is_set():
                    event_queue.put({"type": "done", "payload": extract_run_payload(final_state)})
            except Exception as exc:  # pragma: no cover - defensive fallback
                if not cancel_event.is_set():
                    event_queue.put({"type": "error", "detail": str(exc)})
            finally:
                reset_cancel_event(cancel_token)
                reset_event_sink(sink_token)
                event_queue.put(None)
                self._release_turn_slot(conv_lock)

        Thread(target=_worker, name="agent-runtime-stream", daemon=True).start()

        # Step 3: Yield queued events; set cancel_event immediately if caller drops connection.
        def _iterate() -> Iterator[dict[str, Any]]:
            try:
                while True:
                    item = event_queue.get()
                    if item is None:
                        break
                    yield item
            finally:
                cancel_event.set()

        return _iterate()
