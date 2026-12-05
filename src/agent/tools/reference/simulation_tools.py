"""What-if simulation tools: any operation-model parameter, matched baseline vs alternative.

* ``list_simulation_levers``  every adjustable parameter and its current value
                              (``domain.simulation.levers``)
* ``run_what_if_simulation``  apply 1–8 changes to an isolated copy, run baseline and
                              alternative with the same horizon and seed, and compare: overall
                              metrics plus which process steps end up with more or fewer orders

Both only receive ``load_snapshot`` and the simulation store; actual data is never written.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent.tools.contracts import ToolExecutionContext, ToolSpec
from db.simulation_store import SimulationService
from domain.process.catalog import RuntimeProcessCatalog
from domain.serialization import canonical_data
from domain.simulation.engine import validate_definition_override
from domain.simulation.levers import simulation_levers
from domain.simulation.models import ScenarioEvent, SimulationRunResult
from domain.simulation.state import snapshot_to_state
from domain.snapshot.models import DataSnapshot, SnapshotLoader, snapshot_fingerprint

Day = Annotated[int, Field(default=0, ge=0, le=365, description="Simulation day it takes effect")]


class _Change(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StaffChange(_Change):
    type: Literal["staff"]
    resource_type: str = Field(description="Staff pool, e.g. warehouse_staff, finance_staff")
    delta: int = Field(ge=-50, le=50, description="People added (+) or removed (-); not 0")
    day: Day = 0


class StepDurationChange(_Change):
    type: Literal["step_duration"]
    process_id: str
    step: str = Field(description="Step id from list_simulation_levers.step_durations")
    hours: Decimal = Field(gt=0, le=8760, description="New hours per unit of work at this step")
    day: Day = 0


class ProcessParameterChange(_Change):
    type: Literal["process_parameter"]
    process_id: str
    parameter: str = Field(description="e.g. customer_payment_delay_hours")
    value: Decimal = Field(gt=0, le=8760, description="New value in hours")
    day: Day = 0


class SupplierDeliveryChange(_Change):
    type: Literal["supplier_delivery"]
    days: int = Field(ge=-60, le=60, description="Negative = arrives earlier; not 0")
    purchase_order: str | None = Field(default=None, description="Default: next PO due")


class StockArrivalChange(_Change):
    type: Literal["stock_arrival"]
    sku: str
    quantity: Decimal = Field(gt=0)
    day: Day = 0


class NewOrderChange(_Change):
    type: Literal["new_order"]
    sku: str
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal | None = Field(default=None, gt=0, description="Default: list price")
    priority: int = Field(default=0, ge=0, le=10)
    day: Day = 0


Change = Annotated[
    StaffChange
    | StepDurationChange
    | ProcessParameterChange
    | SupplierDeliveryChange
    | StockArrivalChange
    | NewOrderChange,
    Field(discriminator="type"),
]


class WhatIfSimulationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changes: list[Change] = Field(
        min_length=1,
        max_length=8,
        description="Changes for the alternative scenario only (see list_simulation_levers).",
    )
    horizon_days: int = Field(default=30, ge=1, le=365)
    random_seed: int = Field(default=42, ge=0)


class ListLeversInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _to_event(change: Change) -> ScenarioEvent:
    day = Decimal(getattr(change, "day", 0))
    match change:
        case StaffChange():
            if change.delta == 0:
                raise ValueError("staff delta must not be 0")
            return ScenarioEvent(
                event_type="resource_capacity_changed",
                effective_day=day,
                payload={"resource_type": change.resource_type, "capacity_delta": change.delta},
            )
        case StepDurationChange():
            return ScenarioEvent(
                event_type="activity_duration_changed",
                effective_day=day,
                payload={
                    "process_id": change.process_id,
                    "activity_id": change.step,
                    "hours": str(change.hours),
                },
            )
        case ProcessParameterChange():
            return ScenarioEvent(
                event_type="process_parameter_changed",
                effective_day=day,
                payload={
                    "process_id": change.process_id,
                    "parameter": change.parameter,
                    "value": str(change.value),
                },
            )
        case SupplierDeliveryChange():
            if change.days == 0:
                raise ValueError("supplier delivery days must not be 0")
            payload: dict[str, Any] = {"days_delta": str(change.days)}
            if change.purchase_order:
                payload["purchase_order_number"] = change.purchase_order
            return ScenarioEvent(
                event_type="supplier_delivery_delayed", effective_day=Decimal(0), payload=payload
            )
        case StockArrivalChange():
            return ScenarioEvent(
                event_type="inventory_replenishment",
                effective_day=day,
                payload={"sku": change.sku, "quantity": str(change.quantity)},
            )
        case NewOrderChange():
            order: dict[str, Any] = {
                "sku": change.sku,
                "quantity": str(change.quantity),
                "priority": change.priority,
            }
            if change.unit_price is not None:
                order["unit_price"] = str(change.unit_price)
            return ScenarioEvent(event_type="order_arrival", effective_day=day, payload=order)
    raise ValueError(f"unsupported change: {change!r}")


def _check(
    changes: list[Change], snapshot: DataSnapshot, catalog: RuntimeProcessCatalog
) -> list[ScenarioEvent]:
    """Turn changes into events, rejecting unknown pools / SKUs / POs / steps up front."""

    state = snapshot_to_state(snapshot)
    pools = state.resource_capacities
    skus = state.item_prices
    events = []
    for change in changes:
        event = _to_event(change)
        if isinstance(change, StaffChange):
            if change.resource_type not in pools:
                raise ValueError(
                    f"unknown staff pool {change.resource_type!r}; allowed={sorted(pools)}"
                )
            if pools[change.resource_type] + change.delta < 1:
                raise ValueError(
                    f"{change.resource_type} has {pools[change.resource_type]} people; "
                    "it cannot go below 1"
                )
        elif isinstance(change, StockArrivalChange | NewOrderChange) and change.sku not in skus:
            raise ValueError(f"unknown SKU {change.sku!r}; see list_simulation_levers.stock")
        elif isinstance(change, SupplierDeliveryChange) and change.purchase_order:
            numbers = {
                str(r.data.get("object_number"))
                for r in state.records_of_type("purchase_order")
                if r.data.get("status") not in {"received", "invoiced", "paid"}
            }
            if change.purchase_order not in numbers:
                raise ValueError(
                    f"{change.purchase_order!r} is not an open purchase order; "
                    "see list_simulation_levers.open_purchase_orders"
                )
        elif isinstance(change, StepDurationChange | ProcessParameterChange):
            validate_definition_override(catalog, event)
        events.append(event)
    return events


def _step_changes(baseline: SimulationRunResult, alternative: SimulationRunResult) -> list[Any]:
    """Process steps whose end-of-horizon queue or blocked count differs between the runs."""

    if not baseline.node_timeline or not alternative.node_timeline:
        return []
    base, alt = baseline.node_timeline[-1].nodes, alternative.node_timeline[-1].nodes
    changed: list[dict[str, Any]] = []
    for step in sorted(set(base) | set(alt)):
        b, a = base.get(step), alt.get(step)
        b_q, a_q = (b.queued if b else 0), (a.queued if a else 0)
        b_bl, a_bl = (b.blocked if b else 0), (a.blocked if a else 0)
        if (b_q, b_bl) != (a_q, a_bl):
            changed.append(
                {
                    "step": step,
                    "queued": {"baseline": b_q, "alternative": a_q, "difference": a_q - b_q},
                    "blocked": {"baseline": b_bl, "alternative": a_bl, "difference": a_bl - b_bl},
                }
            )
    return sorted(changed, key=lambda c: -abs(c["queued"]["difference"]))[:12]


VERDICT_METRICS = (
    "ending_backlog",
    "average_waiting_hours",
    "fulfilment_rate",
    "stockout_count",
    "gross_profit",
    "ending_cash",
)


def make_simulation_tools(
    load_snapshot: SnapshotLoader,
    simulations: SimulationService,
    process_catalog: RuntimeProcessCatalog,
) -> tuple[ToolSpec[Any], ...]:
    """Construct ``list_simulation_levers`` and ``run_what_if_simulation``."""

    def list_simulation_levers(inp: ListLeversInput, ctx: ToolExecutionContext) -> dict[str, Any]:
        _ = inp
        return dict(
            canonical_data(simulation_levers(load_snapshot(ctx.snapshot_id), process_catalog))
        )

    def run_what_if_simulation(
        inp: WhatIfSimulationInput,
        ctx: ToolExecutionContext,
    ) -> dict[str, Any]:
        # Step 1: Load the frozen snapshot once; validate every change before running anything.
        snapshot = load_snapshot(ctx.snapshot_id)
        fingerprint_before = snapshot_fingerprint(snapshot)
        events = _check(inp.changes, snapshot, process_catalog)

        # Step 2: Baseline session, and an alternative forked from it with the changes added.
        baseline_session = simulations.create_session(
            ctx.snapshot_id,
            name="Agent Baseline",
            description=f"Matched baseline for run {ctx.agent_run_id}",
        )
        alt_session = simulations.fork_session(
            baseline_session.simulation_session_id,
            name="Agent Alternative What-If",
        )
        for event in events:
            simulations.add_event(alt_session.simulation_session_id, event)

        # Step 3: Matched runs (same snapshot, horizon and seed), then compare.
        runs = [
            simulations.run_session(
                session.simulation_session_id,
                snapshot,
                horizon_days=inp.horizon_days,
                random_seed=inp.random_seed,
            )
            for session in (baseline_session, alt_session)
        ]
        baseline_run, alternative_run = runs
        comparison = simulations.compare_runs(baseline_run, alternative_run)
        actual_unchanged = snapshot_fingerprint(snapshot) == fingerprint_before
        material = any(
            Decimal(str(comparison.get(k, {}).get("difference", "0"))) != 0 for k in VERDICT_METRICS
        )
        step_changes = _step_changes(baseline_run, alternative_run)

        return dict(
            canonical_data(
                {
                    "snapshot_id": ctx.snapshot_id,
                    "snapshot_hash": snapshot.manifest.content_hash,
                    "state_type": "simulated",
                    "actual_state_unchanged": actual_unchanged,
                    "horizon_days": inp.horizon_days,
                    "random_seed": inp.random_seed,
                    "baseline_session_id": baseline_session.simulation_session_id,
                    "alternative_session_id": alt_session.simulation_session_id,
                    "baseline_run_id": baseline_run.simulation_run_id,
                    "alternative_run_id": alternative_run.simulation_run_id,
                    "assumptions": [
                        {**c.model_dump(mode="json"), "event_type": e.event_type}
                        for c, e in zip(inp.changes, events, strict=True)
                    ],
                    "verdict": (
                        "material_change" if material or step_changes else "no_material_change"
                    ),
                    "comparison": comparison,
                    "step_changes": step_changes,
                }
            )
        )

    levers_spec = ToolSpec(
        name="list_simulation_levers",
        description=(
            "Everything a what-if simulation can change, with current values: staff per pool, "
            "hours per step, process parameters (payment terms), open purchase orders, stock per "
            "SKU. Call before run_what_if_simulation when you need exact ids or current values."
        ),
        input_model=ListLeversInput,
        access="read",
        handler=list_simulation_levers,
        skill_tags=("scenario-simulation",),
        state_type="actual",
    )
    sim_spec = ToolSpec(
        name="run_what_if_simulation",
        description=(
            "Run a matched baseline vs alternative discrete-event simulation on the current "
            "snapshot. Alternative = baseline + 1–8 changes of any type: staff (± people per "
            "pool), step_duration (hours per step), process_parameter (e.g. payment terms), "
            "supplier_delivery (PO earlier/later), stock_arrival (units of a SKU on day d), "
            "new_order (extra demand). Returns metric deltas and which process steps end with "
            "more/fewer queued or blocked orders. Never changes actual data."
        ),
        input_model=WhatIfSimulationInput,
        access="simulate",
        handler=run_what_if_simulation,
        skill_tags=("scenario-simulation",),
        verifier="matched_simulation",
        state_type="simulated",
    )
    return levers_spec, sim_spec
