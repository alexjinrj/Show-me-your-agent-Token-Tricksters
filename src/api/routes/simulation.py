"""Simulation sandbox routes: isolated sessions, scenario events, runs, and comparisons."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from api.app import get_context
from api.context import DemoContext
from api.schemas import (
    CompareRequest,
    EventRequest,
    ForkRequest,
    PresetRequest,
    RunRequest,
    RunSpec,
    SessionCreateRequest,
)
from domain.serialization import canonical_data
from domain.simulation.engine import validate_definition_override
from domain.simulation.levers import simulation_levers
from domain.simulation.models import ScenarioEvent, SimulationRunResult, SimulationSession
from domain.simulation.scenarios import (
    expedited_supplier_delivery,
    warehouse_capacity_increase,
)
from domain.snapshot.models import snapshot_fingerprint

# ---------------------------------------------------------------------------
# Routers & Shared Dependencies
# ---------------------------------------------------------------------------

sessions_router = APIRouter(prefix="/api/sessions", tags=["sessions"])
simulation_router = APIRouter(prefix="/api", tags=["simulation"])
ROUTERS = (sessions_router, simulation_router)

ContextDependency = Annotated[DemoContext, Depends(get_context)]


def _serialize(session: SimulationSession) -> dict[str, Any]:
    return session.model_dump(mode="python")


def _run_spec(context: DemoContext, spec: RunSpec) -> tuple[SimulationRunResult, bool]:
    """Run one session on the current frozen snapshot; also report whether it stayed unchanged.

    The simulator only ever receives the ``DataSnapshot`` object, never a database handle.
    """

    snapshot = context.base_snapshot()
    before = snapshot_fingerprint(snapshot)
    result = context.simulations.run_session(
        spec.session_id,
        snapshot,
        horizon_days=spec.horizon_days,
        random_seed=spec.random_seed,
    )
    return result, snapshot_fingerprint(snapshot) == before


# ---------------------------------------------------------------------------
# 1. Isolated Simulation Sessions & Event Injection
# ---------------------------------------------------------------------------


@sessions_router.post("", status_code=201)
def create_session(
    request: SessionCreateRequest,
    context: ContextDependency,
) -> dict[str, Any]:
    snapshot_id = request.base_snapshot_id or context.base_snapshot_id
    try:
        session = context.simulations.create_session(snapshot_id, request.name, request.description)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _serialize(session)


@sessions_router.get("/{session_id}")
def get_session(
    session_id: str,
    context: ContextDependency,
) -> dict[str, Any]:
    try:
        session = context.simulations.get_session(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _serialize(session)


@sessions_router.post("/{session_id}/events")
def add_event(
    session_id: str,
    event: EventRequest,
    context: ContextDependency,
) -> dict[str, Any]:
    try:
        scenario_event = event.to_scenario_event()
        if scenario_event.event_type in {"activity_duration_changed", "process_parameter_changed"}:
            validate_definition_override(context.process_catalog, scenario_event)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        session = context.simulations.add_event(session_id, scenario_event)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _serialize(session)


@sessions_router.post("/{session_id}/events/preset")
def add_preset_event(
    session_id: str,
    request: PresetRequest,
    context: ContextDependency,
) -> dict[str, Any]:
    scenario_event: ScenarioEvent
    if request.preset == "warehouse_capacity_increase":
        scenario_event = warehouse_capacity_increase(workers=request.workers)
    else:
        scenario_event = expedited_supplier_delivery(
            request.purchase_order_number, days=request.days
        )
    try:
        session = context.simulations.add_event(session_id, scenario_event)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _serialize(session)


@sessions_router.post("/{session_id}/fork", status_code=201)
def fork_session(
    session_id: str,
    request: ForkRequest,
    context: ContextDependency,
) -> dict[str, Any]:
    try:
        child = context.simulations.fork_session(session_id, request.name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _serialize(child)


# ---------------------------------------------------------------------------
# 2. SimPy Discrete-Event Execution & Matched Baseline/Alternative Compare
# ---------------------------------------------------------------------------


@simulation_router.get("/v1/simulation/levers")
def get_simulation_levers(context: ContextDependency) -> dict[str, Any]:
    """Every parameter a scenario can change, with its current value in the base snapshot."""

    return dict(canonical_data(simulation_levers(context.base_snapshot(), context.process_catalog)))


@simulation_router.post("/sessions/{session_id}/run")
def run_session(
    session_id: str,
    request: RunRequest,
    context: ContextDependency,
) -> dict[str, Any]:
    """Run an isolated SimPy simulation for one session and prove Actual State stayed untouched."""

    # Step 1: Validate that the target simulation session exists before computing.
    spec = RunSpec(
        session_id=session_id,
        horizon_days=request.horizon_days,
        random_seed=request.random_seed,
    )
    try:
        context.simulations.get_session(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # Step 2: Run against the frozen DataSnapshot and report whether it stayed unchanged.
    try:
        result, unchanged = _run_spec(context, spec)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    payload = result.model_dump(mode="python")
    payload["actual_state_unchanged"] = unchanged
    if not request.include_trace:
        payload.pop("event_trace", None)
        payload.pop("checkpoints", None)
        payload.pop("accounting_impacts", None)
    return payload


@simulation_router.post("/compare")
def compare(
    request: CompareRequest,
    context: ContextDependency,
) -> dict[str, Any]:
    """Execute matched baseline and alternative simulation specs and compute metric deltas."""

    # Step 1: Verify both sessions exist before launching SimPy runs.
    try:
        context.simulations.get_session(request.baseline.session_id)
        context.simulations.get_session(request.alternative.session_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # Step 2: Execute both detached simulation runs and compute deterministic metric deltas.
    try:
        baseline, baseline_unchanged = _run_spec(context, request.baseline)
        alternative, alternative_unchanged = _run_spec(context, request.alternative)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    comparison = context.simulations.compare_runs(baseline, alternative)

    # Step 3: Return both run summaries alongside their structured metric comparison.
    baseline_payload: dict[str, Any] = {
        "simulation_run_id": baseline.simulation_run_id,
        "result_hash": baseline.result_hash,
        "summary_metrics": baseline.summary_metrics.model_dump(mode="python"),
        "node_timeline": [entry.model_dump(mode="python") for entry in baseline.node_timeline],
        "actual_state_unchanged": baseline_unchanged,
    }
    alternative_payload: dict[str, Any] = {
        "simulation_run_id": alternative.simulation_run_id,
        "result_hash": alternative.result_hash,
        "summary_metrics": alternative.summary_metrics.model_dump(mode="python"),
        "node_timeline": [entry.model_dump(mode="python") for entry in alternative.node_timeline],
        "actual_state_unchanged": alternative_unchanged,
    }
    if request.include_trace:
        baseline_payload["event_trace"] = [
            event.model_dump(mode="python") for event in baseline.event_trace
        ]
        baseline_payload["accounting_impacts"] = [
            impact.model_dump(mode="python") for impact in baseline.accounting_impacts
        ]
        alternative_payload["event_trace"] = [
            event.model_dump(mode="python") for event in alternative.event_trace
        ]
        alternative_payload["accounting_impacts"] = [
            impact.model_dump(mode="python") for impact in alternative.accounting_impacts
        ]

    return {
        "baseline": baseline_payload,
        "alternative": alternative_payload,
        "comparison": comparison,
    }
