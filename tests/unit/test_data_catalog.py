from __future__ import annotations

from decimal import Decimal
from functools import cache
from pathlib import Path

import pytest

from domain.analytics.catalog import DATASET_NAMES, DATASETS, RELATIONS, DatasetSource
from domain.analytics.query import DatasetQuery, run_query
from domain.process.catalog import load_runtime_process_catalog

DATA_ROOT = Path(__file__).parents[2] / "datasets"


@cache
def _source(dataset: str) -> DatasetSource:
    from db.engine import create_schema, make_engine
    from db.ingest.importer import seed_dataset
    from db.snapshots import SnapshotStore

    engine = make_engine()
    create_schema(engine)
    meta = seed_dataset(engine, DATA_ROOT / dataset)
    return DatasetSource(
        SnapshotStore(engine).load_snapshot(meta.snapshot_id), load_runtime_process_catalog()
    )


@pytest.mark.parametrize("dataset", ["adventureworks_demo", "synthetic_sme", "northwind_mini"])
def test_declared_columns_match_real_rows(dataset: str) -> None:
    source = _source(dataset)
    for name in DATASET_NAMES:
        rows = source.rows(name)
        assert rows, f"{name} is empty"
        declared = set(DATASETS[name].column_names)
        for row in rows:
            assert set(row) == declared, f"{name}: {set(row) ^ declared}"


def test_relations_point_at_unique_existing_keys() -> None:
    source = _source("adventureworks_demo")
    for relation in RELATIONS:
        assert relation.field in DATASETS[relation.dataset].column_names
        targets = [row[relation.target_field] for row in source.rows(relation.target)]
        assert len(targets) == len(set(targets)), f"{relation.target}.{relation.target_field}"


def test_process_orders_agree_with_canonical_tables() -> None:
    source = _source("adventureworks_demo")
    orders = source.rows("process_orders")
    sales = source.rows("sales_orders")
    assert len(orders) == len(sales) + len(source.rows("purchase_orders"))
    overdue = run_query(
        DatasetQuery(table="process_orders", filters=[{"field": "overdue", "value": True}]),
        source,
    )
    assert overdue["matched_count"] == 20  # same number as the dashboard headline


def test_expand_group_and_metrics() -> None:
    source = _source("adventureworks_demo")
    result = run_query(
        DatasetQuery(
            table="sales_orders",
            expand=["sku"],
            group_by="items.name",
            metrics=[{"op": "sum", "field": "amount"}, {"op": "max", "field": "quantity"}],
            sort_by="sum_amount",
            limit=3,
        ),
        source,
    )
    groups = result["groups"]
    assert [set(g) for g in groups] == [{"items.name", "count", "sum_amount", "max_quantity"}] * 3
    assert groups[0]["sum_amount"] >= groups[1]["sum_amount"] >= groups[2]["sum_amount"]
    assert result["totals"]["count"] == 500
    assert (
        sum(
            g["count"]
            for g in run_query(
                DatasetQuery(table="sales_orders", expand=["sku"], group_by="items.name", limit=50),
                source,
            )["groups"]
        )
        <= 500
    )


def test_time_grain_buckets_by_month_in_order() -> None:
    result = run_query(
        DatasetQuery(table="sales_orders", group_by="order_date", time_grain="month"),
        _source("adventureworks_demo"),
    )
    months = [g["order_date"] for g in result["groups"]]
    assert months == sorted(months)
    assert sum(g["count"] for g in result["groups"]) == 500
    assert (
        sum((g["sum_amount"] for g in result["groups"]), Decimal())
        == result["totals"]["sum_amount"]
    )


def test_unknown_field_lists_allowed_fields() -> None:
    with pytest.raises(ValueError, match="allowed="):
        run_query(
            DatasetQuery(table="items", filters=[{"field": "price", "value": 1}]),
            _source("adventureworks_demo"),
        )
    with pytest.raises(ValueError, match="no relation"):
        run_query(DatasetQuery(table="items", expand=["name"]), _source("adventureworks_demo"))
