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
from domain.models import ScenarioEvent, SimulationRunResult, SimulationSession
from domain.simulation.scenarios import (
    expedited_supplier_delivery,
    warehouse_capacity_increase,
)

# ---------------------------------------------------------------------------
# Routers & Shared Dependencies
# ---------------------------------------------------------------------------

sessions_router = APIRouter(prefix="/api/sessions", tags=["sessions"])
simulation_router = APIRouter(prefix="/api", tags=["simulation"])
ROUTERS = (sessions_router, simulation_router)

ContextDependency = Annotated[DemoContext, Depends(get_context)]


def _serialize(session: SimulationSession) -> dict[str, Any]:
    return session.model_dump(mode="python")


def _run_spec(context: DemoContext, spec: RunSpec) -> SimulationRunResult:
    """Execute one run against a fresh, detached snapshot bundle.

    ``context.base_snapshot()`` returns an immutable ``DataSnapshot`` (frozen
    pydantic models) with no ORM session attached, guaranteeing the simulation
    never receives a writable database handle.
    """

    snapshot = context.base_snapshot()
    return context.simulations.run_session(
        spec.session_id,
        snapshot,
        horizon_days=spec.horizon_days,
        random_seed=spec.random_seed,
    )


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

    # Step 2: Capture pre-run Actual State hash and run against the frozen DataSnapshot.
    actual_hash_before = context.base_manifest().content_hash
    try:
        result = _run_spec(context, spec)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Step 3: Verify snapshot immutability and attach the flag to the response payload.
    actual_hash_after = context.base_manifest().content_hash
    payload = result.model_dump(mode="python")
    payload["actual_state_unchanged"] = actual_hash_before == actual_hash_after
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
        baseline = _run_spec(context, request.baseline)
        alternative = _run_spec(context, request.alternative)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    comparison = context.simulations.compare_runs(baseline, alternative)

    # Step 3: Return both run summaries alongside their structured metric comparison.
    return {
        "baseline": {
            "simulation_run_id": baseline.simulation_run_id,
            "result_hash": baseline.result_hash,
            "summary_metrics": baseline.summary_metrics.model_dump(mode="python"),
        },
        "alternative": {
            "simulation_run_id": alternative.simulation_run_id,
            "result_hash": alternative.result_hash,
            "summary_metrics": alternative.summary_metrics.model_dump(mode="python"),
        },
        "comparison": comparison,
    }
