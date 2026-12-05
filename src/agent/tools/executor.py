"""ToolExecutor: turn one LLM tool call into one audited ``RuntimeToolResult``.

Every failure becomes an error *result* (never an exception), so the model can read the
error code and fix its own arguments on the next round:

    INVALID_ARGUMENTS  bad JSON, schema violation, or a handler ``ValueError``
    UNKNOWN_TOOL       name not registered
    SKILL_NOT_ACTIVE   tool belongs to a skill the model has not activated yet
    ACCESS_DENIED      tool's access mode is not allowed for the agent
    SCOPE_REJECTED     arguments reference a snapshot/session outside this request
    TOOL_FAILED        unexpected handler crash (details hidden from the model)
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import perf_counter
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from agent.guardrails.input_guard import ALLOWED_AGENT_ACCESS
from agent.tools.contracts import RuntimeToolResult, ToolExecutionContext, ToolSpec
from agent.tools.registry import ToolRegistry

ScopeCheck = Callable[[dict[str, Any], str], None]
AuditSink = Callable[[RuntimeToolResult, dict[str, Any], str, int], None]
BatchItem = tuple[RuntimeToolResult, dict[str, Any], ToolSpec[Any] | None]


class ToolRejected(Exception):
    """A call refused before or during execution, carrying the error code for the model."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not isinstance(raw, str):
        raise ToolRejected(
            "INVALID_ARGUMENTS", "Tool arguments must be a JSON object string or dict"
        )
    try:
        loaded = json.loads(raw or "{}")
    except ValueError as exc:
        raise ToolRejected("INVALID_ARGUMENTS", f"Malformed JSON arguments: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ToolRejected(
            "INVALID_ARGUMENTS",
            "Malformed JSON arguments: Tool arguments JSON must decode to an object",
        )
    return loaded


def _validate(spec: ToolSpec[Any], args: dict[str, Any]) -> BaseModel:
    try:
        validated: BaseModel = spec.input_model.model_validate(args)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(loc) for loc in err.get('loc', ()))}: {err.get('msg', 'invalid')}"
            for err in exc.errors()[:5]
        )
        raise ToolRejected("INVALID_ARGUMENTS", f"Invalid tool arguments: {details}") from exc
    return validated


def _unpack_call(call: dict[str, Any]) -> tuple[str, str, Any]:
    func = call.get("function") if isinstance(call, dict) else None
    func = func if isinstance(func, dict) else {}
    return str(call.get("id") or uuid4()), str(func.get("name") or ""), func.get("arguments")


def _reference_id(data: dict[str, Any], fallback: str) -> str:
    """The most specific ID in a result, used as the audit row's reference."""

    for key in ("alternative_run_id", "baseline_run_id", "simulation_run_id", "activated_skill"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    snapshot_id = data.get("snapshot_id")
    return snapshot_id if isinstance(snapshot_id, str) and snapshot_id else fallback


class ToolExecutor:
    """Execute tool calls with live context injection, parallel reads, and one audit row each."""

    def __init__(
        self,
        registry: ToolRegistry,
        scope_check: ScopeCheck,
        audit: AuditSink | None = None,
        *,
        max_workers: int = 4,
    ) -> None:
        self.registry = registry
        self.scope_check = scope_check
        self.audit = audit
        self.max_workers = max(1, max_workers)

    def _authorize(self, name: str, active_skills: Sequence[str] | None) -> ToolSpec[Any]:
        spec = self.registry.get(name)
        if spec is None:
            raise ToolRejected("UNKNOWN_TOOL", f"Tool {name!r} is not registered.")
        if active_skills is not None:
            unlocked = {"core", *(skill for skill in active_skills if skill)}
            if not unlocked.intersection(spec.skill_tags):
                required = ", ".join(spec.skill_tags)
                raise ToolRejected(
                    "SKILL_NOT_ACTIVE",
                    f"Call activate_skill({required!r}) before calling {spec.name}.",
                )
        if spec.access not in ALLOWED_AGENT_ACCESS:
            raise ToolRejected("ACCESS_DENIED", "Tool access mode is not permitted.")
        return spec

    def execute_one(
        self,
        *,
        call_id: str,
        tool_name: str,
        raw_arguments: Any,
        ctx: ToolExecutionContext,
        active_skills: Sequence[str] | None = None,
    ) -> tuple[RuntimeToolResult, dict[str, Any]]:
        """Parse → authorize → validate → scope-check → run → audit."""

        started = perf_counter()
        spec = self.registry.get(tool_name)
        args: dict[str, Any] = {}

        def finish(**fields: Any) -> tuple[RuntimeToolResult, dict[str, Any]]:
            if spec is not None:
                fields.update(access=spec.access, state_type=spec.state_type)
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=spec.name if spec else (tool_name or "unknown"),
                status="error" if "error_code" in fields else "ok",
                snapshot_id=ctx.snapshot_id,
                **fields,
            )
            if self.audit is not None:
                elapsed_ms = int((perf_counter() - started) * 1000)
                self.audit(result, args, ctx.agent_run_id, elapsed_ms)
            return result, args

        try:
            args = _parse_arguments(raw_arguments)
            spec = self._authorize(tool_name, active_skills)
            validated = _validate(spec, args)
            try:
                self.scope_check(args, ctx.snapshot_id)
            except ValueError as exc:
                raise ToolRejected("SCOPE_REJECTED", str(exc)) from exc
            data = spec.handler(validated, ctx)
        except ToolRejected as exc:
            return finish(error_code=exc.code, error_message=exc.message[:300])
        except ValueError as exc:  # handler says the arguments make no sense for this data
            return finish(error_code="INVALID_ARGUMENTS", error_message=str(exc)[:300])
        except Exception:  # never leak SQL tracebacks or host paths to the model/browser
            return finish(error_code="TOOL_FAILED", error_message="Business tool execution failed.")
        return finish(data=data, reference_id=_reference_id(data, ctx.snapshot_id))

    def execute_batch(
        self,
        calls: Sequence[dict[str, Any]],
        *,
        ctx: ToolExecutionContext,
        active_skills: Sequence[str] | None = None,
        cancel_event: Event | None = None,
    ) -> list[BatchItem]:
        """Run one round of calls in order. Pure-read batches fan out to a thread pool."""

        requests = [_unpack_call(call) for call in calls]
        specs = [self.registry.get(name) for _, name, _ in requests]

        def run(request: tuple[str, str, Any]) -> tuple[RuntimeToolResult, dict[str, Any]]:
            call_id, name, raw_args = request
            return self.execute_one(
                call_id=call_id,
                tool_name=name,
                raw_arguments=raw_args,
                ctx=ctx,
                active_skills=active_skills,
            )

        all_reads = all(
            spec is not None and spec.access == "read" and spec.name != "activate_skill"
            for spec in specs
        )
        if all_reads and len(requests) > 1:
            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(requests))) as pool:
                outcomes = list(pool.map(run, requests))
        else:
            outcomes = []
            for request in requests:
                if cancel_event is not None and cancel_event.is_set():
                    break
                outcomes.append(run(request))
        return [(result, args, spec) for (result, args), spec in zip(outcomes, specs, strict=False)]
