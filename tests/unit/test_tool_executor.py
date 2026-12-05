from __future__ import annotations

from threading import Barrier
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent.tools import ToolExecutionContext, ToolExecutor, ToolRegistry, ToolSpec


class _SlowReadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: int = Field(ge=1)


def test_executor_runs_readonly_batch_in_parallel_preserving_order() -> None:
    barrier = Barrier(2, timeout=3.0)

    def parallel_handler(inp: _SlowReadInput, ctx: ToolExecutionContext) -> dict[str, Any]:
        # Only succeeds if both invocations execute concurrently on the ThreadPoolExecutor.
        barrier.wait()
        return {"item": inp.item, "snapshot_id": ctx.snapshot_id}

    audits: list[tuple[str, str]] = []
    registry = ToolRegistry(
        [
            ToolSpec(
                name="slow_read",
                description="Concurrent read test",
                input_model=_SlowReadInput,
                access="read",
                handler=parallel_handler,
                skill_tags=("core",),
            )
        ]
    )
    executor = ToolExecutor(
        registry,
        lambda args, snap: None,
        audit=lambda res, args, run_id, ms: audits.append((res.tool_call_id, res.status)),
        max_workers=4,
    )
    ctx = ToolExecutionContext(snapshot_id="snap-live", agent_run_id="run-1", conversation_id="c1")
    results = executor.execute_batch(
        [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "slow_read", "arguments": '{"item": 10}'},
            },
            {
                "id": "c2",
                "type": "function",
                "function": {"name": "slow_read", "arguments": '{"item": 20}'},
            },
        ],
        ctx=ctx,
    )

    assert [r.tool_call_id for r, _, _ in results] == ["c1", "c2"]
    assert [r.data["item"] for r, _, _ in results] == [10, 20]
    assert all(r.data["snapshot_id"] == "snap-live" for r, _, _ in results)
    assert set(audits) == {("c1", "ok"), ("c2", "ok")}


def test_executor_wraps_argument_errors_for_llm_self_correction() -> None:
    registry = ToolRegistry(
        [
            ToolSpec(
                name="strict_read",
                description="Strict args",
                input_model=_SlowReadInput,
                access="read",
                handler=lambda inp, ctx: {"item": inp.item},
                skill_tags=("core",),
            ),
            ToolSpec(
                name="locked_sim",
                description="Needs skill",
                input_model=_SlowReadInput,
                access="simulate",
                handler=lambda inp, ctx: {},
                skill_tags=("scenario-simulation",),
            ),
        ]
    )
    executor = ToolExecutor(registry, lambda args, snap: None)
    ctx = ToolExecutionContext(snapshot_id="snap-live", agent_run_id="run-1", conversation_id="c1")

    bad_json, _ = executor.execute_one(
        call_id="c-bad-json",
        tool_name="strict_read",
        raw_arguments="{not valid json",
        ctx=ctx,
    )
    assert bad_json.status == "error"
    assert bad_json.error_code == "INVALID_ARGUMENTS"

    bad_schema, _ = executor.execute_one(
        call_id="c-bad-schema",
        tool_name="strict_read",
        raw_arguments='{"item": -5}',
        ctx=ctx,
    )
    assert bad_schema.status == "error"
    assert bad_schema.error_code == "INVALID_ARGUMENTS"

    locked, _ = executor.execute_one(
        call_id="c-locked",
        tool_name="locked_sim",
        raw_arguments='{"item": 1}',
        ctx=ctx,
        active_skills=[],
    )
    assert locked.status == "error"
    assert locked.error_code == "SKILL_NOT_ACTIVE"
