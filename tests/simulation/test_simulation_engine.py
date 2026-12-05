from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import yaml

from db.ingest.importer import CsvImporter, import_demo_dataset
from db.snapshots import SnapshotStore
from domain.simulation import (
    expedited_supplier_delivery,
    inventory_replenishment,
    run_simulation,
    snapshot_to_state,
    warehouse_capacity_increase,
)
from domain.simulation.models import ScenarioEvent
from domain.snapshot.models import DataSnapshot


def snapshot(importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path) -> DataSnapshot:
    import_demo_dataset(importer.engine, demo_path)
    manifest = snapshots.create_snapshot(datetime.fromisoformat("2026-09-12T23:59:00+08:00"))
    return snapshots.load_snapshot(manifest.snapshot_id)


def test_snapshot_adapter_is_deeply_isolated(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    bundle = snapshot(importer, snapshots, demo_path)
    before = deepcopy(bundle.model_dump(mode="python"))
    state = snapshot_to_state(bundle)
    inventory = state.records_of_type("inventory_position")[0]
    cash = state.related("balance", "account_code", "CASH")
    state.update(inventory.record_id, "quantity_available", Decimal("0"))
    state.update(cash.record_id, "amount", Decimal("0"))
    assert bundle.model_dump(mode="python") == before


def test_snapshot_adapter_builds_simulated_working_copy(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    state = snapshot_to_state(snapshot(importer, snapshots, demo_path))

    assert state.records_of_type("inventory_position")
    assert state.records_of_type("sales_order")
    assert all(record.record_kind == "object" for record in state.records.values())
    assert all(record.state_type == "simulated" for record in state.records.values())


def test_reproducibility_and_actual_state_immutability(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    bundle = snapshot(importer, snapshots, demo_path)
    before = snapshots.actual_state_hash()
    first = run_simulation(bundle, [], 30, 42)
    second = run_simulation(bundle, [], 30, 42)
    assert first.result_hash == second.result_hash
    assert first.event_trace == second.event_trace
    assert first.checkpoints == second.checkpoints
    assert [checkpoint.day for checkpoint in first.checkpoints] == list(range(31))
    assert first.checkpoints[-1].simulated_hour == Decimal("720")
    changed_kinds = {
        change.record_kind for checkpoint in first.checkpoints for change in checkpoint.changes
    }
    assert changed_kinds == {"object", "event", "activity_run"}
    assert any(checkpoint.new_event_record_ids for checkpoint in first.checkpoints)
    assert first.process_definition_versions == {"order_to_cash": 2, "procure_to_pay": 2}
    assert snapshots.actual_state_hash() == before


def test_required_scenarios_are_deterministic_and_traceable(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    bundle = snapshot(importer, snapshots, demo_path)
    baseline = run_simulation(bundle, [], 30, 42)
    capacity = run_simulation(bundle, [warehouse_capacity_increase()], 30, 42)
    expedited = run_simulation(bundle, [expedited_supplier_delivery()], 30, 42)
    assert capacity.result_hash != baseline.result_hash
    assert (
        capacity.summary_metrics.average_waiting_hours
        < baseline.summary_metrics.average_waiting_hours
    )
    assert expedited.result_hash != baseline.result_hash
    assert any(event.event_type == "supplier_delivery_adjusted" for event in expedited.event_trace)


def test_order_arrival_uses_shared_inventory_and_resources(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    bundle = snapshot(importer, snapshots, demo_path)
    event = ScenarioEvent(
        event_type="order_arrival",
        effective_day=Decimal("1"),
        payload={"sku": "TT-R982", "quantity": "2", "order_number": "WHAT-IF-1"},
    )
    result = run_simulation(bundle, [event], 30, 7)
    assert any(
        item.event_type == "order_entered_simulation"
        and item.simulated_hour == Decimal("24")
        and item.details.get("sku") == "TT-R982"
        for item in result.event_trace
    )
    assert any(
        item.event_type == "customer_invoiced" and item.details.get("amount") == "7.98"
        for item in result.event_trace
    )


def test_inventory_replenishment_updates_detached_state_and_accounting(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    bundle = snapshot(importer, snapshots, demo_path)
    actual_state_before = snapshots.actual_state_hash()
    result = run_simulation(
        bundle,
        [
            inventory_replenishment(
                "TT-R982",
                Decimal("5"),
                effective_day=Decimal("3"),
            )
        ],
        30,
        42,
    )

    replenishment = next(
        item for item in result.event_trace if item.event_type == "inventory_replenished"
    )
    assert replenishment.simulated_hour == Decimal("72")
    assert replenishment.details["sku"] == "TT-R982"
    assert replenishment.details["quantity"] == "5"

    impact = next(
        item for item in result.accounting_impacts if item.event_type == "inventory_replenishment"
    )
    assert impact.object_id == replenishment.object_id
    assert impact.simulated_hour == Decimal("72")
    assert impact.lines[0].account == "INVENTORY"
    assert impact.lines[0].debit > 0
    assert impact.lines[1].account == "CASH"
    assert impact.lines[1].credit == impact.lines[0].debit
    assert snapshots.actual_state_hash() == actual_state_before


def test_every_accounting_impact_balances(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    result = run_simulation(snapshot(importer, snapshots, demo_path), [], 30, 42)
    assert result.accounting_impacts
    for impact in result.accounting_impacts:
        assert sum(line.debit for line in impact.lines) == sum(line.credit for line in impact.lines)


def test_process_parameter_changes_runtime_without_python_business_logic_changes(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path, tmp_path: Path
) -> None:
    bundle = snapshot(importer, snapshots, demo_path)
    event = ScenarioEvent(
        event_type="order_arrival",
        effective_day=Decimal("1"),
        payload={"sku": "TT-R982", "quantity": "1", "order_number": "YAML-DRIVEN"},
    )
    source = Path(__file__).parents[2] / "src" / "domain" / "process" / "yaml" / "processes"
    for name in ("order_to_cash.yaml", "procure_to_pay.yaml"):
        (tmp_path / name).write_text((source / name).read_text(encoding="utf-8"), encoding="utf-8")
    raw = yaml.safe_load((tmp_path / "order_to_cash.yaml").read_text(encoding="utf-8"))
    raw["parameters"]["customer_payment_delay_hours"] = 24
    (tmp_path / "order_to_cash.yaml").write_text(
        yaml.safe_dump(raw, sort_keys=False), encoding="utf-8"
    )

    baseline = run_simulation(bundle, [event], 30, 42)
    configured = run_simulation(bundle, [event], 30, 42, config_dir=tmp_path)
    baseline_payment = next(
        item.simulated_hour
        for item in baseline.event_trace
        if item.event_type == "customer_payment_received"
        and item.details.get("object_number") == "YAML-DRIVEN"
    )
    configured_payment = next(
        item.simulated_hour
        for item in configured.event_trace
        if item.event_type == "customer_payment_received"
        and item.details.get("object_number") == "YAML-DRIVEN"
    )

    assert configured_payment == baseline_payment - Decimal("144")


def test_node_timeline_matches_operation_model_at_day_zero(
    importer: CsvImporter, snapshots: SnapshotStore, demo_path: Path
) -> None:
    from domain.analytics.operation_model import OperationModel
    from domain.process.catalog import load_runtime_process_catalog

    bundle = snapshot(importer, snapshots, demo_path)
    op_model = OperationModel.from_snapshot(bundle, load_runtime_process_catalog()).to_dict()
    result = run_simulation(bundle, [], 14, 42)

    assert len(result.node_timeline) == 15
    assert [entry.day for entry in result.node_timeline] == list(range(15))
    day0 = result.node_timeline[0].nodes
    for lane in op_model["lanes"]:
        pid = lane["process_id"]
        for queue in lane["queues"]:
            key = f"{pid}.{queue['node_id']}"
            assert key in day0
            assert day0[key].queued == queue["queue_depth"]
            assert day0[key].blocked == queue["blocked_count"]
    assert set(result.node_timeline[0].pools) == {
        "finance_staff",
        "purchasing_staff",
        "sales_staff",
        "warehouse_staff",
    }
    inv0 = result.node_timeline[0].inventory
    assert inv0.shortage == sum(1 for r in op_model["inventory_pool"] if r["status"] == "shortage")
    assert inv0.low == sum(1 for r in op_model["inventory_pool"] if r["status"] == "low")
    assert inv0.healthy == sum(1 for r in op_model["inventory_pool"] if r["status"] == "healthy")
