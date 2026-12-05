"""Reference read tools (`inspect_snapshot`, `query_snapshot_records`) over immutable snapshots."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent.tools.contracts import ToolExecutionContext, ToolSpec
from db.store import StateStore
from domain.models import DataSnapshot
from domain.operation_model import OperationModel
from domain.serialization import canonical_data
from domain.simulation.process_runtime import RuntimeProcessCatalog

TableName = Literal[
    "sales_orders",
    "purchase_orders",
    "inventory",
    "items",
    "customers",
    "suppliers",
    "resources",
    "opening_balances",
]


class InspectSnapshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    include_node_details: bool = Field(
        default=True,
        description="Whether to include top active process node queues and resource pool drains.",
    )


class RecordFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=64)
    op: Literal["eq", "in", "gte", "lte", "contains"] = "eq"
    value: Any


class QuerySnapshotRecordsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: TableName = Field(description="Canonical table to query inside the current snapshot.")
    filters: list[RecordFilter] = Field(
        default_factory=list,
        max_length=8,
        description="Optional field filters evaluated over all snapshot rows in that table.",
    )
    sort_by: str | None = Field(default=None, description="Optional field name to sort matches.")
    sort_dir: Literal["asc", "desc"] = "desc"
    group_by: str | None = Field(
        default=None,
        description="Optional categorical field to aggregate matching rows by group.",
    )
    limit: int = Field(default=20, ge=1, le=50)
    offset: int = Field(default=0, ge=0)


_ALLOWED_FIELDS: dict[TableName, frozenset[str]] = {
    "sales_orders": frozenset(
        {
            "object_number",
            "customer_number",
            "sku",
            "status",
            "quantity",
            "unit_price",
            "amount",
            "priority",
            "order_date",
            "due_date",
            "current_node_id",
            "data_origin",
        }
    ),
    "purchase_orders": frozenset(
        {
            "object_number",
            "supplier_number",
            "sku",
            "status",
            "quantity",
            "unit_cost",
            "amount",
            "priority",
            "order_date",
            "due_date",
            "current_node_id",
            "data_origin",
        }
    ),
    "inventory": frozenset({"sku", "item_name", "warehouse", "quantity", "data_origin"}),
    "items": frozenset(
        {"sku", "name", "standard_cost", "list_price", "reorder_point", "active", "data_origin"}
    ),
    "customers": frozenset({"customer_number", "name", "active", "data_origin"}),
    "suppliers": frozenset({"supplier_number", "name", "active", "data_origin"}),
    "resources": frozenset(
        {"resource_type", "process_id", "node_id", "capacity_units", "effective_at", "data_origin"}
    ),
    "opening_balances": frozenset({"account_code", "amount", "currency", "data_origin"}),
}


def _parse_iso(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _table_rows_from_snapshot(snapshot: DataSnapshot, table: TableName) -> list[dict[str, Any]]:
    """Flatten immutable SnapshotRecords into clean allowlisted dicts per table."""

    by_id: dict[str, dict[str, Any]] = {}
    for rec in snapshot.records:
        rec_id = rec.data.get("id")
        if isinstance(rec_id, str):
            by_id[f"{rec.record_type}:{rec_id}"] = rec.data

    rows: list[dict[str, Any]] = []
    if table in {"sales_orders", "purchase_orders"}:
        target_type = "sales_order" if table == "sales_orders" else "purchase_order"
        for rec in snapshot.records:
            if rec.record_type != "business_object" or rec.data.get("object_type") != target_type:
                continue
            d = rec.data
            raw_details = d.get("details")
            details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
            row: dict[str, Any] = {
                "object_number": d.get("object_number"),
                "sku": details.get("sku", ""),
                "status": d.get("status"),
                "quantity": d.get("quantity"),
                "amount": d.get("amount"),
                "priority": d.get("priority", 0),
                "order_date": d.get("order_date"),
                "due_date": d.get("due_date"),
                "current_node_id": d.get("current_node_id"),
                "data_origin": d.get("data_origin", "source"),
            }
            if target_type == "sales_order":
                cust = by_id.get(f"customer:{d.get('customer_id')}", {})
                row["customer_number"] = cust.get("customer_number", "")
                row["unit_price"] = details.get("unit_price", "0")
            else:
                sup = by_id.get(f"supplier:{d.get('supplier_id')}", {})
                row["supplier_number"] = sup.get("supplier_number", "")
                row["unit_cost"] = details.get("unit_cost", "0")
            rows.append(row)
        return rows

    if table == "inventory":
        for rec in snapshot.records:
            if rec.record_type != "inventory":
                continue
            d = rec.data
            item = by_id.get(f"item:{d.get('item_id')}", {})
            rows.append(
                {
                    "sku": item.get("sku", ""),
                    "item_name": item.get("name", ""),
                    "warehouse": d.get("warehouse"),
                    "quantity": d.get("quantity"),
                    "data_origin": d.get("data_origin", "source"),
                }
            )
        return rows

    rec_type_map: dict[TableName, str] = {
        "items": "item",
        "customers": "customer",
        "suppliers": "supplier",
        "resources": "resource",
        "opening_balances": "balance",
    }
    target = rec_type_map[table]
    allowed = _ALLOWED_FIELDS[table]
    for rec in snapshot.records:
        if rec.record_type == target:
            rows.append({key: rec.data.get(key) for key in allowed})
    return rows


def _matches_filter(row: dict[str, Any], filt: RecordFilter) -> bool:
    actual = row.get(filt.field)
    if filt.op == "eq":
        return str(actual) == str(filt.value)
    if filt.op == "in":
        if not isinstance(filt.value, list):
            raise ValueError("Filter operator 'in' requires a list value")
        allowed = {str(v) for v in filt.value}
        return str(actual) in allowed
    if filt.op == "contains":
        return str(filt.value).lower() in str(actual or "").lower()
    if filt.op in {"gte", "lte"}:
        try:
            lhs = Decimal(str(actual))
            rhs = Decimal(str(filt.value))
            return lhs >= rhs if filt.op == "gte" else lhs <= rhs
        except Exception:
            lhs_s, rhs_s = str(actual or ""), str(filt.value)
            return lhs_s >= rhs_s if filt.op == "gte" else lhs_s <= rhs_s
    return False


def _sort_key(value: Any) -> tuple[int, Decimal | str]:
    if value is None or value == "":
        return (2, "")
    try:
        return (0, Decimal(str(value)))
    except Exception:
        return (1, str(value))


def make_snapshot_tools(
    store: StateStore,
    process_catalog: RuntimeProcessCatalog,
) -> tuple[ToolSpec[Any], ToolSpec[Any]]:
    """Construct the two read-only snapshot inspection & querying reference tools."""

    def inspect_snapshot(
        inp: InspectSnapshotInput,
        ctx: ToolExecutionContext,
    ) -> dict[str, Any]:
        # Step 1: Load detached DataSnapshot dynamically for the current request's snapshot_id.
        snapshot = store.load_snapshot(ctx.snapshot_id)
        as_of = _parse_iso(snapshot.manifest.as_of_time) or datetime.now(UTC)

        # Step 2: Aggregate Sales Orders, Stock Alerts, and Opening Balances deterministically.
        orders = [
            rec
            for rec in snapshot.records
            if rec.record_type == "business_object" and rec.data.get("object_type") == "sales_order"
        ]
        statuses = Counter(str(rec.data.get("status")) for rec in orders)
        total_value = sum((Decimal(str(rec.data.get("amount", 0))) for rec in orders), Decimal())
        backlog = [rec for rec in orders if rec.data.get("status") == "backlog"]
        backlog_value = sum((Decimal(str(rec.data.get("amount", 0))) for rec in backlog), Decimal())
        fulfilled = sum(statuses[st] for st in ("paid", "shipped"))
        overdue_count = sum(
            1
            for rec in orders
            if str(rec.data.get("status")) not in {"paid", "shipped", "cancelled"}
            and (_parse_iso(rec.data.get("due_date")) or as_of) < as_of
        )

        # Inventory low-stock check.
        items_by_id: dict[str, dict[str, Any]] = {
            str(rec.data["id"]): rec.data
            for rec in snapshot.records
            if rec.record_type == "item"
        }
        on_hand_by_sku: dict[str, Decimal] = defaultdict(Decimal)
        for rec in snapshot.records:
            if rec.record_type == "inventory":
                item = items_by_id.get(str(rec.data.get("item_id")), {})
                if item:
                    on_hand_by_sku[str(item["sku"])] += Decimal(str(rec.data.get("quantity", 0)))

        low_stock_skus = [
            {
                "sku": str(item["sku"]),
                "name": str(item.get("name", "")),
                "on_hand": str(on_hand_by_sku.get(str(item["sku"]), Decimal())),
                "reorder_point": str(item.get("reorder_point", 0)),
            }
            for item in items_by_id.values()
            if on_hand_by_sku.get(str(item["sku"]), Decimal())
            <= Decimal(str(item.get("reorder_point", 0)))
        ]
        low_stock_skus.sort(key=lambda row: Decimal(row["on_hand"]))

        balances = {
            str(rec.data["account_code"]): str(rec.data["amount"])
            for rec in snapshot.records
            if rec.record_type == "balance"
        }

        payload: dict[str, Any] = {
            "snapshot_id": snapshot.manifest.snapshot_id,
            "snapshot_hash": snapshot.manifest.content_hash,
            "snapshot_as_of_time": snapshot.manifest.as_of_time.isoformat(),
            "state_type": "actual",
            "summary": {
                "sales_order_count": len(orders),
                "current_order_value": str(total_value),
                "fulfilled_orders": fulfilled,
                "fulfilment_rate": str(
                    (Decimal(fulfilled) / Decimal(len(orders))).quantize(Decimal("0.0001"))
                    if orders
                    else Decimal()
                ),
                "backlog_count": len(backlog),
                "backlog_value": str(backlog_value),
                "overdue_orders": overdue_count,
                "low_stock_sku_count": len(low_stock_skus),
                "cash_balance": balances.get("CASH", "0"),
                "accounts_receivable": balances.get("ACCOUNTS_RECEIVABLE", "0"),
                "accounts_payable": balances.get("ACCOUNTS_PAYABLE", "0"),
            },
            "status_counts": dict(sorted(statuses.items())),
            "top_low_stock_skus": low_stock_skus[:8],
        }

        # Step 3: Optionally attach OOP OperationModel queue bottlenecks and resource pool load.
        if inp.include_node_details:
            op_model = OperationModel.from_snapshot(snapshot, process_catalog).to_dict()
            payload["operation_summary"] = op_model.get("summary", {})
            payload["resource_pools"] = op_model.get("resource_pools", [])

        return dict(canonical_data(payload))

    def query_snapshot_records(
        inp: QuerySnapshotRecordsInput,
        ctx: ToolExecutionContext,
    ) -> dict[str, Any]:
        # Step 1: Validate all requested filter/sort/group fields against table allowlist.
        allowed = _ALLOWED_FIELDS[inp.table]
        for filt in inp.filters:
            if filt.field not in allowed:
                raise ValueError(
                    f"Field {filt.field!r} is invalid for table {inp.table!r}; "
                    f"allowed={sorted(allowed)}"
                )
        if inp.sort_by and inp.sort_by not in allowed:
            raise ValueError(f"Invalid sort_by field {inp.sort_by!r} for {inp.table!r}")
        if inp.group_by and inp.group_by not in allowed:
            raise ValueError(f"Invalid group_by field {inp.group_by!r} for {inp.table!r}")

        # Step 2: Load snapshot and apply filters deterministically across all rows.
        snapshot = store.load_snapshot(ctx.snapshot_id)
        rows = _table_rows_from_snapshot(snapshot, inp.table)
        matched = [row for row in rows if all(_matches_filter(row, f) for f in inp.filters)]

        # Step 3: Compute totals over ALL matched rows before optional grouping or pagination.
        total_amount = sum(
            (Decimal(str(r["amount"])) for r in matched if r.get("amount") is not None),
            Decimal(),
        )
        total_quantity = sum(
            (Decimal(str(r["quantity"])) for r in matched if r.get("quantity") is not None),
            Decimal(),
        )

        # Step 4: Return grouped aggregates OR sorted paginated records.
        group_field = inp.group_by
        if group_field:
            grouped: dict[str, dict[str, Any]] = {}
            for row in matched:
                key = str(row.get(group_field) or "Unknown")
                bucket = grouped.setdefault(
                    key,
                    {
                        group_field: key,
                        "count": 0,
                        "sum_amount": Decimal(),
                        "sum_quantity": Decimal(),
                    },
                )
                bucket["count"] += 1
                if row.get("amount") is not None:
                    bucket["sum_amount"] += Decimal(str(row["amount"]))
                if row.get("quantity") is not None:
                    bucket["sum_quantity"] += Decimal(str(row["quantity"]))
            groups = sorted(
                grouped.values(),
                key=lambda g: (-int(g["count"]), str(g[group_field])),
            )
            return dict(
                canonical_data(
                    {
                        "snapshot_id": ctx.snapshot_id,
                        "table": inp.table,
                        "matched_count": len(matched),
                        "totals": {
                            "count": len(matched),
                            "sum_amount": total_amount,
                            "sum_quantity": total_quantity,
                        },
                        "groups": groups[: inp.limit],
                    }
                )
            )

        sort_field = inp.sort_by
        if sort_field:
            matched.sort(
                key=lambda r: _sort_key(r.get(sort_field)),
                reverse=(inp.sort_dir == "desc"),
            )

        page = matched[inp.offset : inp.offset + inp.limit]
        return dict(
            canonical_data(
                {
                    "snapshot_id": ctx.snapshot_id,
                    "table": inp.table,
                    "matched_count": len(matched),
                    "returned_count": len(page),
                    "offset": inp.offset,
                    "totals": {
                        "count": len(matched),
                        "sum_amount": total_amount,
                        "sum_quantity": total_quantity,
                    },
                    "records": page,
                }
            )
        )

    inspect_spec = ToolSpec(
        name="inspect_snapshot",
        description=(
            "Inspect overall business KPIs, order backlog, stock alerts, balances, and process "
            "queue bottlenecks for the current immutable DataSnapshot."
        ),
        input_model=InspectSnapshotInput,
        access="read",
        handler=inspect_snapshot,
        skill_tags=("core",),
        state_type="actual",
    )
    query_spec = ToolSpec(
        name="query_snapshot_records",
        description=(
            "Filter, sort, group, and paginate rows from one of the 8 canonical snapshot tables "
            "(sales_orders, purchase_orders, inventory, items, customers, suppliers, "
            "resources, opening_balances)."
        ),
        input_model=QuerySnapshotRecordsInput,
        access="read",
        handler=query_snapshot_records,
        skill_tags=("core",),
        state_type="actual",
    )
    return inspect_spec, query_spec
