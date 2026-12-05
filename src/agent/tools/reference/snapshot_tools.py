"""Reference read tools over the current DataSnapshot.

* ``inspect_snapshot``        headline KPIs and bottlenecks (same definitions as the dashboard)
* ``describe_tables``         the data catalog: datasets, columns, meanings, value ranges, relations
* ``query_snapshot_records``  one structured query over one dataset (``domain.analytics.query``)

All three only receive ``load_snapshot``; none can reach the database.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent.tools.contracts import ToolExecutionContext, ToolSpec
from domain.analytics.catalog import (
    DATASET_NAMES,
    DATASETS,
    DatasetName,
    DatasetSource,
    relations_of,
    sample_values,
)
from domain.analytics.metrics import balances_by_account, inventory_risk, sales_summary
from domain.analytics.operation_model import OperationModel
from domain.analytics.query import DatasetQuery, run_query
from domain.process.catalog import RuntimeProcessCatalog
from domain.serialization import canonical_data
from domain.snapshot.models import SnapshotLoader
from domain.snapshot.tables import build_tables


class InspectSnapshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_node_details: bool = Field(
        default=True,
        description="Whether to include top active process node queues and resource pool drains.",
    )


class DescribeTablesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tables: list[DatasetName] = Field(
        default_factory=list,
        max_length=4,
        description="Datasets to describe in detail. Empty = a short list of all datasets.",
    )


def _overview(source: DatasetSource) -> list[dict[str, Any]]:
    return [
        {
            "table": name,
            "source": DATASETS[name].source,
            "description": DATASETS[name].description,
            "row_count": len(source.rows(name)),
            "columns": list(DATASETS[name].column_names),
        }
        for name in DATASET_NAMES
    ]


def _detail(name: DatasetName, source: DatasetSource) -> dict[str, Any]:
    dataset = DATASETS[name]
    rows = source.rows(name)
    return {
        "table": name,
        "source": dataset.source,
        "description": dataset.description,
        "primary_key": list(dataset.primary_key),
        "row_count": len(rows),
        "columns": [
            {
                "name": column.name,
                "type": column.type,
                "description": column.description,
                **sample_values(rows, column),
            }
            for column in dataset.columns
        ],
        "relations": [
            {"field": r.field, "references": f"{r.target}.{r.target_field}"}
            for r in relations_of(name).values()
        ],
        "sample_rows": rows[:2],
    }


def make_snapshot_tools(
    load_snapshot: SnapshotLoader,
    process_catalog: RuntimeProcessCatalog,
) -> tuple[ToolSpec[Any], ...]:
    """Construct the three read-only snapshot tools."""

    def source_for(ctx: ToolExecutionContext) -> DatasetSource:
        return DatasetSource(load_snapshot(ctx.snapshot_id), process_catalog)

    def inspect_snapshot(inp: InspectSnapshotInput, ctx: ToolExecutionContext) -> dict[str, Any]:
        snapshot = load_snapshot(ctx.snapshot_id)
        tables = build_tables(snapshot)
        sales = sales_summary(tables["sales_orders"], as_of=snapshot.manifest.as_of_time)
        reorder = [
            row
            for row in inventory_risk(tables["items"], tables["inventory"], tables["sales_orders"])
            if row["needs_reorder"]
        ]
        balances = balances_by_account(tables["opening_balances"])
        payload: dict[str, Any] = {
            "snapshot_id": snapshot.manifest.snapshot_id,
            "snapshot_hash": snapshot.manifest.content_hash,
            "snapshot_as_of_time": snapshot.manifest.as_of_time.isoformat(),
            "state_type": "actual",
            "summary": {
                **{k: v for k, v in sales.items() if k != "status_counts"},
                "reorder_candidate_count": len(reorder),
                "cash_balance": balances.get("CASH", Decimal()),
                "accounts_receivable": balances.get("ACCOUNTS_RECEIVABLE", Decimal()),
                "accounts_payable": balances.get("ACCOUNTS_PAYABLE", Decimal()),
            },
            "status_counts": sales["status_counts"],
            "top_reorder_candidates": reorder[:8],
        }
        if inp.include_node_details:
            op_model = OperationModel.from_snapshot(snapshot, process_catalog).to_dict()
            payload["operation_summary"] = op_model.get("summary", {})
            payload["resource_pools"] = op_model.get("resource_pools", [])
        return dict(canonical_data(payload))

    def describe_tables(inp: DescribeTablesInput, ctx: ToolExecutionContext) -> dict[str, Any]:
        source = source_for(ctx)
        payload: dict[str, Any] = {"snapshot_id": ctx.snapshot_id}
        if inp.tables:
            payload["tables"] = [_detail(name, source) for name in dict.fromkeys(inp.tables)]
        else:
            payload["tables"] = _overview(source)
            payload["hint"] = "Call describe_tables with tables=[...] for column meanings."
        return dict(canonical_data(payload))

    def query_snapshot_records(inp: DatasetQuery, ctx: ToolExecutionContext) -> dict[str, Any]:
        result = run_query(inp, source_for(ctx))
        return dict(canonical_data({"snapshot_id": ctx.snapshot_id, **result}))

    inspect_spec = ToolSpec(
        name="inspect_snapshot",
        description=(
            "Headline KPIs for the current snapshot: order backlog, overdue, fulfilment, "
            "reorder candidates, balances, and process bottlenecks."
        ),
        input_model=InspectSnapshotInput,
        access="read",
        handler=inspect_snapshot,
        skill_tags=("core",),
        state_type="actual",
    )
    describe_spec = ToolSpec(
        name="describe_tables",
        description=(
            "Data catalog for the current snapshot. With no arguments: every queryable dataset "
            "(8 imported tables + 4 operation-model views) with row counts and column names. "
            "With tables=[...]: each column's type, meaning, value range or allowed values, "
            "relations to other datasets, and two sample rows. Call before querying a dataset "
            "whose fields you have not seen."
        ),
        input_model=DescribeTablesInput,
        access="read",
        handler=describe_tables,
        skill_tags=("core",),
        state_type="actual",
    )
    query_spec = ToolSpec(
        name="query_snapshot_records",
        description=(
            "Query one dataset from describe_tables: optionally expand relations "
            "(e.g. sales_orders.customer_number → customers.*), filter, group (optionally by "
            "day/week/month), aggregate (count/sum/avg/min/max), sort and page. Returns at most "
            "50 rows or groups plus totals over all matches."
        ),
        input_model=DatasetQuery,
        access="read",
        handler=query_snapshot_records,
        skill_tags=("core",),
        state_type="actual",
    )
    return inspect_spec, describe_spec, query_spec
