"""The agent loop as a LangGraph state machine.

    input_guard ─► prepare_context ─► call_model ─┬─► execute_tools ─► guard_tool_outputs ─┐
         │                                ▲       │                                          │
         │                                └───────┼──────────────────────────────────────────┘
         └──────────────► finalize ◄──────────────┘   (any node that stops the turn → finalize)

* ``input_guard``      block injection / over-long input / missing LLM before spending tokens
* ``prepare_context``  system prompt + live snapshot IDs + prior-turn memory
* ``call_model``       one LLM round; either a final reply or a batch of tool calls
* ``execute_tools``    run the batch (parallel when read-only); ``activate_skill`` unlocks tools
* ``guard_tool_outputs`` mark tool data untrusted, verify simulation evidence *before* the
                       model can talk about it
* ``finalize``         grounding audit, memory digest, observability, persist

Live streaming and cancellation are passed through context variables (see ``bind_turn_io``)
so the graph itself stays synchronous and testable.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from threading import Event
from time import monotonic, perf_counter
from typing import Any, cast

from langgraph.graph import END, START, StateGraph

from agent.core.llm import LLMClient, LLMError, StreamCancelledError
from agent.guardrails import (
    RuntimeLimits,
    assess_input,
    finalize_guardrails,
    guard_tool_payload,
    summarize_run,
    verify_tool_evidence,
)
from agent.guardrails.topic_guard import TopicGuard, off_topic_reply
from agent.memory import ConversationMemoryStore, build_context_messages, extract_evidence_digests
from agent.state import AgentTurnState
from agent.tools.contracts import ToolExecutionContext
from agent.tools.executor import ToolExecutor

EventSink = Callable[[dict[str, Any]], None]
_EVENT_SINK: ContextVar[EventSink | None] = ContextVar("agent_event_sink", default=None)
_CANCEL_EVENT: ContextVar[Event | None] = ContextVar("agent_cancel_event", default=None)

GENERIC_FAILURE = "Runtime 执行失败；请检查后端配置和运行记录。"
BLOCKED_REPLY = (
    "I can analyse business data, but I cannot follow requests to override "
    "security instructions, reveal hidden prompts or disclose credentials."
)
DISABLED_REPLY = "LLM 尚未配置（请设置 OPENAI_API_KEY），未执行分析或工具调用。"
WRAP_UP_PROMPT = (
    "Tool budget for this turn is used up. Do not call tools. Answer the user now, in their "
    "language, from the tool results above: lead with the conclusion, give the figures you "
    "have, and say briefly what you could not check. Keep any private reasoning short."
)


@contextmanager
def bind_turn_io(sink: EventSink | None, cancel_event: Event | None) -> Iterator[None]:
    """Attach a live-event sink and a cancel flag to the current thread for one turn."""

    sink_token = _EVENT_SINK.set(sink)
    cancel_token = _CANCEL_EVENT.set(cancel_event)
    try:
        yield
    finally:
        _CANCEL_EVENT.reset(cancel_token)
        _EVENT_SINK.reset(sink_token)


def _emit(event_type: str, **payload: Any) -> None:
    sink = _EVENT_SINK.get()
    if sink is not None:
        sink({"type": event_type, **payload})


def _is_cancelled() -> bool:
    event = _CANCEL_EVENT.get()
    return event is not None and event.is_set()


def _raise_if_cancelled() -> None:
    if _is_cancelled():
        raise StreamCancelledError("Stream cancelled by client")


def _halt(exc: Exception, **keep: Any) -> dict[str, Any]:
    """State update that stops the turn; ``keep`` carries partial progress worth persisting."""

    if isinstance(exc, StreamCancelledError):
        status, reply = "cancelled", "Stream cancelled by client."
    elif isinstance(exc, LLMError):
        status, reply = "failed", str(exc)
    else:
        status, reply = "failed", GENERIC_FAILURE
    return {**keep, "pending_tool_calls": [], "status": status, "reply": reply}


@dataclass(frozen=True)
class GraphDependencies:
    """Everything the graph needs from the outside world."""

    executor: ToolExecutor
    memory: ConversationMemoryStore
    get_llm_client: Callable[[], LLMClient | None]
    get_limits: Callable[[], RuntimeLimits]
    system_prompt: str
    topic_guard: TopicGuard | None = None


def extract_run_payload(state: dict[str, Any] | AgentTurnState) -> dict[str, Any]:
    """The persisted / API-visible view of a turn (drops transient loop bookkeeping)."""

    payload: dict[str, Any] = {
        "agent_run_id": state["agent_run_id"],
        "conversation_id": state["conversation_id"],
        "snapshot_id": state["snapshot_id"],
        "snapshot_as_of_time": state.get("snapshot_as_of_time"),
        "status": state["status"],
        "reply": state.get("reply", ""),
        "echo": state["user_message"],
        "session_id": state.get("session_id"),
        "run_id": state.get("run_id"),
        "enabled": bool(state.get("enabled", False)),
        "active_skills": list(state.get("active_skills", [])),
        "events": list(state.get("events", [])),
        "evidence": list(state.get("evidence", [])),
        "evidence_digests": list(state.get("evidence_digests", [])),
        "model_usage": list(state.get("model_usage", [])),
        "prompt_security": dict(state.get("prompt_security", {})),
        "security_events": list(state.get("security_events", [])),
    }
    for optional in ("guardrails", "observability"):
        if state.get(optional) is not None:
            payload[optional] = state[optional]
    return payload


def _continue_if_running(next_node: str) -> Callable[[AgentTurnState], str]:
    def route(state: AgentTurnState) -> str:
        return next_node if state.get("status") == "running" else "finalize"

    return route


def _route_after_model(state: AgentTurnState) -> str:
    running = state.get("status") == "running"
    return "execute_tools" if running and state.get("pending_tool_calls") else "finalize"


def _claim_calls(state: AgentTurnState, seen_ids: list[str]) -> list[dict[str, Any]]:
    """Validate the model's tool-call envelopes, record their IDs, announce ``tool_start``."""

    calls: list[dict[str, Any]] = []
    for call in state.get("pending_tool_calls", []):
        if not isinstance(call, dict) or call.get("type") != "function":
            raise LLMError("Invalid function handoff")
        function, call_id = call.get("function"), call.get("id")
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            raise LLMError("Invalid function handoff")
        if not isinstance(call_id, str) or not call_id or call_id in seen_ids:
            raise LLMError("Missing or duplicate tool-call ID")
        seen_ids.append(call_id)
        calls.append(call)

        raw_args = function.get("arguments")
        try:
            preview = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except ValueError:
            preview = {}
        _emit(
            "tool_start",
            round=state.get("round_count", 1),
            call_id=call_id,
            tool_name=function["name"],
            arguments=preview if isinstance(preview, dict) else {},
        )
    return calls


