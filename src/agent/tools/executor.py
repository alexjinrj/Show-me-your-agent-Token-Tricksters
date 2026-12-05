"""Bounded ToolExecutor supporting parallel read-only fan-out and argument self-correction."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import perf_counter
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from agent.guardrails.input_guard import ALLOWED_AGENT_ACCESS
from agent.tools.contracts import RuntimeToolResult, ToolExecutionContext, ToolSpec
from agent.tools.registry import ToolRegistry


def _format_validation_error(exc: ValidationError) -> str:
    parts = [
        f"{'.'.join(str(loc) for loc in err.get('loc', ()))}: {err.get('msg', 'invalid')}"
        for err in exc.errors()[:5]
    ]
    return "Invalid tool arguments: " + "; ".join(parts)


class ToolExecutor:
    """Execute bounded tools with dynamic context injection, parallel reads, and single audit."""

    def __init__(
        self,
        registry: ToolRegistry,
        scope_check: Callable[[dict[str, Any], str], None],
        audit: Callable[[RuntimeToolResult, dict[str, Any], str, int], None] | None = None,
        *,
        max_workers: int = 4,
    ) -> None:
        self.registry = registry
        self.scope_check = scope_check
        self.audit = audit
        self.max_workers = max(1, max_workers)

    def execute_one(
        self,
        *,
        call_id: str,
        tool_name: str,
        raw_arguments: Any,
        ctx: ToolExecutionContext,
        active_skills: Sequence[str] | None = None,
    ) -> tuple[RuntimeToolResult, dict[str, Any]]:
        """Parse/validate one call, enforce skill/scope guards, execute handler, and audit."""

        started = perf_counter()
        parsed_args: dict[str, Any] = {}

        # Step 1: Parse raw JSON arguments cleanly so bad LLM JSON returns self-correction error.
        if isinstance(raw_arguments, dict):
            parsed_args = dict(raw_arguments)
        elif isinstance(raw_arguments, str):
            try:
                loaded = json.loads(raw_arguments or "{}")
                if not isinstance(loaded, dict):
                    raise ValueError("Tool arguments JSON must decode to an object")
                parsed_args = loaded
            except ValueError as exc:
                result = RuntimeToolResult(
                    tool_call_id=call_id,
                    tool_name=tool_name or "unknown",
                    status="error",
                    snapshot_id=ctx.snapshot_id,
                    error_code="INVALID_ARGUMENTS",
                    error_message=f"Malformed JSON arguments: {exc}",
                )
                self._emit_audit(result, {}, ctx.agent_run_id, started)
                return result, {}
        else:
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=tool_name or "unknown",
                status="error",
                snapshot_id=ctx.snapshot_id,
                error_code="INVALID_ARGUMENTS",
                error_message="Tool arguments must be a JSON object string or dict",
            )
            self._emit_audit(result, {}, ctx.agent_run_id, started)
            return result, {}

        # Step 2: Resolve ToolSpec and verify access + skill unlock policy.
        spec = self.registry.get(tool_name)
        if spec is None:
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=tool_name or "unknown",
                status="error",
                snapshot_id=ctx.snapshot_id,
                error_code="UNKNOWN_TOOL",
                error_message=f"Tool {tool_name!r} is not registered.",
            )
            self._emit_audit(result, parsed_args, ctx.agent_run_id, started)
            return result, parsed_args

        if active_skills is not None:
            allowed_tags = {"core", *(skill for skill in active_skills if skill)}
            if not any(tag in allowed_tags for tag in spec.skill_tags):
                required = ", ".join(spec.skill_tags)
                result = RuntimeToolResult(
                    tool_call_id=call_id,
                    tool_name=spec.name,
                    status="error",
                    access=spec.access,
                    state_type=spec.state_type,
                    snapshot_id=ctx.snapshot_id,
                    error_code="SKILL_NOT_ACTIVE",
                    error_message=f"Call activate_skill({required!r}) before calling {spec.name}.",
                )
                self._emit_audit(result, parsed_args, ctx.agent_run_id, started)
                return result, parsed_args

        if spec.access not in ALLOWED_AGENT_ACCESS:
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=spec.name,
                status="error",
                access=spec.access,
                state_type=spec.state_type,
                snapshot_id=ctx.snapshot_id,
                error_code="ACCESS_DENIED",
                error_message="Tool access mode is not permitted.",
            )
            self._emit_audit(result, parsed_args, ctx.agent_run_id, started)
            return result, parsed_args

        # Step 3: Validate against typed Pydantic input_model + verify snapshot scope.
        try:
            validated = spec.input_model.model_validate(parsed_args)
            self.scope_check(parsed_args, ctx.snapshot_id)
        except ValidationError as exc:
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=spec.name,
                status="error",
                access=spec.access,
                state_type=spec.state_type,
                snapshot_id=ctx.snapshot_id,
                error_code="INVALID_ARGUMENTS",
                error_message=_format_validation_error(exc)[:300],
            )
            self._emit_audit(result, parsed_args, ctx.agent_run_id, started)
            return result, parsed_args
        except ValueError as exc:
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=spec.name,
                status="error",
                access=spec.access,
                state_type=spec.state_type,
                snapshot_id=ctx.snapshot_id,
                error_code="SCOPE_REJECTED",
                error_message=str(exc)[:300],
            )
            self._emit_audit(result, parsed_args, ctx.agent_run_id, started)
            return result, parsed_args

        # Step 4: Invoke the strongly-typed tool handler with live ToolExecutionContext.
        try:
            raw_data = spec.handler(validated, ctx)
            reference_id = self._pick_reference_id(raw_data, ctx.snapshot_id)
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=spec.name,
                status="ok",
                access=spec.access,
                state_type=spec.state_type,
                snapshot_id=ctx.snapshot_id,
                reference_id=reference_id,
                data=raw_data,
            )
        except ValueError as exc:
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=spec.name,
                status="error",
                access=spec.access,
                state_type=spec.state_type,
                snapshot_id=ctx.snapshot_id,
                error_code="INVALID_ARGUMENTS",
                error_message=str(exc)[:300],
            )
        except Exception:
            # Never expose raw SQL tracebacks or host paths to the model/browser.
            result = RuntimeToolResult(
                tool_call_id=call_id,
                tool_name=spec.name,
                status="error",
                access=spec.access,
                state_type=spec.state_type,
                snapshot_id=ctx.snapshot_id,
                error_code="TOOL_FAILED",
                error_message="Business tool execution failed.",
            )

        self._emit_audit(result, parsed_args, ctx.agent_run_id, started)
        return result, parsed_args

    def execute_batch(
        self,
        calls: Sequence[dict[str, Any]],
        *,
        ctx: ToolExecutionContext,
        active_skills: Sequence[str] | None = None,
        cancel_event: Event | None = None,
    ) -> list[tuple[RuntimeToolResult, dict[str, Any], ToolSpec[Any] | None]]:
        """Execute pending calls in parallel when all are read-only, preserving call order."""

        if not calls:
            return []

        parsed_requests: list[tuple[str, str, Any, ToolSpec[Any] | None]] = []
        all_parallel_reads = True
        for raw_call in calls:
            func = raw_call.get("function") if isinstance(raw_call, dict) else None
            name = str(func.get("name") or "") if isinstance(func, dict) else ""
            raw_args = func.get("arguments") if isinstance(func, dict) else "{}"
            call_id = str(raw_call.get("id") or uuid4())
            spec = self.registry.get(name)
            if spec is None or spec.access != "read" or name == "activate_skill":
                all_parallel_reads = False
            parsed_requests.append((call_id, name, raw_args, spec))

        if all_parallel_reads and len(parsed_requests) > 1:
            workers = min(self.max_workers, len(parsed_requests))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(
                        self.execute_one,
                        call_id=call_id,
                        tool_name=name,
                        raw_arguments=raw_args,
                        ctx=ctx,
                        active_skills=active_skills,
                    )
                    for call_id, name, raw_args, _ in parsed_requests
                ]
                ordered: list[tuple[RuntimeToolResult, dict[str, Any], ToolSpec[Any] | None]] = []
                for idx, future in enumerate(futures):
                    res, args_dict = future.result()
                    ordered.append((res, args_dict, parsed_requests[idx][3]))
                return ordered

        results: list[tuple[RuntimeToolResult, dict[str, Any], ToolSpec[Any] | None]] = []
        for call_id, name, raw_args, spec in parsed_requests:
            if cancel_event is not None and cancel_event.is_set():
                break
            res, args_dict = self.execute_one(
                call_id=call_id,
                tool_name=name,
                raw_arguments=raw_args,
                ctx=ctx,
                active_skills=active_skills,
            )
            results.append((res, args_dict, spec))
        return results

    def _emit_audit(
        self,
        result: RuntimeToolResult,
        arguments: dict[str, Any],
        run_id: str,
        started: float,
    ) -> None:
        if self.audit is not None:
            elapsed_ms = int((perf_counter() - started) * 1000)
            self.audit(result, arguments, run_id, elapsed_ms)

    @staticmethod
    def _pick_reference_id(data: dict[str, Any], fallback_snapshot_id: str) -> str:
        for key in (
            "alternative_run_id",
            "baseline_run_id",
            "simulation_run_id",
            "activated_skill",
            "snapshot_id",
        ):
            val = data.get(key)
            if isinstance(val, str) and val:
                return val
        return fallback_snapshot_id
