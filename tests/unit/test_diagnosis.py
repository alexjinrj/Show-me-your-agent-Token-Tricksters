"""diagnose_bottleneck explains why a step is stuck, with the numbers behind each cause."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import pytest

from domain.analytics.diagnosis import diagnose
from domain.analytics.operation_model import OperationModel
from domain.process.catalog import load_runtime_process_catalog

DATA_ROOT = Path(__file__).parents[2] / "datasets"


@cache
def _model(dataset: str) -> dict[str, Any]:
    from db.engine import create_schema, make_engine
    from db.ingest.importer import seed_dataset
    from db.snapshots import SnapshotStore

    engine = make_engine()
    create_schema(engine)
    meta = seed_dataset(engine, DATA_ROOT / dataset)
    snapshot = SnapshotStore(engine).load_snapshot(meta.snapshot_id)
    return OperationModel.from_snapshot(snapshot, load_runtime_process_catalog()).to_dict()


def test_stock_block_names_skus_shortfall_and_missing_purchase_orders() -> None:
    result = diagnose(_model("adventureworks_demo"))
    first = result["diagnoses"][0]
    assert first["step"] == "order_to_cash.allocate_inventory"
    assert first["main_cause"] == "stock_shortage"
    stock = first["causes"][0]
    assert stock["blocked_orders"] == first["blocked_orders"] == 43
    assert sum(s["blocked_orders"] for s in stock["skus"]) == 43
    top = stock["skus"][0]
    assert top["shortfall"] == top["queued_demand"] - top["on_hand"] > 0
    assert set(stock["skus_without_purchase_order"]) <= {s["sku"] for s in stock["skus"]}


def test_staff_capacity_cause_reports_hours_to_clear() -> None:
    result = diagnose(_model("adventureworks_demo"), "order_to_cash.ship_goods")
    (only,) = result["diagnoses"]
    assert only["main_cause"] == "staff_capacity"
    staff = only["causes"][0]
    assert staff["resource_type"] == "warehouse_staff"
    assert staff["step_drain_hours"] >= 4


def test_open_purchase_order_is_linked_to_the_blocked_sku() -> None:
    stock = diagnose(_model("northwind_mini"))["diagnoses"][0]["causes"][0]
    sku = stock["skus"][0]
    assert sku["sku"] == "NW-GUMBO"
    assert [p["purchase_order"] for p in sku["open_purchase_orders"]] == ["NW-PO-05"]


def test_unknown_step_lists_allowed_steps() -> None:
    with pytest.raises(ValueError, match="allowed="):
        diagnose(_model("northwind_mini"), "order_to_cash.nope")
