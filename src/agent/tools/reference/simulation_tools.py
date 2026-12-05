"""Reference what-if simulation tool running matched isolated SimPy comparisons."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.tools.contracts import ToolExecutionContext, ToolSpec
from db.simulation_store import SimulationService
from db.store import StateStore
from domain.models import ScenarioEvent
from domain.serialization import canonical_data
from domain.simulation.scenarios import (
    expedited_supplier_delivery,
    warehouse_capacity_increase,
)


class WhatIfSimulationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    warehouse_additional_workers: int | None = Field(
        default=None,
        ge=1,
        le=20,
        description="Additional warehouse_staff units to add on day 0 in the alternative scenario.",
    )
    expedite_po_days: int | None = Field(
        default=None,
        ge=1,
        le=30,
        description="Advance supplier delivery lead time by this many days.",
    )
    purchase_order_number: str | None = Field(
        default=None,
        description="Optional purchase order number (defaults to earliest open PO).",
    )
    horizon_days: int = Field(default=30, ge=1, le=365)
    random_seed: int = Field(default=42, ge=0)

    @model_validator(mode="after")
    def require_at_least_one_intervention(self) -> WhatIfSimulationInput:
        if self.warehouse_additional_workers is None and self.expedite_po_days is None:
            raise ValueError(
                "Specify warehouse_additional_workers and/or expedite_po_days."
            )
        return self


def _resolve_target_po(store: StateStore, snapshot_id: str, requested_po: str | None) -> str:
    if requested_po:
        return requested_po
    snapshot = store.load_snapshot(snapshot_id)
    for rec in snapshot.records:
        if (
            rec.record_type == "business_object"
            and rec.data.get("object_type") == "purchase_order"
            and str(rec.data.get("status")) not in {"paid", "received", "cancelled"}
        ):
            return str(rec.data["object_number"])
    raise ValueError("No open purchase order found in current snapshot to expedite.")


def make_simulation_tools(
    store: StateStore,
    simulations: SimulationService,
) -> tuple[ToolSpec[Any]]:
    """Construct the reference isolated what-if simulation tool (`run_what_if_simulation`)."""

    def run_what_if_simulation(
        inp: WhatIfSimulationInput,
        ctx: ToolExecutionContext,
    ) -> dict[str, Any]:
        # Step 1: Load detached immutable DataSnapshot and capture Actual State hash before running.
        snapshot = store.load_snapshot(ctx.snapshot_id)
        actual_hash_before = snapshot.manifest.content_hash

        # Step 2: Create isolated Baseline session and fork Alternative session on same snapshot.
        baseline_session = simulations.create_session(
            ctx.snapshot_id,
            name="Agent Baseline",
            description=f"Matched baseline for run {ctx.agent_run_id}",
        )
        alt_session = simulations.fork_session(
            baseline_session.simulation_session_id,
            name="Agent Alternative What-If",
        )

        # Step 3: Inject permitted counterfactual ScenarioEvent(s) into the Alternative only.
        assumptions: list[dict[str, Any]] = []
        events_to_add: list[ScenarioEvent] = []
        if inp.warehouse_additional_workers is not None:
            ev = warehouse_capacity_increase(workers=inp.warehouse_additional_workers)
            events_to_add.append(ev)
            assumptions.append(
                {
                    "event_type": ev.event_type,
                    "warehouse_additional_workers": inp.warehouse_additional_workers,
                }
            )
        if inp.expedite_po_days is not None:
            po_num = _resolve_target_po(store, ctx.snapshot_id, inp.purchase_order_number)
            ev = expedited_supplier_delivery(po_num, days=inp.expedite_po_days)
            events_to_add.append(ev)
            assumptions.append(
                {
                    "event_type": ev.event_type,
                    "purchase_order_number": po_num,
                    "expedite_po_days": inp.expedite_po_days,
                }
            )

        for ev in events_to_add:
            simulations.add_event(alt_session.simulation_session_id, ev)

        # Step 4: Execute matched SimPy runs with identical horizon_days and random_seed.
        baseline_run = simulations.run_session(
            baseline_session.simulation_session_id,
            snapshot,
            horizon_days=inp.horizon_days,
            random_seed=inp.random_seed,
        )
        alternative_run = simulations.run_session(
            alt_session.simulation_session_id,
            snapshot,
            horizon_days=inp.horizon_days,
            random_seed=inp.random_seed,
        )
        comparison = simulations.compare_runs(baseline_run, alternative_run)

        # Step 5: Verify Actual State immutability and compute concise deterministic verdict.
        actual_hash_after = store.load_snapshot(ctx.snapshot_id).manifest.content_hash
        actual_unchanged = actual_hash_before == actual_hash_after

        wait_diff = comparison.get("average_waiting_hours", {}).get("difference", "0")
        backlog_diff = comparison.get("ending_backlog", {}).get("difference", "0")
        profit_diff = comparison.get("gross_profit", {}).get("difference", "0")
        if any(float(x) != 0 for x in (wait_diff, backlog_diff, profit_diff)):
            verdict = "material_change"
        else:
            verdict = "no_material_change"

        return dict(
            canonical_data(
                {
                    "snapshot_id": ctx.snapshot_id,
                    "snapshot_hash": actual_hash_before,
                    "state_type": "simulated",
                    "actual_state_unchanged": actual_unchanged,
                    "horizon_days": inp.horizon_days,
                    "random_seed": inp.random_seed,
                    "baseline_session_id": baseline_session.simulation_session_id,
                    "alternative_session_id": alt_session.simulation_session_id,
                    "baseline_run_id": baseline_run.simulation_run_id,
                    "alternative_run_id": alternative_run.simulation_run_id,
                    "assumptions": assumptions,
                    "verdict": verdict,
                    "comparison": comparison,
                }
            )
        )

    sim_spec = ToolSpec(
        name="run_what_if_simulation",
        description=(
            "Run matched baseline vs alternative discrete-event SimPy simulations (adding "
            "warehouse workers and/or expediting a supplier PO) against the current snapshot."
        ),
        input_model=WhatIfSimulationInput,
        access="simulate",
        handler=run_what_if_simulation,
        skill_tags=("scenario-simulation",),
        verifier="matched_simulation",
        state_type="simulated",
    )
    return (sim_spec,)
