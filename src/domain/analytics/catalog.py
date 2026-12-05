"""The data catalog: every dataset the AI can query, what each column means, how they relate.

Two families of datasets, both computed from one ``DataSnapshot``:

* the 8 canonical tables (``domain.snapshot.tables``) — the data as imported;
* 4 operation-model views (``domain.analytics.operation_model``) — orders placed on their
  process step, already joined with party, item, step, resource and blocking reason.

``describe_tables`` shows this catalog to the model; ``query_snapshot_records`` reads it.
``tests/unit/test_data_catalog.py`` checks that the declared columns match the real rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any, Literal, cast, get_args

from domain.analytics.operation_model import OperationModel
from domain.process.catalog import RuntimeProcessCatalog
from domain.serialization import to_decimal
from domain.snapshot.models import DataSnapshot
from domain.snapshot.tables import TABLE_NAMES, Row, TableName, build_tables

ColumnType = Literal["string", "decimal", "integer", "boolean", "datetime"]
OperationViewName = Literal["process_orders", "process_steps", "resource_pools", "stock_positions"]
DatasetName = Literal[
    "sales_orders",
    "purchase_orders",
    "inventory",
    "items",
    "customers",
    "suppliers",
    "resources",
    "opening_balances",
    "process_orders",
    "process_steps",
    "resource_pools",
    "stock_positions",
]
DATASET_NAMES: tuple[DatasetName, ...] = get_args(DatasetName)
OPERATION_VIEWS: tuple[OperationViewName, ...] = get_args(OperationViewName)


@dataclass(frozen=True)
class Column:
    name: str
    type: ColumnType
    description: str


@dataclass(frozen=True)
class Relation:
    """``dataset.field`` points at ``target.target_field`` (unique in the target)."""

    dataset: DatasetName
    field: str
    target: DatasetName
    target_field: str


@dataclass(frozen=True)
class Dataset:
    name: DatasetName
    source: Literal["table", "operation_model"]
    description: str
    primary_key: tuple[str, ...]
    columns: tuple[Column, ...]

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)


def _c(name: str, type_: ColumnType, description: str) -> Column:
    return Column(name, type_, description)


_ORIGIN = _c("data_origin", "string", "Where the row came from: source, generated or ui_edit")
_ORDER_COMMON = (
    _c("order_number", "string", "Order number (primary key)"),
    _c("sku", "string", "Item ordered; see items.sku"),
    _c("quantity", "decimal", "Units ordered"),
    _c("amount", "decimal", "Order value in SGD (quantity × unit price/cost)"),
    _c("status", "string", "Business status from the source system"),
    _c("process_id", "string", "Process the order runs through"),
    _c("current_node_id", "string", "Process step the order is at; see process_steps.node_id"),
    _c("priority", "integer", "Higher = more urgent"),
    _c("order_date", "datetime", "When the order was placed (ISO 8601)"),
    _c("due_date", "datetime", "Promised date (ISO 8601)"),
    _ORIGIN,
)

DATASETS: dict[DatasetName, Dataset] = {
    d.name: d
    for d in (
        Dataset(
            "sales_orders",
            "table",
            "Customer orders (one line per order) running through order_to_cash.",
            ("order_number",),
            (
                *_ORDER_COMMON,
                _c("customer_number", "string", "Buying customer; see customers"),
                _c("unit_price", "decimal", "Selling price per unit, SGD"),
            ),
        ),
        Dataset(
            "purchase_orders",
            "table",
            "Replenishment orders to suppliers running through procure_to_pay.",
            ("order_number",),
            (
                *_ORDER_COMMON,
                _c("supplier_number", "string", "Supplying vendor; see suppliers"),
                _c("unit_cost", "decimal", "Purchase cost per unit, SGD"),
            ),
        ),
        Dataset(
            "inventory",
            "table",
            "Stock on hand per SKU and warehouse.",
            ("sku", "warehouse"),
            (
                _c("sku", "string", "Item; see items.sku"),
                _c("item_name", "string", "Item name"),
                _c("warehouse", "string", "Warehouse code"),
                _c("quantity", "decimal", "Units on hand"),
                _c("reorder_point", "decimal", "Reorder threshold from the item master"),
                _c("standard_cost", "decimal", "Standard cost per unit, SGD"),
                _c("stock_value", "decimal", "quantity × standard_cost, SGD"),
                _c("stock_status", "string", "healthy / low_stock / out_of_stock"),
                _ORIGIN,
            ),
        ),
        Dataset(
            "items",
            "table",
            "Item master: cost, price, margin and reorder threshold per SKU.",
            ("sku",),
            (
                _c("sku", "string", "Item code (primary key)"),
                _c("name", "string", "Item name"),
                _c("standard_cost", "decimal", "Standard cost per unit, SGD"),
                _c("list_price", "decimal", "List price per unit, SGD"),
                _c("unit_margin", "decimal", "list_price − standard_cost, SGD"),
                _c("margin_pct", "decimal", "unit_margin / list_price × 100"),
                _c("reorder_point", "decimal", "Reorder when stock falls to this level"),
                _c("active", "boolean", "Whether the item is still sold"),
                _ORIGIN,
            ),
        ),
        Dataset(
            "customers",
            "table",
            "Customer directory with their sales-order totals.",
            ("customer_number",),
            (
                _c("customer_number", "string", "Customer code (primary key)"),
                _c("name", "string", "Customer name"),
                _c("active", "boolean", "Whether the customer is active"),
                _c("order_count", "integer", "Number of sales orders"),
                _c("total_order_value", "decimal", "Sum of sales order amounts, SGD"),
                _c("backlog_orders", "integer", "Sales orders with status backlog"),
                _ORIGIN,
            ),
        ),
        Dataset(
            "suppliers",
            "table",
            "Supplier directory with their purchase-order totals.",
            ("supplier_number",),
            (
                _c("supplier_number", "string", "Supplier code (primary key)"),
                _c("name", "string", "Supplier name"),
                _c("active", "boolean", "Whether the supplier is active"),
                _c("po_count", "integer", "Number of purchase orders"),
                _c("total_po_value", "decimal", "Sum of purchase order amounts, SGD"),
                _ORIGIN,
            ),
        ),
        Dataset(
            "resources",
            "table",
            "Staff capacity assigned to process steps (as imported).",
            ("resource_type", "node_id"),
            (
                _c("process_id", "string", "Process"),
                _c("node_id", "string", "Process step the capacity is attached to"),
                _c("resource_type", "string", "Staff pool; see resource_pools"),
                _c("capacity_units", "decimal", "Number of people / parallel units"),
                _c("effective_at", "datetime", "When this capacity took effect"),
                _ORIGIN,
            ),
        ),
        Dataset(
            "opening_balances",
            "table",
            "Ledger balances (CASH, ACCOUNTS_RECEIVABLE, ACCOUNTS_PAYABLE, …).",
            ("account_code",),
            (
                _c("account_code", "string", "Account (primary key)"),
                _c("amount", "decimal", "Balance"),
                _c("currency", "string", "Currency code"),
                _c("business_timestamp", "datetime", "Balance date"),
                _ORIGIN,
            ),
        ),
        Dataset(
            "process_orders",
            "operation_model",
            "Every sales and purchase order placed on its process step, already joined with "
            "customer/supplier name, item name, the step's staff pool, overdue and stock-block "
            "flags. Best starting point for 'where is work stuck / which orders are late'.",
            ("object_number",),
            (
                _c("object_number", "string", "Order number (= sales/purchase order_number)"),
                _c("object_type", "string", "sales_order or purchase_order"),
                _c("process_id", "string", "order_to_cash or procure_to_pay"),
                _c("current_node_id", "string", "Step the order is at"),
                _c("current_step_label", "string", "Human label of that step"),
                _c("current_resource", "string", "Staff pool that works this step"),
                _c("status", "string", "Business status from the source system"),
                _c("completed", "boolean", "True if the order finished its process"),
                _c("party_id", "string", "Customer number (sales) or supplier number (purchase)"),
                _c("party_name", "string", "Customer or supplier name"),
                _c("sku", "string", "Item; see items.sku"),
                _c("item_name", "string", "Item name"),
                _c("quantity", "decimal", "Units"),
                _c("amount", "decimal", "Order value, SGD"),
                _c("priority", "integer", "Higher = more urgent"),
                _c("order_date", "datetime", "When the order was placed"),
                _c("due_date", "datetime", "Promised date"),
                _c("overdue", "boolean", "Past due_date and not completed"),
                _c("overdue_hours", "decimal", "Hours past due_date (0 if not overdue)"),
                _c("blocked", "boolean", "Waiting at a stock gate because stock is short"),
                _c("blocking_reason", "string", "Why it is blocked (empty if not blocked)"),
                _c("linked_pos", "string", "Comma-separated open purchase orders for this SKU"),
            ),
        ),
        Dataset(
            "process_steps",
            "operation_model",
            "One row per process step: queue size, blocked orders, workload and drain time.",
            ("process_id", "node_id"),
            (
                _c("process_id", "string", "Process"),
                _c("node_id", "string", "Step id"),
                _c("label", "string", "Step name"),
                _c("step_index", "integer", "Position in the process (0 = first)"),
                _c("resource_type", "string", "Staff pool working this step"),
                _c("capacity_units", "decimal", "People in that pool"),
                _c("duration_hours", "decimal", "Work hours per order at this step"),
                _c("entered_count", "integer", "Orders that reached this step"),
                _c("passed_count", "integer", "Orders already past this step"),
                _c("queue_depth", "integer", "Orders waiting at this step now"),
                _c("completed_count", "integer", "Orders that finished at this terminal step"),
                _c("backlog_count", "integer", "Queued orders with backlog status"),
                _c("blocked_count", "integer", "Queued orders blocked by stock"),
                _c("queued_quantity", "decimal", "Units waiting"),
                _c("queued_value_sgd", "decimal", "Order value waiting, SGD"),
                _c("required_work_hours", "decimal", "Hours of work needed to clear the queue"),
                _c("estimated_drain_hours", "decimal", "Hours to clear it with current staff"),
                _c("workload_status", "string", "blocked / bottleneck / active / flowing / idle"),
            ),
        ),
        Dataset(
            "resource_pools",
            "operation_model",
            "One row per staff pool: capacity, which steps it serves, its current backlog.",
            ("resource_type",),
            (
                _c("resource_type", "string", "Staff pool (primary key)"),
                _c("capacity_units", "decimal", "People in the pool"),
                _c("assigned_nodes", "string", "Comma-separated process.step it works"),
                _c("queued_objects", "integer", "Orders waiting for this pool"),
                _c("blocked_objects", "integer", "Of those, blocked by stock"),
                _c("queued_work_hours", "decimal", "Hours of work waiting"),
                _c("estimated_drain_hours", "decimal", "Hours to clear it"),
            ),
        ),
        Dataset(
            "stock_positions",
            "operation_model",
            "Stock per SKU/warehouse against queued sales demand and incoming purchase supply.",
            ("sku", "warehouse"),
            (
                _c("sku", "string", "Item; see items.sku"),
                _c("item_name", "string", "Item name"),
                _c("warehouse", "string", "Warehouse code"),
                _c("on_hand", "decimal", "Units on hand"),
                _c("reorder_point", "decimal", "Reorder threshold"),
                _c("queued_o2c_demand", "decimal", "Units needed by sales orders not yet shipped"),
                _c("net_after_queue", "decimal", "on_hand − queued demand"),
                _c("incoming_p2p_qty", "decimal", "Units on open purchase orders"),
                _c("linked_pos", "string", "Comma-separated open purchase orders"),
                _c("status", "string", "shortage (net < 0) / low (≤ reorder point) / healthy"),
            ),
        ),
    )
}

RELATIONS: tuple[Relation, ...] = (
    Relation("sales_orders", "customer_number", "customers", "customer_number"),
    Relation("sales_orders", "sku", "items", "sku"),
    Relation("purchase_orders", "supplier_number", "suppliers", "supplier_number"),
    Relation("purchase_orders", "sku", "items", "sku"),
    Relation("inventory", "sku", "items", "sku"),
    Relation("process_orders", "sku", "items", "sku"),
    Relation("process_orders", "current_resource", "resource_pools", "resource_type"),
    Relation("process_steps", "resource_type", "resource_pools", "resource_type"),
    Relation("resources", "resource_type", "resource_pools", "resource_type"),
    Relation("stock_positions", "sku", "items", "sku"),
)


def relations_of(dataset: DatasetName) -> dict[str, Relation]:
    return {r.field: r for r in RELATIONS if r.dataset == dataset}


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------


def _coerce(value: Any, type_: ColumnType) -> Any:
    if type_ == "decimal":
        return None if value is None else to_decimal(value)
    if type_ == "integer":
        return int(value or 0)
    if type_ == "boolean":
        return bool(value)
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return "" if value is None else str(value)


def _shape(name: OperationViewName, raw: list[dict[str, Any]]) -> list[Row]:
    columns = DATASETS[name].columns
    return [{c.name: _coerce(item.get(c.name), c.type) for c in columns} for item in raw]


def operation_views(model: dict[str, Any]) -> dict[OperationViewName, list[Row]]:
    """Flatten ``OperationModel.to_dict()`` into the four queryable views."""

    queues = [q for lane in model["lanes"] for q in lane["queues"]]
    steps = {(q["process_id"], q["node_id"]): q for q in queues}
    orders = []
    for obj in model["objects"]:
        step = steps.get((obj["process_id"], obj["current_node_id"]), {})
        orders.append(
            {
                **obj,
                "current_step_label": step.get("label", ""),
                "current_resource": step.get("resource_type") or "",
                "blocked": bool(obj.get("blocking_reason")),
            }
        )
    return {
        "process_orders": _shape("process_orders", orders),
        "process_steps": _shape("process_steps", queues),
        "resource_pools": _shape("resource_pools", model["resource_pools"]),
        "stock_positions": _shape("stock_positions", model["inventory_pool"]),
    }


class DatasetSource:
    """Lazily builds the datasets of one snapshot (the operation model only if asked for)."""

    def __init__(self, snapshot: DataSnapshot, catalog: RuntimeProcessCatalog) -> None:
        self.snapshot = snapshot
        self.catalog = catalog

    @cached_property
    def _tables(self) -> dict[TableName, list[Row]]:
        return build_tables(self.snapshot)

    @cached_property
    def _views(self) -> dict[OperationViewName, list[Row]]:
        return operation_views(OperationModel.from_snapshot(self.snapshot, self.catalog).to_dict())

    def rows(self, name: DatasetName) -> list[Row]:
        if name in TABLE_NAMES:
            return self._tables[name]
        return self._views[cast(OperationViewName, name)]


def sample_values(rows: list[Row], column: Column, *, limit: int = 12) -> dict[str, Any]:
    """Distinct values for low-cardinality text columns, range for numbers, examples otherwise."""

    values = [row.get(column.name) for row in rows if row.get(column.name) not in (None, "")]
    if not values:
        return {}
    if column.type in {"decimal", "integer"}:
        numbers = [to_decimal(v) for v in values]
        return {"min": min(numbers), "max": max(numbers)}
    if column.type == "datetime":
        texts = sorted(str(v) for v in values)
        return {"min": texts[0], "max": texts[-1]}
    if column.type == "boolean":
        true_count = sum(1 for v in values if v)
        return {"true_count": true_count, "false_count": len(rows) - true_count}
    distinct = sorted({str(v) for v in values})
    if len(distinct) <= limit:
        return {"values": distinct}
    return {"distinct_count": len(distinct), "examples": distinct[:3]}


__all__ = [
    "DATASETS",
    "DATASET_NAMES",
    "RELATIONS",
    "Column",
    "Dataset",
    "DatasetName",
    "DatasetSource",
    "Relation",
    "relations_of",
    "sample_values",
]
