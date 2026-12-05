from __future__ import annotations

from datetime import datetime
from pathlib import Path

from domain.operation_model import OperationModel
from domain.simulation.process_runtime import load_runtime_process_catalog
from domain.snapshot_models import DataSnapshot
from ingest.csv_ingestion import SOURCE_TYPES


def _build_synthetic_sme_snapshot() -> tuple[DataSnapshot, object]:
    from db.database import create_schema, make_engine
    from db.store import StateStore, seed_dataset

    data_dir = Path(__file__).parents[2] / "datasets" / "synthetic_sme"
    engine = make_engine()
    create_schema(engine)
    store = StateStore(engine, source_system="test")
    meta = seed_dataset(
        store,
        data_dir,
        as_of=datetime.fromisoformat("2026-09-12T23:59:00+08:00"),
    )
    return store.load_snapshot(meta.snapshot_id), load_runtime_process_catalog()


def test_operation_model_hydrates_oop_objects_and_node_queues() -> None:
    assert "sales_orders" in SOURCE_TYPES
    snapshot, catalog = _build_synthetic_sme_snapshot()
    model = OperationModel.from_snapshot(snapshot, catalog).to_dict()

    assert model["schema_version"] == "operation-model-v1"
    assert model["summary"]["total_objects"] == 18
    assert model["summary"]["blocked_objects"] == 2
    assert model["summary"]["top_bottleneck"] == "order_to_cash.allocate_inventory"

    lanes = {lane["process_id"]: lane for lane in model["lanes"]}
    otc_queues = {q["node_id"]: q for q in lanes["order_to_cash"]["queues"]}

    # All 12 sales orders flowed past receive_order/review_credit/approve_order
    assert otc_queues["receive_order"]["passed_count"] == 12
    assert otc_queues["receive_order"]["queue_depth"] == 0
    assert otc_queues["receive_order"]["workload_status"] == "flowing"

    # 2 backlog orders sit queued & blocked at allocate_inventory
    alloc_q = otc_queues["allocate_inventory"]
    assert alloc_q["queue_depth"] == 2
    assert alloc_q["blocked_count"] == 2
    assert alloc_q["backlog_count"] == 2
    assert alloc_q["workload_status"] == "blocked"
    assert [obj["object_number"] for obj in alloc_q["queued_objects"]] == [
        "SO-2026-011",
        "SO-2026-012",
    ]
    assert "Stock gate shortfall" in alloc_q["queued_objects"][0]["blocking_reason"]
    assert "PO-2026-005" in alloc_q["queued_objects"][0]["linked_pos"]

    # 4 shipped orders sit at ship_goods (waiting invoicing/payment), 6 paid orders completed
    assert otc_queues["ship_goods"]["queue_depth"] == 4
    assert otc_queues["collect_customer_payment"]["completed_count"] == 6
    assert otc_queues["collect_customer_payment"]["queue_depth"] == 0

    # Inventory pool shows HP-ANC and CH-E01 shortages
    inv_by_sku = {item["sku"]: item for item in model["inventory_pool"]}
    assert inv_by_sku["HP-ANC"]["status"] == "shortage"
    assert inv_by_sku["HP-ANC"]["net_after_queue"] == "-8.0000"


def test_operation_model_object_step_statuses_trace_journey() -> None:
    snapshot, catalog = _build_synthetic_sme_snapshot()
    model = OperationModel.from_snapshot(snapshot, catalog).to_dict()
    objs = {obj["object_number"]: obj for obj in model["objects"]}

    backlog_order = objs["SO-2026-011"]
    assert backlog_order["step_statuses"]["receive_order"] == "completed"
    assert backlog_order["step_statuses"]["approve_order"] == "completed"
    assert backlog_order["step_statuses"]["allocate_inventory"] == "blocked"
    assert backlog_order["step_statuses"]["pick_and_pack"] == "upcoming"

    paid_order = objs["SO-2026-002"]
    assert paid_order["step_statuses"]["collect_customer_payment"] == "completed"