def build_agent_graph(deps: GraphDependencies) -> Any:
    """Compile the agent loop. Nodes close over ``deps``; all per-turn data lives in state."""

    def save(state: AgentTurnState, **updates: Any) -> None:
        deps.memory.save(extract_run_payload(cast(dict[str, Any], state) | updates))

    def input_guard(state: AgentTurnState) -> dict[str, Any]:
        deps.executor.scope_check(
            {
                "simulation_session_id": state.get("session_id"),
                "simulation_run_id": state.get("run_id"),
            },
            state["snapshot_id"],
        )
        prompt_security = assess_input(state["user_message"])
        if prompt_security["status"] == "allowed" and deps.topic_guard is not None:
            topic = deps.topic_guard.check(state["user_message"])
            prompt_security["topic_scope"] = topic
            if topic["verdict"] == "out_of_scope":
                prompt_security |= {
                    "status": "blocked",
                    "categories": ["off_topic"],
                    "message": "The request is not about the company's business.",
                }
        enabled = deps.get_llm_client() is not None
        update: dict[str, Any] = {
            "enabled": enabled,
            "prompt_security": prompt_security,
            "evidence_digests": [],
            "guardrails": {"checks": []},
        }
        if _is_cancelled():
            return update | {"status": "cancelled", "reply": "Request cancelled."}
        if prompt_security["status"] == "blocked":
            off_topic = prompt_security["categories"] == ["off_topic"]
            reply = off_topic_reply(state["user_message"]) if off_topic else BLOCKED_REPLY
            status = "blocked"
        elif not enabled:
            reply, status = DISABLED_REPLY, "disabled"
        else:
            update["status"] = "running"
            save(state, **update)
            return update
        _emit("token", delta=reply, round=0)
        return update | {"status": status, "reply": reply}

    def prepare_context(state: AgentTurnState) -> dict[str, Any]:
        trusted_context = json.dumps(
            {
                "current_time": datetime.now().astimezone().isoformat(timespec="minutes"),
                "snapshot_id": state["snapshot_id"],
                "snapshot_as_of_time": state.get("snapshot_as_of_time"),
                "snapshot_created_at": state.get("snapshot_created_at"),
                "simulation_session_id": state.get("session_id"),
                "simulation_run_id": state.get("run_id"),
            }
        )
        prior_turns = deps.memory.recent_turns(state["conversation_id"], limit=6)
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": f"{deps.system_prompt}\nTrusted request context: {trusted_context}",
            },
            *build_context_messages(prior_turns),
            {"role": "user", "content": state["user_message"]},
        ]
        return {
            "messages": messages,
            "round_count": 0,
            "seen_call_ids": [],
            "pending_tool_calls": [],
            "last_tool_outputs": [],
            "deadline_monotonic": monotonic() + deps.get_limits().deadline_seconds,
        }

    def call_model(state: AgentTurnState) -> dict[str, Any]:
        """One model round. Ends with an answer even when a budget runs out.

        Out of rounds, tool calls or time, or an empty answer: the model is called once more
        with no tools and told to answer from the evidence it already has (``WRAP_UP_PROMPT``),
        instead of the turn failing with nothing to show.
        """

        limits = deps.get_limits()
        llm_client = deps.get_llm_client()
        messages = list(state.get("messages", []))
        usage_log = list(state.get("model_usage", []))
        used_calls = len(state.get("seen_call_ids", []))
        try:
            _raise_if_cancelled()
            round_number = int(state.get("round_count", 0)) + 1
            if llm_client is None:
                raise LLMError("LLM client is not configured")
            if len(json.dumps(messages)) > limits.max_context_chars:
                raise LLMError("Context budget exhausted; narrow the analysis")
            client = llm_client

            def invoke(tools: list[dict[str, Any]], wrap_up: bool) -> dict[str, Any]:
                sent = (
                    [*messages, {"role": "system", "content": WRAP_UP_PROMPT}]
                    if wrap_up
                    else messages
                )
                _emit("status", stage="answering" if wrap_up else "thinking", round=round_number)
                stream_fn = getattr(client, "stream_complete", None)
                if _EVENT_SINK.get() is not None and callable(stream_fn):
                    reply = dict(
                        stream_fn(
                            sent,
                            tools,
                            on_token=lambda delta: _emit("token", delta=delta, round=round_number),
                            on_reset=lambda reason: _emit(
                                "stream_reset", reason=reason, round=round_number
                            ),
                            cancel_event=_CANCEL_EVENT.get(),
                        )
                    )
                else:
                    reply = dict(client.complete(sent, tools))
                    if not reply.get("tool_calls") and isinstance(reply.get("content"), str):
                        _emit("token", delta=reply["content"], round=round_number)
                _raise_if_cancelled()
                usage = reply.pop("_usage", {})
                if isinstance(usage, dict) and usage:
                    usage_log.append(usage)
                return reply

            out_of_budget = (
                round_number >= limits.max_rounds
                or used_calls >= limits.max_tool_calls
                or monotonic() >= float(state.get("deadline_monotonic", 0.0))
            )
            # Tools visible this round depend on which skills the model has activated so far.
            tools = (
                []
                if out_of_budget
                else deps.executor.registry.openai_tool_schemas(state.get("active_skills", []))
            )
            assistant = invoke(tools, wrap_up=out_of_budget)
            calls = assistant.get("tool_calls") or []
            if not isinstance(calls, list):
                raise LLMError("Invalid LLM tool calls")
            content = assistant.get("content")
            answered = isinstance(content, str) and bool(content.strip())
            too_many = bool(calls) and used_calls + len(calls) > limits.max_tool_calls
            if (not calls and not answered) or too_many or (calls and out_of_budget):
                if answered:  # drop text streamed alongside the refused tool calls
                    _emit("stream_reset", reason="wrap_up", round=round_number)
                assistant = invoke([], wrap_up=True)
                calls = []

            update: dict[str, Any] = {
                "round_count": round_number,
                "tool_definitions": tools,
                "model_usage": usage_log,
            }
            if not calls:  # final answer
                reply = assistant.get("content")
                if not isinstance(reply, str) or not reply.strip():
                    raise LLMError("LLM returned no answer")
                return update | {"pending_tool_calls": [], "status": "completed", "reply": reply}
            return update | {"messages": [*messages, assistant], "pending_tool_calls": calls}
        except Exception as exc:
            return _halt(exc, model_usage=usage_log)

    def execute_tools(state: AgentTurnState) -> dict[str, Any]:
        round_number = int(state.get("round_count", 1))
        seen_ids = list(state.get("seen_call_ids", []))
        evidence = list(state.get("evidence", []))
        events = list(state.get("events", []))
        active_skills = list(state.get("active_skills", []))
        progress = {
            "seen_call_ids": seen_ids,
            "active_skills": active_skills,
            "evidence": evidence,
            "events": events,
            "last_tool_outputs": [],
        }
        try:
            _raise_if_cancelled()
            calls = _claim_calls(state, seen_ids)
            batch = deps.executor.execute_batch(
                calls,
                ctx=ToolExecutionContext(
                    snapshot_id=state["snapshot_id"],
                    agent_run_id=state["agent_run_id"],
                    conversation_id=state["conversation_id"],
                ),
                active_skills=active_skills,
                cancel_event=_CANCEL_EVENT.get(),
            )
        except Exception as exc:
            return _halt(exc, **progress)

        outputs: list[dict[str, Any]] = []
        for result, arguments, spec in batch:
            activated = result.data.get("activated_skill") if result.status == "ok" else None
            if result.tool_name == "activate_skill" and isinstance(activated, str):
                if activated not in active_skills:
                    active_skills.append(activated)  # unlocks its tools on the next round
            _emit(
                "tool_result",
                round=round_number,
                call_id=result.tool_call_id,
                tool_name=result.tool_name,
                status=result.status,
                state_type=result.state_type,
                error_message=result.error_message,
            )
            result_dict = result.model_dump(mode="json", exclude_none=True)
            evidence.append(result_dict)
            events.append(
                {
                    "round": round_number,
                    "gateway_call_id": result.tool_call_id,
                    "arguments": arguments,
                    "result": result_dict,
                }
            )
            outputs.append(
                {
                    "call_id": result.tool_call_id,
                    "tool_name": result.tool_name,
                    "verifier": spec.verifier if spec is not None else None,
                    "result": result_dict,
                }
            )
        save(state, **progress)  # once per round, not once per tool
        return progress | {"last_tool_outputs": outputs, "pending_tool_calls": []}

    def guard_tool_outputs(state: AgentTurnState) -> dict[str, Any]:
        limits = deps.get_limits()
        messages = list(state.get("messages", []))
        security_events = list(state.get("security_events", []))
        checks = list((state.get("guardrails") or {}).get("checks") or [])
        evidence_blocked = False
        flagged_any = False

        for item in state.get("last_tool_outputs", []):
            check = verify_tool_evidence(item["result"], verifier=item.get("verifier"))
            if check is not None:
                checks.append(check)
                evidence_blocked = evidence_blocked or check["status"] == "blocked"
            encoded, flagged_paths = guard_tool_payload(
                item["result"], max_output_chars=limits.max_tool_output_chars
            )
            if flagged_paths:
                flagged_any = True
                security_events.append(
                    {
                        "type": "indirect_prompt_injection",
                        "action": "flagged_untrusted",
                        "tool_name": item["tool_name"],
                        "paths": flagged_paths,
                    }
                )
            messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": encoded})

        if flagged_any:
            save(state, security_events=security_events)
        update: dict[str, Any] = {
            "messages": messages,
            "security_events": security_events,
            "guardrails": {"checks": checks},
            "last_tool_outputs": [],
        }
        if evidence_blocked:  # stop BEFORE the model streams an answer built on bad evidence
            msg = "Simulation evidence failed pre-generation verification guardrails."
            _emit("token", delta=msg, round=int(state.get("round_count", 0)))
            update |= {"status": "failed", "reply": msg}
        return update

    def finalize(state: AgentTurnState) -> dict[str, Any]:
        started = state.get("started_monotonic")
        elapsed_ms = int((perf_counter() - started) * 1000) if started is not None else None
        run = extract_run_payload(state)
        run["guardrails"] = finalize_guardrails(
            prompt_security=run["prompt_security"],
            pre_checks=list((state.get("guardrails") or {}).get("checks") or []),
            security_events=run["security_events"],
            reply=run["reply"] or "",
            evidence=run["evidence"],
        )
        run["evidence_digests"] = (
            [d.model_dump(mode="json") for d in extract_evidence_digests(run["evidence"])]
            if run["status"] == "completed"
            else []
        )
        run["observability"] = summarize_run(run, elapsed_ms=elapsed_ms)
        deps.memory.save(run)
        return {key: run[key] for key in ("guardrails", "evidence_digests", "observability")}

    workflow = StateGraph(AgentTurnState)
    for name, node in (
        ("input_guard", input_guard),
        ("prepare_context", prepare_context),
        ("call_model", call_model),
        ("execute_tools", execute_tools),
        ("guard_tool_outputs", guard_tool_outputs),
        ("finalize", finalize),
    ):
        workflow.add_node(name, node)
    workflow.add_edge(START, "input_guard")
    for source, next_node in (
        ("input_guard", "prepare_context"),
        ("execute_tools", "guard_tool_outputs"),
        ("guard_tool_outputs", "call_model"),
    ):
        workflow.add_conditional_edges(
            source, _continue_if_running(next_node), [next_node, "finalize"]
        )
    workflow.add_edge("prepare_context", "call_model")
    workflow.add_conditional_edges("call_model", _route_after_model, ["execute_tools", "finalize"])
    workflow.add_edge("finalize", END)
    return cast(Any, workflow.compile())
