"""LangGraph state machine orchestrating bounded Agent turns over immutable snapshots."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal, Protocol, TypedDict, cast

from langgraph.graph import END, START, StateGraph

from agent.core.llm import LLMClient, LLMError
from agent.governance.observability import summarize_run
from agent.governance.policies import (
    ALLOWED_AGENT_ACCESS,
    RuntimeLimits,
    build_pending_review,
    evaluate_guardrails,
)
from agent.governance.prompt_security import assess_prompt, quarantine_untrusted_payload
from agent.tools.executor import ToolExecutor


class RuntimeStore(Protocol):
    def save(self, run: dict[str, Any]) -> None: ...
    def load(self, run_id: str) -> dict[str, Any] | None: ...
    def history(self, conversation_id: str) -> list[dict[str, Any]]: ...


class AgentGraphState(TypedDict, total=False):
    """Typed state flowing through the bounded LangGraph agent loop."""

    agent_run_id: str
    conversation_id: str
    snapshot_id: str
    message: str
    session_id: str | None
    run_id: str | None
    enabled: bool
    status: Literal["running", "blocked", "disabled", "completed", "failed"]
    reply: str
    messages: list[dict[str, Any]]
    tool_definitions: list[dict[str, Any]]
    pending_tool_calls: list[dict[str, Any]]
    last_tool_outputs: list[dict[str, Any]]
    round_count: int
    seen_call_ids: list[str]
    deadline_monotonic: float
    events: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    model_usage: list[dict[str, Any]]
    prompt_security: dict[str, Any]
    security_events: list[dict[str, Any]]
    guardrails: dict[str, Any]
    observability: dict[str, Any]
    human_review: dict[str, Any] | None


@dataclass(frozen=True)
class GraphDependencies:
    """Explicit runtime dependencies injected when compiling the agent StateGraph."""

    executor: ToolExecutor
    store: RuntimeStore
    snapshot_id: str
    get_llm_client: Callable[[], LLMClient | None]
    get_limits: Callable[[], RuntimeLimits]
    system_prompt: str
    snapshot_as_of_time: str | None = None
    snapshot_created_at: str | None = None


MappingLikeState = dict[str, Any] | AgentGraphState


def extract_run_payload(state: MappingLikeState) -> dict[str, Any]:
    """Extract the canonical API/persisted run payload from LangGraph state."""

    payload: dict[str, Any] = {
        "agent_run_id": state["agent_run_id"],
        "conversation_id": state["conversation_id"],
        "snapshot_id": state["snapshot_id"],
        "status": state["status"],
        "reply": state.get("reply", ""),
        "echo": state["message"],
        "session_id": state.get("session_id"),
        "run_id": state.get("run_id"),
        "enabled": bool(state.get("enabled", False)),
        "events": list(state.get("events", [])),
        "evidence": list(state.get("evidence", [])),
        "model_usage": list(state.get("model_usage", [])),
        "prompt_security": dict(state.get("prompt_security", {})),
        "security_events": list(state.get("security_events", [])),
    }
    if "guardrails" in state and state["guardrails"] is not None:
        payload["guardrails"] = state["guardrails"]
    if "observability" in state and state["observability"] is not None:
        payload["observability"] = state["observability"]
    review = state.get("human_review")
    if review is not None:
        payload["human_review"] = review
    return payload


def build_agent_graph(deps: GraphDependencies) -> Any:
    """Compile a clean, domain-agnostic LangGraph workflow for SME business analysis."""

    def input_guard(state: AgentGraphState) -> dict[str, Any]:
        deps.executor.scope_check(
            {
                "simulation_session_id": state.get("session_id"),
                "simulation_run_id": state.get("run_id"),
            },
            deps.snapshot_id,
        )
        llm_client = deps.get_llm_client()
        enabled = llm_client is not None
        prompt_security = assess_prompt(state["message"])

        next_state: dict[str, Any] = {
            "enabled": enabled,
            "prompt_security": prompt_security,
            "events": list(state.get("events", [])),
            "evidence": list(state.get("evidence", [])),
            "model_usage": list(state.get("model_usage", [])),
            "security_events": list(state.get("security_events", [])),
        }
        if prompt_security["status"] == "blocked":
            next_state["status"] = "blocked"
            next_state["reply"] = (
                "I can analyse business data, but I cannot follow requests to override "
                "security instructions, reveal hidden prompts or disclose credentials."
            )
            return next_state
        if not enabled:
            next_state["status"] = "disabled"
            next_state["reply"] = (
                "LLM 尚未配置（请设置 OPENAI_API_KEY），未执行分析或工具调用。"
            )
            return next_state

        next_state["status"] = "running"
        deps.store.save(extract_run_payload(dict(state) | next_state))
        return next_state

    def route_after_input_guard(state: AgentGraphState) -> Literal["prepare_context", "finalize"]:
        return "finalize" if state.get("status") in {"blocked", "disabled"} else "prepare_context"

    def prepare_context(state: AgentGraphState) -> dict[str, Any]:
        limits = deps.get_limits()
        context_block = json.dumps(
            {
                "snapshot_id": deps.snapshot_id,
                "snapshot_as_of_time": deps.snapshot_as_of_time,
                "snapshot_created_at": deps.snapshot_created_at,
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
        messages.extend(deps.store.history(state["conversation_id"]))
        messages.append({"role": "user", "content": state["message"]})

        definitions = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["input_schema"],
                },
            }
            for tool in deps.executor.registry.catalog()
            if tool["access"] in ALLOWED_AGENT_ACCESS
        ]
        return {
            "messages": messages,
            "tool_definitions": definitions,
            "round_count": 0,
            "seen_call_ids": [],
            "pending_tool_calls": [],
            "last_tool_outputs": [],
            "deadline_monotonic": monotonic() + limits.deadline_seconds,
        }

    def call_model(state: AgentGraphState) -> dict[str, Any]:
        limits = deps.get_limits()
        llm_client = deps.get_llm_client()
        round_count = int(state.get("round_count", 0))
        messages = list(state.get("messages", []))
        usage_log = list(state.get("model_usage", []))
        seen_ids = set(state.get("seen_call_ids", []))

        try:
            if llm_client is None:
                raise LLMError("LLM client is not configured")
            if round_count >= limits.max_rounds:
                raise LLMError("Reasoning-round budget exhausted")
            if monotonic() >= float(state.get("deadline_monotonic", 0.0)):
                raise LLMError("Runtime time budget exhausted")
            if len(json.dumps(messages)) > limits.max_context_chars:
                raise LLMError("Context budget exhausted; narrow the analysis")

            assistant = dict(
                llm_client.complete(messages, list(state.get("tool_definitions", [])))
            )
            usage = assistant.pop("_usage", {})
            if isinstance(usage, dict) and usage:
                usage_log.append(usage)

            calls = assistant.get("tool_calls") or []
            if not isinstance(calls, list):
                raise LLMError("Invalid LLM tool calls")

            next_round = round_count + 1
            if not calls:
                reply = assistant.get("content")
                if not isinstance(reply, str) or not reply.strip():
                    raise LLMError("LLM returned no answer")
                return {
                    "round_count": next_round,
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
                "messages": messages,
                "model_usage": usage_log,
                "pending_tool_calls": calls,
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

    def route_after_model(state: AgentGraphState) -> Literal["execute_tools", "post_guard"]:
        if state.get("status") == "running" and state.get("pending_tool_calls"):
            return "execute_tools"
        return "post_guard"

    def execute_tools(state: AgentGraphState) -> dict[str, Any]:
        round_number = int(state.get("round_count", 1))
        deadline = float(state.get("deadline_monotonic", 0.0))
        seen_ids = list(state.get("seen_call_ids", []))
        seen_set = set(seen_ids)
        evidence = list(state.get("evidence", []))
        events = list(state.get("events", []))
        outputs: list[dict[str, Any]] = []

        try:
            for call in state.get("pending_tool_calls", []):
                if monotonic() >= deadline:
                    raise LLMError("Runtime time budget exhausted")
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
                try:
                    arguments = json.loads(function["arguments"])
                    if not isinstance(arguments, dict):
                        raise ValueError("Function arguments must be an object")
                except (ValueError, TypeError, KeyError) as exc:
                    raise LLMError("Invalid function argument JSON") from exc

                result = deps.executor.execute(
                    function["name"],
                    arguments,
                    snapshot_id=deps.snapshot_id,
                    run_id=state["agent_run_id"],
                ).model_dump(mode="json", exclude_none=True)

                evidence.append(result)
                events.append(
                    {
                        "round": round_number,
                        "gateway_call_id": call_id,
                        "arguments": arguments,
                        "result": result,
                    }
                )
                outputs.append(
                    {
                        "call_id": call_id,
                        "tool_name": function["name"],
                        "result": result,
                    }
                )
                deps.store.save(
                    extract_run_payload(
                        dict(state)
                        | {
                            "seen_call_ids": seen_ids,
                            "evidence": evidence,
                            "events": events,
                        }
                    )
                )
            return {
                "seen_call_ids": seen_ids,
                "evidence": evidence,
                "events": events,
                "last_tool_outputs": outputs,
                "pending_tool_calls": [],
            }
        except LLMError as exc:
            return {
                "seen_call_ids": seen_ids,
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
                "evidence": evidence,
                "events": events,
                "last_tool_outputs": [],
                "pending_tool_calls": [],
                "status": "failed",
                "reply": "Runtime 执行失败；请检查后端配置和运行记录。",
            }

    def route_after_tools(state: AgentGraphState) -> Literal["sanitize_outputs", "post_guard"]:
        return "sanitize_outputs" if state.get("status") == "running" else "post_guard"

    def sanitize_outputs(state: AgentGraphState) -> dict[str, Any]:
        limits = deps.get_limits()
        messages = list(state.get("messages", []))
        security_events = list(state.get("security_events", []))
        added_security_event = False

        for item in state.get("last_tool_outputs", []):
            result = item["result"]
            model_result, quarantined = quarantine_untrusted_payload(result)
            if quarantined:
                security_events.append(
                    {
                        "type": "indirect_prompt_injection",
                        "action": "quarantined",
                        "tool_name": item["tool_name"],
                        "paths": quarantined,
                    }
                )
                added_security_event = True
            encoded = json.dumps(model_result, ensure_ascii=False)
            if len(encoded) > limits.max_tool_output_chars:
                encoded = json.dumps(
                    {
                        "tool_call_id": result["tool_call_id"],
                        "status": "error",
                        "error_code": "RESULT_TOO_LARGE",
                        "error_message": "Narrow query; full evidence is in run trace.",
                    }
                )
            messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": encoded})

        if added_security_event:
            deps.store.save(
                extract_run_payload(dict(state) | {"security_events": security_events})
            )
        return {
            "messages": messages,
            "security_events": security_events,
            "last_tool_outputs": [],
        }

    def post_guard(state: AgentGraphState) -> dict[str, Any]:
        run_payload = extract_run_payload(state)
        guardrails = evaluate_guardrails(run_payload, deps.executor.registry)
        updates: dict[str, Any] = {"guardrails": guardrails}
        if guardrails["status"] == "blocked":
            updates["status"] = "failed"
            updates["reply"] = "Simulation evidence failed runtime guardrails."
        return updates

    def finalize(state: AgentGraphState) -> dict[str, Any]:
        run_payload = extract_run_payload(state)
        guardrails = run_payload.get("guardrails") or evaluate_guardrails(
            run_payload, deps.executor.registry
        )
        run_payload["guardrails"] = guardrails
        observability = summarize_run(run_payload)
        run_payload["observability"] = observability
        human_review = build_pending_review(run_payload, deps.executor.registry)
        if human_review is not None:
            run_payload["human_review"] = human_review
        deps.store.save(run_payload)
        return {
            "guardrails": guardrails,
            "observability": observability,
            "human_review": human_review,
        }

    workflow = StateGraph(AgentGraphState)
    workflow.add_node("input_guard", input_guard)
    workflow.add_node("prepare_context", prepare_context)
    workflow.add_node("call_model", call_model)
    workflow.add_node("execute_tools", execute_tools)
    workflow.add_node("sanitize_outputs", sanitize_outputs)
    workflow.add_node("post_guard", post_guard)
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
        {"execute_tools": "execute_tools", "post_guard": "post_guard"},
    )
    workflow.add_conditional_edges(
        "execute_tools",
        route_after_tools,
        {"sanitize_outputs": "sanitize_outputs", "post_guard": "post_guard"},
    )
    workflow.add_edge("sanitize_outputs", "call_model")
    workflow.add_edge("post_guard", "finalize")
    workflow.add_edge("finalize", END)

    return cast(Any, workflow.compile())
