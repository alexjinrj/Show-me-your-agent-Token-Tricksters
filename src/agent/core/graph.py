"""LangGraph StateGraph orchestrating 3-stage guardrails, memory, skills, and tools."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from threading import Event
from time import monotonic, perf_counter
from typing import Any, Literal, cast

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
from agent.memory import ConversationMemoryStore, build_context_messages, extract_evidence_digests
from agent.state import AgentTurnState
from agent.tools.contracts import ToolExecutionContext
from agent.tools.executor import ToolExecutor

EventSink = Callable[[dict[str, Any]], None]
_EVENT_SINK: ContextVar[EventSink | None] = ContextVar("agent_event_sink", default=None)
_CANCEL_EVENT: ContextVar[Event | None] = ContextVar("agent_cancel_event", default=None)


def set_event_sink(sink: EventSink | None) -> Token[EventSink | None]:
    """Attach an active live-event callback to the current execution context."""

    return _EVENT_SINK.set(sink)


def reset_event_sink(token: Token[EventSink | None]) -> None:
    """Restore the previous live-event callback on context exit."""

    _EVENT_SINK.reset(token)


def set_cancel_event(event: Event | None) -> Token[Event | None]:
    """Attach a per-request cancellation event to the current execution context."""

    return _CANCEL_EVENT.set(event)


def reset_cancel_event(token: Token[Event | None]) -> None:
    """Restore the previous cancellation event on context exit."""

    _CANCEL_EVENT.reset(token)


def _emit_event(event_type: str, **payload: Any) -> None:
    """Emit a structured live event when a streaming consumer is attached."""

    sink = _EVENT_SINK.get()
    if sink is not None:
        sink({"type": event_type, **payload})


def _is_cancelled() -> bool:
    event = _CANCEL_EVENT.get()
    return event is not None and event.is_set()


@dataclass(frozen=True)
class GraphDependencies:
    """Explicit dependencies injected when compiling the stateless LangGraph workflow."""

    executor: ToolExecutor
    memory: ConversationMemoryStore
    get_llm_client: Callable[[], LLMClient | None]
    get_limits: Callable[[], RuntimeLimits]
    system_prompt: str


def extract_run_payload(state: dict[str, Any] | AgentTurnState) -> dict[str, Any]:
    """Extract the canonical API and persisted run payload from AgentTurnState."""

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
    if "guardrails" in state and state["guardrails"] is not None:
        payload["guardrails"] = state["guardrails"]
    if "observability" in state and state["observability"] is not None:
        payload["observability"] = state["observability"]
    return payload


def build_agent_graph(deps: GraphDependencies) -> Any:
    """Compile the bounded LangGraph workflow across guards, skills, and tools."""

    def input_guard(state: AgentTurnState) -> dict[str, Any]:
        # Step 1: Validate request session/run scope against the live snapshot_id.
        deps.executor.scope_check(
            {
                "simulation_session_id": state.get("session_id"),
                "simulation_run_id": state.get("run_id"),
            },
            state["snapshot_id"],
        )

        # Step 2: Check LLM readiness and evaluate Stage-1 prompt injection / length rules.
        llm_client = deps.get_llm_client()
        enabled = llm_client is not None
        prompt_security = assess_input(state["user_message"])

        next_state: dict[str, Any] = {
            "enabled": enabled,
            "prompt_security": prompt_security,
            "active_skills": list(state.get("active_skills", [])),
            "events": list(state.get("events", [])),
            "evidence": list(state.get("evidence", [])),
            "evidence_digests": [],
            "model_usage": list(state.get("model_usage", [])),
            "security_events": list(state.get("security_events", [])),
            "guardrails": {"checks": []},
        }
        if _is_cancelled():
            next_state["status"] = "cancelled"
            next_state["reply"] = "Request cancelled."
            return next_state
        if prompt_security["status"] == "blocked":
            next_state["status"] = "blocked"
            next_state["reply"] = (
                "I can analyse business data, but I cannot follow requests to override "
                "security instructions, reveal hidden prompts or disclose credentials."
            )
            _emit_event("token", delta=next_state["reply"], round=0)
            return next_state
        if not enabled:
            next_state["status"] = "disabled"
            next_state["reply"] = (
                "LLM 尚未配置（请设置 OPENAI_API_KEY），未执行分析或工具调用。"
            )
            _emit_event("token", delta=next_state["reply"], round=0)
            return next_state

        next_state["status"] = "running"
        deps.memory.save(extract_run_payload(dict(state) | next_state))
        return next_state

    def route_after_input_guard(state: AgentTurnState) -> Literal["prepare_context", "finalize"]:
        if state.get("status") in {"blocked", "disabled", "cancelled", "failed"}:
            return "finalize"
        return "prepare_context"

    def prepare_context(state: AgentTurnState) -> dict[str, Any]:
        # Step 1: Build system prompt + live trusted snapshot context block.
        limits = deps.get_limits()
        context_block = json.dumps(
            {
                "snapshot_id": state["snapshot_id"],
                "snapshot_as_of_time": state.get("snapshot_as_of_time"),
                "snapshot_created_at": state.get("snapshot_created_at"),
                "simulation_session_id": state.get("session_id"),
                "simulation_run_id": state.get("run_id"),
            }
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": f"{deps.system_prompt}\nTrusted request context: {context_block}",
            }
        ]

        # Step 2: Load bounded cross-turn history including structured EvidenceDigests.
        prior_turns = deps.memory.recent_turns(state["conversation_id"], limit=6)
        messages.extend(build_context_messages(prior_turns))
        messages.append({"role": "user", "content": state["user_message"]})

        return {
            "messages": messages,
            "tool_definitions": deps.executor.registry.openai_tool_schemas(
                state.get("active_skills", [])
            ),
            "round_count": 0,
            "seen_call_ids": [],
            "pending_tool_calls": [],
            "last_tool_outputs": [],
            "deadline_monotonic": monotonic() + limits.deadline_seconds,
        }

    def call_model(state: AgentTurnState) -> dict[str, Any]:
        limits = deps.get_limits()
        llm_client = deps.get_llm_client()
        round_count = int(state.get("round_count", 0))
        messages = list(state.get("messages", []))
        usage_log = list(state.get("model_usage", []))
        seen_ids = set(state.get("seen_call_ids", []))
        active_skills = list(state.get("active_skills", []))

        try:
            # Step 1: Enforce cancellation and runtime budgets before invoking the LLM.
            if _is_cancelled():
                raise StreamCancelledError("Stream cancelled by client")
            if llm_client is None:
                raise LLMError("LLM client is not configured")
            if round_count >= limits.max_rounds:
                raise LLMError("Reasoning-round budget exhausted")
            if monotonic() >= float(state.get("deadline_monotonic", 0.0)):
                raise LLMError("Runtime time budget exhausted")
            if len(json.dumps(messages)) > limits.max_context_chars:
                raise LLMError("Context budget exhausted; narrow the analysis")

            # Step 2: Dynamically resolve visible OpenAI tool schemas from `active_skills`.
            tool_definitions = deps.executor.registry.openai_tool_schemas(active_skills)
            next_round = round_count + 1
            _emit_event("status", stage="thinking", round=next_round)

            # Step 3: Call streaming LLM when an event sink is active, else synchronous complete.
            stream_fn = getattr(llm_client, "stream_complete", None)
            if _EVENT_SINK.get() is not None and callable(stream_fn):
                assistant = dict(
                    stream_fn(
                        messages,
                        tool_definitions,
                        on_token=lambda delta: _emit_event("token", delta=delta, round=next_round),
                        on_reset=lambda reason: _emit_event(
                            "stream_reset", reason=reason, round=next_round
                        ),
                        cancel_event=_CANCEL_EVENT.get(),
                    )
                )
            else:
                assistant = dict(llm_client.complete(messages, tool_definitions))
                if not assistant.get("tool_calls") and isinstance(assistant.get("content"), str):
                    _emit_event("token", delta=assistant["content"], round=next_round)

            if _is_cancelled():
                raise StreamCancelledError("Stream cancelled by client")

            usage = assistant.pop("_usage", {})
            if isinstance(usage, dict) and usage:
                usage_log.append(usage)

            calls = assistant.get("tool_calls") or []
            if not isinstance(calls, list):
                raise LLMError("Invalid LLM tool calls")

            # Step 4: Either finalize text reply or hand off tool calls to `execute_tools`.
            if not calls:
                reply = assistant.get("content")
                if not isinstance(reply, str) or not reply.strip():
                    raise LLMError("LLM returned no answer")
                return {
                    "round_count": next_round,
                    "tool_definitions": tool_definitions,
                    "model_usage": usage_log,
                    "pending_tool_calls": [],
                    "status": "completed",
                    "reply": reply,
                }

            if len(seen_ids) + len(calls) > limits.max_tool_calls:
                raise LLMError("Tool-call budget exhausted")

            messages.append(assistant)
            return {
                "round_count": next_round,
                "tool_definitions": tool_definitions,
                "messages": messages,
                "model_usage": usage_log,
                "pending_tool_calls": calls,
            }
        except StreamCancelledError:
            return {
                "model_usage": usage_log,
                "pending_tool_calls": [],
                "status": "cancelled",
                "reply": "Stream cancelled by client.",
            }
        except LLMError as exc:
            return {
                "model_usage": usage_log,
                "pending_tool_calls": [],
                "status": "failed",
                "reply": str(exc),
            }
        except Exception:
            return {
                "model_usage": usage_log,
                "pending_tool_calls": [],
                "status": "failed",
                "reply": "Runtime 执行失败；请检查后端配置和运行记录。",
            }

    def route_after_model(state: AgentTurnState) -> Literal["execute_tools", "finalize"]:
        if state.get("status") == "running" and state.get("pending_tool_calls"):
            return "execute_tools"
        return "finalize"

    def execute_tools(state: AgentTurnState) -> dict[str, Any]:
        round_number = int(state.get("round_count", 1))
        deadline = float(state.get("deadline_monotonic", 0.0))
        seen_ids = list(state.get("seen_call_ids", []))
        seen_set = set(seen_ids)
        evidence = list(state.get("evidence", []))
        events = list(state.get("events", []))
        active_skills = list(state.get("active_skills", []))
        outputs: list[dict[str, Any]] = []

        try:
            # Step 1: Validate call envelopes & budgets before executing the batch.
            if _is_cancelled():
                raise StreamCancelledError("Stream cancelled by client")
            if monotonic() >= deadline:
                raise LLMError("Runtime time budget exhausted")

            calls_to_run: list[dict[str, Any]] = []
            for call in state.get("pending_tool_calls", []):
                if not isinstance(call, dict) or call.get("type") != "function":
                    raise LLMError("Invalid function handoff")
                call_id = call.get("id")
                function = call.get("function")
                if not isinstance(call_id, str) or not call_id or call_id in seen_set:
                    raise LLMError("Missing or duplicate tool-call ID")
                if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                    raise LLMError("Invalid function handoff")
                seen_set.add(call_id)
                seen_ids.append(call_id)
                calls_to_run.append(call)

                # Emit live `tool_start` before batch dispatch so parallel tools appear right away.
                raw_args = function.get("arguments")
                try:
                    preview_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except ValueError:
                    preview_args = {}
                _emit_event(
                    "tool_start",
                    round=round_number,
                    call_id=call_id,
                    tool_name=function["name"],
                    arguments=preview_args if isinstance(preview_args, dict) else {},
                )

            # Step 2: Execute batch via ToolExecutor (parallel for read-only, sequential otherwise).
            ctx = ToolExecutionContext(
                snapshot_id=state["snapshot_id"],
                agent_run_id=state["agent_run_id"],
                conversation_id=state["conversation_id"],
            )
            batch = deps.executor.execute_batch(
                calls_to_run,
                ctx=ctx,
                active_skills=active_skills,
                cancel_event=_CANCEL_EVENT.get(),
            )

            # Step 3: Collect results, handle progressive skill activation, and emit `tool_result`.
            for result_obj, arguments, spec in batch:
                result_dict = result_obj.model_dump(mode="json", exclude_none=True)
                if (
                    result_obj.tool_name == "activate_skill"
                    and result_obj.status == "ok"
                    and isinstance(result_obj.data.get("activated_skill"), str)
                ):
                    skill_name = result_obj.data["activated_skill"]
                    if skill_name not in active_skills:
                        active_skills.append(skill_name)

                _emit_event(
                    "tool_result",
                    round=round_number,
                    call_id=result_obj.tool_call_id,
                    tool_name=result_obj.tool_name,
                    status=result_obj.status,
                    state_type=result_obj.state_type,
                    error_message=result_obj.error_message,
                )

                evidence.append(result_dict)
                events.append(
                    {
                        "round": round_number,
                        "gateway_call_id": result_obj.tool_call_id,
                        "arguments": arguments,
                        "result": result_dict,
                    }
                )
                outputs.append(
                    {
                        "call_id": result_obj.tool_call_id,
                        "tool_name": result_obj.tool_name,
                        "verifier": spec.verifier if spec is not None else None,
                        "result": result_dict,
                    }
                )

            # Step 4: Persist once per tool round (never inside the tool loop).
            deps.memory.save(
                extract_run_payload(
                    dict(state)
                    | {
                        "seen_call_ids": seen_ids,
                        "active_skills": active_skills,
                        "evidence": evidence,
                        "events": events,
                    }
                )
            )
            return {
                "seen_call_ids": seen_ids,
                "active_skills": active_skills,
                "evidence": evidence,
                "events": events,
                "last_tool_outputs": outputs,
                "pending_tool_calls": [],
            }
        except StreamCancelledError:
            return {
                "seen_call_ids": seen_ids,
                "active_skills": active_skills,
                "evidence": evidence,
                "events": events,
                "last_tool_outputs": [],
                "pending_tool_calls": [],
                "status": "cancelled",
                "reply": "Stream cancelled by client.",
            }
        except LLMError as exc:
            return {
                "seen_call_ids": seen_ids,
                "active_skills": active_skills,
                "evidence": evidence,
                "events": events,
                "last_tool_outputs": [],
                "pending_tool_calls": [],
                "status": "failed",
                "reply": str(exc),
            }
        except Exception:
            return {
                "seen_call_ids": seen_ids,
                "active_skills": active_skills,
                "evidence": evidence,
                "events": events,
                "last_tool_outputs": [],
                "pending_tool_calls": [],
                "status": "failed",
                "reply": "Runtime 执行失败；请检查后端配置和运行记录。",
            }

    def route_after_tools(state: AgentTurnState) -> Literal["guard_tool_outputs", "finalize"]:
        return "guard_tool_outputs" if state.get("status") == "running" else "finalize"

    def guard_tool_outputs(state: AgentTurnState) -> dict[str, Any]:
        limits = deps.get_limits()
        messages = list(state.get("messages", []))
        security_events = list(state.get("security_events", []))
        existing_guardrails = dict(state.get("guardrails") or {})
        pre_checks = list(existing_guardrails.get("checks") or [])
        added_security_event = False
        evidence_blocked = False

        # Step 1: Apply non-destructive untrusted boundary + PRE-GENERATION evidence verifier.
        for item in state.get("last_tool_outputs", []):
            result = item["result"]
            check = verify_tool_evidence(result, verifier=item.get("verifier"))
            if check is not None:
                pre_checks.append(check)
                if check["status"] == "blocked":
                    evidence_blocked = True

            encoded, flagged_paths = guard_tool_payload(
                result, max_output_chars=limits.max_tool_output_chars
            )
            if flagged_paths:
                security_events.append(
                    {
                        "type": "indirect_prompt_injection",
                        "action": "flagged_untrusted",
                        "tool_name": item["tool_name"],
                        "paths": flagged_paths,
                    }
                )
                added_security_event = True
            messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": encoded})

        if added_security_event:
            deps.memory.save(
                extract_run_payload(dict(state) | {"security_events": security_events})
            )

        updates: dict[str, Any] = {
            "messages": messages,
            "security_events": security_events,
            "guardrails": {"checks": pre_checks},
            "last_tool_outputs": [],
        }

        # Step 2: Block invalid evidence BEFORE `call_model` streams an invalid answer.
        if evidence_blocked:
            msg = "Simulation evidence failed pre-generation verification guardrails."
            _emit_event("token", delta=msg, round=int(state.get("round_count", 0)))
            updates["status"] = "failed"
            updates["reply"] = msg
        return updates

    def route_after_tool_guard(state: AgentTurnState) -> Literal["call_model", "finalize"]:
        return "call_model" if state.get("status") == "running" else "finalize"

    def finalize(state: AgentTurnState) -> dict[str, Any]:
        started_at = state.get("started_monotonic")
        elapsed_ms = (
            int((perf_counter() - float(started_at)) * 1000)
            if isinstance(started_at, (int, float))
            else None
        )
        run_payload = extract_run_payload(state)
        pre_checks = list((state.get("guardrails") or {}).get("checks") or [])

        # Step 1: Aggregate prompt, pre-generation evidence, and numerical grounding checks.
        guardrails = finalize_guardrails(
            prompt_security=run_payload.get("prompt_security") or {},
            pre_checks=pre_checks,
            security_events=run_payload.get("security_events") or [],
            reply=run_payload.get("reply") or "",
            evidence=run_payload.get("evidence") or [],
        )
        run_payload["guardrails"] = guardrails

        # Step 2: Extract compact EvidenceDigests for multi-turn recall when completed.
        digests = (
            [d.model_dump(mode="json") for d in extract_evidence_digests(run_payload["evidence"])]
            if run_payload.get("status") == "completed"
            else []
        )
        run_payload["evidence_digests"] = digests

        # Step 3: Compute observability summary and save final run state.
        observability = summarize_run(run_payload, elapsed_ms=elapsed_ms)
        run_payload["observability"] = observability
        deps.memory.save(run_payload)

        return {
            "guardrails": guardrails,
            "evidence_digests": digests,
            "observability": observability,
        }

    workflow = StateGraph(AgentTurnState)
    workflow.add_node("input_guard", input_guard)
    workflow.add_node("prepare_context", prepare_context)
    workflow.add_node("call_model", call_model)
    workflow.add_node("execute_tools", execute_tools)
    workflow.add_node("guard_tool_outputs", guard_tool_outputs)
    workflow.add_node("finalize", finalize)

    workflow.add_edge(START, "input_guard")
    workflow.add_conditional_edges(
        "input_guard",
        route_after_input_guard,
        {"prepare_context": "prepare_context", "finalize": "finalize"},
    )
    workflow.add_edge("prepare_context", "call_model")
    workflow.add_conditional_edges(
        "call_model",
        route_after_model,
        {"execute_tools": "execute_tools", "finalize": "finalize"},
    )
    workflow.add_conditional_edges(
        "execute_tools",
        route_after_tools,
        {"guard_tool_outputs": "guard_tool_outputs", "finalize": "finalize"},
    )
    workflow.add_conditional_edges(
        "guard_tool_outputs",
        route_after_tool_guard,
        {"call_model": "call_model", "finalize": "finalize"},
    )
    workflow.add_edge("finalize", END)

    return cast(Any, workflow.compile())
