from __future__ import annotations

import pytest
from pydantic import BaseModel, ConfigDict

from agent.tools import ToolRegistry, ToolSpec


class _EchoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int


class _SimInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workers: int


def test_registry_filters_tools_by_active_skills() -> None:
    core_spec = ToolSpec(
        name="read_metric",
        description="Read a metric.",
        input_model=_EchoInput,
        access="read",
        handler=lambda inp, ctx: {"value": inp.value},
        skill_tags=("core",),
    )
    sim_spec = ToolSpec(
        name="sim_workers",
        description="Simulate workers.",
        input_model=_SimInput,
        access="simulate",
        handler=lambda inp, ctx: {"workers": inp.workers},
        skill_tags=("scenario-simulation",),
        verifier="matched_simulation",
        state_type="simulated",
    )
    registry = ToolRegistry([core_spec, sim_spec])

    # Default base turn only exposes core tools.
    base_names = [s["function"]["name"] for s in registry.openai_tool_schemas([])]
    assert base_names == ["read_metric"]

    # After activating scenario-simulation, both tools become visible.
    active_names = [
        s["function"]["name"] for s in registry.openai_tool_schemas(["scenario-simulation"])
    ]
    assert active_names == ["read_metric", "sim_workers"]
    assert registry.get("sim_workers") is sim_spec


def test_registry_rejects_write_access_and_duplicate_names() -> None:
    core_spec = ToolSpec(
        name="read_metric",
        description="Read a metric.",
        input_model=_EchoInput,
        access="read",
        handler=lambda inp, ctx: {"value": inp.value},
    )
    registry = ToolRegistry([core_spec])
    with pytest.raises(ValueError):
        registry.register(core_spec)

    bad_spec = ToolSpec(
        name="mutate_db",
        description="Not allowed",
        input_model=_EchoInput,
        access="write",  # type: ignore[arg-type]
        handler=lambda inp, ctx: {},
    )
    with pytest.raises(ValueError):
        registry.register(bad_spec)
