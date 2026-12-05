"""Every operation-model parameter can be changed in a what-if scenario."""

from __future__ import annotations

import itertools
import json
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from agent.tools import ToolExecutionContext, ToolExecutor, ToolRegistry
from agent.tools.reference import make_simulation_tools
from db.engine import create_schema, make_engine
from db.ingest.importer import seed_dataset
from db.simulation_store import SimulationService
from db.snapshots import SnapshotStore
from domain.process.catalog import load_runtime_process_catalog
from domain.simulation.engine import run_simulation, validate_definition_override
from domain.simulation.levers import simulation_levers
from domain.simulation.models import ScenarioEvent
from domain.snapshot.models import DataSnapshot

DATA = Path(__file__).parents[2] / "datasets" / "adventureworks_demo"
CATALOG = load_runtime_process_catalog()
_ids = itertools.count()


@cache
def _setup() -> tuple[DataSnapshot, ToolExecutor, str]:
    engine = make_engine()
    create_schema(engine)
    meta = seed_dataset(engine, DATA)
    snapshots = SnapshotStore(engine)
    tools = make_simulation_tools(snapshots.load_snapshot, SimulationService(engine), CATALOG)
    executor = ToolExecutor(ToolRegistry(tools), lambda _a, _s: None)
    return snapshots.load_snapshot(meta.snapshot_id), executor, meta.snapshot_id


def _simulate(changes: list[dict[str, Any]], horizon_days: int = 14) -> Any:
    _, executor, snapshot_id = _setup()
    result, _ = executor.execute_one(
        call_id=f"call-{next(_ids)}",
        tool_name="run_what_if_simulation",
        raw_arguments=json.dumps({"changes": changes, "horizon_days": horizon_days}),
        ctx=ToolExecutionContext(snapshot_id=snapshot_id, agent_run_id="r", conversation_id="c"),
        active_skills=["scenario-simulation"],
    )
    return result


def _diff(result: Any, metric: str) -> Decimal:
    return Decimal(str(result.data["comparison"][metric]["difference"]))


def test_levers_cover_pools_steps_parameters_orders_and_stock() -> None:
    levers = simulation_levers(_setup()[0], CATALOG)
    assert {p["resource_type"] for p in levers["staff_pools"]} == {
        "finance_staff",
        "purchasing_staff",
        "sales_staff",
        "warehouse_staff",
    }
    steps = {(s["process_id"], s["step"]) for s in levers["step_durations"]}
    assert ("order_to_cash", "pick_and_pack") in steps
    assert ("procure_to_pay", "wait_for_supplier_delivery") not in steps  # date-driven
    assert {p["parameter"] for p in levers["process_parameters"]} == {
        "customer_payment_delay_hours",
        "supplier_payment_terms_hours",
    }
    assert levers["open_purchase_orders"] and levers["stock"][0]["status"] == "shortage"


def test_restocking_the_short_sku_unblocks_orders() -> None:
    result = _simulate([{"type": "stock_arrival", "sku": "WB-H098", "quantity": 60, "day": 1}])
    assert result.status == "ok", result.error_message
    assert _diff(result, "ending_backlog") < 0
    steps = {c["step"]: c for c in result.data["step_changes"]}
    assert steps["order_to_cash.allocate_inventory"]["queued"]["difference"] < 0


def test_slower_step_delays_cash() -> None:
    result = _simulate(
        [
            {
                "type": "step_duration",
                "process_id": "order_to_cash",
                "step": "pick_and_pack",
                "hours": 8,
            }
        ]
    )
    assert result.status == "ok", result.error_message
    assert _diff(result, "ending_cash") < 0
    assert _diff(result, "average_waiting_hours") > 0


def test_shorter_payment_terms_bring_cash_in_sooner() -> None:
    change = {
        "type": "process_parameter",
        "process_id": "order_to_cash",
        "parameter": "customer_payment_delay_hours",
        "value": 72,
    }
    result = _simulate([change], horizon_days=10)
    assert result.status == "ok", result.error_message
    assert _diff(result, "ending_cash") > 0
    assert _diff(result, "accounts_receivable") < 0


def test_day_zero_override_applies_to_orders_already_in_progress() -> None:
    snapshot = _setup()[0]
    event = ScenarioEvent(
        event_type="process_parameter_changed",
        payload={
            "process_id": "order_to_cash",
            "parameter": "customer_payment_delay_hours",
            "value": "72",
        },
    )
    base = run_simulation(snapshot, [], horizon_days=10, random_seed=42)
    alt = run_simulation(snapshot, [event], horizon_days=10, random_seed=42)
    assert alt.summary_metrics.ending_cash > base.summary_metrics.ending_cash


def test_several_changes_at_once() -> None:
    result = _simulate(
        [
            {"type": "staff", "resource_type": "warehouse_staff", "delta": 1},
            {"type": "supplier_delivery", "days": -3},
            {"type": "new_order", "sku": "WB-H098", "quantity": 2, "day": 1},
        ]
    )
    assert result.status == "ok", result.error_message
    assert [a["type"] for a in result.data["assumptions"]] == [
        "staff",
        "supplier_delivery",
        "new_order",
    ]
    assert result.data["actual_state_unchanged"] is True


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"type": "staff", "resource_type": "astronauts", "delta": 1}, "allowed="),
        ({"type": "staff", "resource_type": "finance_staff", "delta": -2}, "below 1"),
        ({"type": "stock_arrival", "sku": "NOPE", "quantity": 1}, "unknown SKU"),
        ({"type": "supplier_delivery", "days": -2, "purchase_order": "PO-NOPE"}, "not an open"),
        (
            {"type": "step_duration", "process_id": "order_to_cash", "step": "nope", "hours": 1},
            "allowed=",
        ),
        (
            {
                "type": "step_duration",
                "process_id": "procure_to_pay",
                "step": "wait_for_supplier_delivery",
                "hours": 1,
            },
            "supplier_delivery_delayed",
        ),
        (
            {
                "type": "process_parameter",
                "process_id": "order_to_cash",
                "parameter": "x",
                "value": 1,
            },
            "allowed=",
        ),
    ],
)
def test_bad_changes_are_explained_to_the_model(change: dict[str, Any], message: str) -> None:
    result = _simulate([change])
    assert result.error_code == "INVALID_ARGUMENTS"
    assert message in (result.error_message or "")


def test_validate_definition_override_rejects_unknown_process() -> None:
    event = ScenarioEvent(
        event_type="activity_duration_changed",
        payload={"process_id": "nope", "activity_id": "a", "hours": "1"},
    )
    with pytest.raises(ValueError, match="unknown process"):
        validate_definition_override(CATALOG, event)
