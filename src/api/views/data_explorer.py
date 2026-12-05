"""Data & BI page (GET /api/v1/data/tables): table rows plus per-table KPIs and charts.

Rows come from ``domain.snapshot_tables``; this module only adds presentation: column
labels, a headline number, four KPI tiles, and one breakdown chart per table.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from decimal import Decimal
from typing import Any, cast

from db.table_manager import CANONICAL_TABLE_SPECS
from domain.serialization import canonical_data
from domain.snapshot_models import DataSnapshot
from domain.snapshot_tables import Row, TableName, build_tables

ZERO = Decimal("0")


def _col(key: str, label: str, kind: str = "text") -> dict[str, str]:
    return {"key": key, "label": label, "type": kind}


def _kpi(label: str, value: Any, fmt: str = "number", tone: str = "") -> dict[str, Any]:
    return {"label": label, "value": value, "format": fmt, "tone": tone}


def _bars(title: str, fmt: str, items: list[tuple[str, Any, str]]) -> dict[str, Any]:
    return {
        "title": title,
        "format": fmt,
        "items": [{"label": label, "value": value, "tone": tone} for label, value, tone in items],
    }


def _total(rows: list[Row], key: str) -> Decimal:
    return sum((row[key] for row in rows), ZERO)


def _top(rows: list[Row], key: str, n: int = 8) -> list[Row]:
    return sorted(rows, key=lambda row: row[key], reverse=True)[:n]


# --- one presentation function per canonical table -------------------------------------


def _sales_view(rows: list[Row]) -> dict[str, Any]:
    total = _total(rows, "amount")
    statuses = Counter(row["status"] for row in rows)
    backlog = statuses.get("backlog", 0)
    return {
        "label": "Sales Orders",
        "category": "Transactions",
        "description": "Customer sales orders driving the Order-to-Cash process.",
        "headline": {"label": "Total value", "value": total, "format": "sgd"},
        "filter_field": "status",
        "kpis": [
            _kpi("Total orders", len(rows)),
            _kpi("Order value", total, "sgd"),
            _kpi("Backlog orders", backlog, "number", "attention" if backlog else ""),
            _kpi("Fulfilled (shipped/paid)", statuses.get("paid", 0) + statuses.get("shipped", 0)),
        ],
        "breakdown": _bars(
            "Orders by status",
            "number",
            [(s, c, "attention" if s == "backlog" else "") for s, c in sorted(statuses.items())],
        ),
        "columns": [
            _col("order_number", "Order #"),
            _col("customer_number", "Customer"),
            _col("sku", "SKU"),
            _col("quantity", "Qty", "number"),
            _col("unit_price", "Unit Price", "sgd"),
            _col("amount", "Amount", "sgd"),
            _col("status", "Status", "status"),
            _col("current_node_id", "Process Step"),
            _col("priority", "Priority", "number"),
            _col("order_date", "Order Date", "date"),
            _col("due_date", "Due Date", "date"),
            _col("data_origin", "Origin", "status"),
        ],
    }


def _purchases_view(rows: list[Row]) -> dict[str, Any]:
    total = _total(rows, "amount")
    statuses = Counter(row["status"] for row in rows)
    return {
        "label": "Purchase Orders",
        "category": "Transactions",
        "description": "Supplier replenishment orders flowing through Procure-to-Pay.",
        "headline": {"label": "PO value", "value": total, "format": "sgd"},
        "filter_field": "status",
        "kpis": [
            _kpi("Total POs", len(rows)),
            _kpi("PO value", total, "sgd"),
            _kpi("Ordered / open", statuses.get("ordered", 0)),
            _kpi("Received", statuses.get("received", 0)),
        ],
        "breakdown": _bars(
            "Purchase orders by status", "number", [(s, c, "") for s, c in sorted(statuses.items())]
        ),
        "columns": [
            _col("order_number", "PO #"),
            _col("supplier_number", "Supplier"),
            _col("sku", "SKU"),
            _col("quantity", "Qty", "number"),
            _col("unit_cost", "Unit Cost", "sgd"),
            _col("amount", "Amount", "sgd"),
            _col("status", "Status", "status"),
            _col("current_node_id", "Process Step"),
            _col("order_date", "Order Date", "date"),
            _col("due_date", "Due Date", "date"),
            _col("data_origin", "Origin", "status"),
        ],
    }


def _inventory_view(rows: list[Row]) -> dict[str, Any]:
    value = _total(rows, "stock_value")
    unhealthy = sum(1 for row in rows if row["stock_status"] != "healthy")
    tone = {"out_of_stock": "critical", "low_stock": "attention"}
    return {
        "label": "Inventory Positions",
        "category": "Operations",
        "description": "Shared warehouse stock levels joined with item reorder thresholds.",
        "headline": {"label": "Stock value", "value": value, "format": "sgd"},
        "filter_field": "stock_status",
        "kpis": [
            _kpi("SKU positions", len(rows)),
            _kpi("On-hand units", _total(rows, "quantity")),
            _kpi("Value at std cost", value, "sgd"),
            _kpi("Low / out of stock", unhealthy, "number", "critical" if unhealthy else ""),
        ],
        "breakdown": _bars(
            "On-hand quantity by SKU",
            "number",
            [
                (r["sku"], r["quantity"], tone.get(r["stock_status"], ""))
                for r in _top(rows, "quantity")
            ],
        ),
        "columns": [
            _col("sku", "SKU"),
            _col("item_name", "Item Name"),
            _col("warehouse", "Warehouse"),
            _col("quantity", "On Hand", "number"),
            _col("reorder_point", "Reorder Pt", "number"),
            _col("standard_cost", "Std Cost", "sgd"),
            _col("stock_value", "Stock Value", "sgd"),
            _col("stock_status", "Health", "status"),
            _col("data_origin", "Origin", "status"),
        ],
    }


def _items_view(rows: list[Row]) -> dict[str, Any]:
    count = len(rows) or 1
    avg_margin = (_total(rows, "margin_pct") / count).quantize(Decimal("0.1"))
    avg_price = (_total(rows, "list_price") / count).quantize(Decimal("0.01"))
    return {
        "label": "Item Catalog",
        "category": "Master Data",
        "description": "SKU master data with standard costs, list prices, and margins.",
        "headline": {"label": "Avg margin", "value": f"{avg_margin}%", "format": "text"},
        "filter_field": "data_origin",
        "kpis": [
            _kpi("Total SKUs", len(rows)),
            _kpi("Active SKUs", sum(1 for r in rows if r["active"])),
            _kpi("Avg margin %", f"{avg_margin}%", "text"),
            _kpi("Avg list price", avg_price, "sgd"),
        ],
        "breakdown": _bars(
            "List price by SKU (SGD)",
            "sgd",
            [(r["sku"], r["list_price"], "") for r in _top(rows, "list_price")],
        ),
        "columns": [
            _col("sku", "SKU"),
            _col("name", "Product Name"),
            _col("standard_cost", "Std Cost", "sgd"),
            _col("list_price", "List Price", "sgd"),
            _col("unit_margin", "Unit Margin", "sgd"),
            _col("margin_pct", "Margin %", "number"),
            _col("reorder_point", "Reorder Pt", "number"),
            _col("active", "Active", "boolean"),
            _col("data_origin", "Origin", "status"),
        ],
    }


def _customers_view(rows: list[Row]) -> dict[str, Any]:
    ordered = _total(rows, "total_order_value")
    with_backlog = sum(1 for r in rows if r["backlog_orders"] > 0)
    return {
        "label": "Customers",
        "category": "Master Data",
        "description": "Customer directory joined with sales order totals and backlog counts.",
        "headline": {"label": "Ordered", "value": ordered, "format": "sgd"},
        "filter_field": "data_origin",
        "kpis": [
            _kpi("Total customers", len(rows)),
            _kpi("Active", sum(1 for r in rows if r["active"])),
            _kpi("Total ordered", ordered, "sgd"),
            _kpi("With backlog", with_backlog, "number", "attention" if with_backlog else ""),
        ],
        "breakdown": _bars(
            "Top customers by order value (SGD)",
            "sgd",
            [
                (r["name"], r["total_order_value"], "attention" if r["backlog_orders"] else "")
                for r in rows[:8]
            ],
        ),
        "columns": [
            _col("customer_number", "Customer #"),
            _col("name", "Name"),
            _col("active", "Active", "boolean"),
            _col("order_count", "Orders", "number"),
            _col("total_order_value", "Order Value", "sgd"),
            _col("backlog_orders", "Backlog", "number"),
            _col("data_origin", "Origin", "status"),
        ],
    }


def _suppliers_view(rows: list[Row]) -> dict[str, Any]:
    total = _total(rows, "total_po_value")
    return {
        "label": "Suppliers",
        "category": "Master Data",
        "description": "Vendor directory joined with Procure-to-Pay purchase totals.",
        "headline": {"label": "PO volume", "value": total, "format": "sgd"},
        "filter_field": "data_origin",
        "kpis": [
            _kpi("Total suppliers", len(rows)),
            _kpi("Active", sum(1 for r in rows if r["active"])),
            _kpi("Total PO value", total, "sgd"),
        ],
        "breakdown": _bars(
            "Purchase volume by supplier (SGD)",
            "sgd",
            [(r["name"], r["total_po_value"], "") for r in rows[:8]],
        ),
        "columns": [
            _col("supplier_number", "Supplier #"),
            _col("name", "Name"),
            _col("active", "Active", "boolean"),
            _col("po_count", "POs", "number"),
            _col("total_po_value", "PO Value", "sgd"),
            _col("data_origin", "Origin", "status"),
        ],
    }


def _resource_capacities(rows: list[Row]) -> dict[str, Decimal]:
    """Peak configured capacity per resource role (pools are shared across nodes)."""

    peak: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for row in rows:
        peak[row["resource_type"]] = max(peak[row["resource_type"]], row["capacity_units"])
    return dict(sorted(peak.items()))


def _resources_view(rows: list[Row]) -> dict[str, Any]:
    peak = _resource_capacities(rows)
    return {
        "label": "Process Resources",
        "category": "Operations",
        "description": "Staffing & capacity constraints attached to YAML process activities.",
        "headline": {"label": "Role types", "value": len(peak), "format": "number"},
        "filter_field": "process_id",
        "kpis": [
            _kpi("Node assignments", len(rows)),
            _kpi("Resource roles", len(peak)),
            _kpi("Peak pool units", sum(peak.values(), ZERO)),
        ],
        "breakdown": _bars(
            "Configured capacity units by role", "number", [(k, v, "") for k, v in peak.items()]
        ),
        "columns": [
            _col("process_id", "Process"),
            _col("node_id", "Activity Node"),
            _col("resource_type", "Resource Role"),
            _col("capacity_units", "Capacity Units", "number"),
            _col("effective_at", "Effective At", "date"),
            _col("data_origin", "Origin", "status"),
        ],
    }


def _balances_view(rows: list[Row]) -> dict[str, Any]:
    by_code = {r["account_code"]: r["amount"] for r in rows}
    cash = by_code.get("CASH", ZERO)
    return {
        "label": "Opening Balances",
        "category": "Finance",
        "description": "Starting general-ledger balances anchoring simulation accounting.",
        "headline": {"label": "Cash", "value": cash, "format": "sgd"},
        "filter_field": "data_origin",
        "kpis": [
            _kpi("Ledger accounts", len(rows)),
            _kpi("Cash", cash, "sgd"),
            _kpi("Inventory ledger", by_code.get("INVENTORY", ZERO), "sgd"),
            _kpi(
                "A/R vs A/P",
                by_code.get("ACCOUNTS_RECEIVABLE", ZERO) - by_code.get("ACCOUNTS_PAYABLE", ZERO),
                "sgd",
            ),
        ],
        "breakdown": _bars(
            "Starting ledger balances (SGD)",
            "sgd",
            [
                (
                    r["account_code"],
                    r["amount"],
                    "attention" if r["account_code"] == "ACCOUNTS_PAYABLE" else "",
                )
                for r in rows
            ],
        ),
        "columns": [
            _col("account_code", "Account Code"),
            _col("amount", "Balance", "sgd"),
            _col("currency", "Currency"),
            _col("business_timestamp", "As-of Timestamp", "date"),
            _col("data_origin", "Origin", "status"),
        ],
    }


# Table id -> (presentation, row_key). Order here is the order of tabs in the UI.
_VIEWS: dict[TableName, tuple[Callable[[list[Row]], dict[str, Any]], Callable[[Row], str]]] = {
    "sales_orders": (_sales_view, lambda r: r["order_number"]),
    "purchase_orders": (_purchases_view, lambda r: r["order_number"]),
    "inventory": (_inventory_view, lambda r: f"{r['sku']}|{r['warehouse']}"),
    "items": (_items_view, lambda r: r["sku"]),
    "customers": (_customers_view, lambda r: r["customer_number"]),
    "suppliers": (_suppliers_view, lambda r: r["supplier_number"]),
    "resources": (_resources_view, lambda r: f"{r['resource_type']}|{r['node_id']}"),
    "opening_balances": (_balances_view, lambda r: r["account_code"]),
}


def _canonical_table(table_id: TableName, rows: list[Row]) -> dict[str, Any]:
    present, row_key = _VIEWS[table_id]
    spec = CANONICAL_TABLE_SPECS[table_id]
    return {
        "id": table_id,
        **present(rows),
        "row_count": len(rows),
        "origins": dict(sorted(Counter(r["data_origin"] for r in rows).items())),
        "editable": True,
        "is_custom": False,
        "primary_key": spec["primary_key"],
        "required_columns": spec["required_columns"],
        "rows": [{"row_key": row_key(r), **r} for r in rows],
    }


def _custom_table(custom: dict[str, Any]) -> dict[str, Any]:
    rows = [
        {**row, "row_key": str(row.get("_row_id", idx))}
        for idx, row in enumerate(custom["rows"], start=1)
    ]
    columns = list(custom["columns"])
    first_col = columns[0]["key"] if columns else "row_key"
    value_counts = Counter(str(r.get(first_col, "")) for r in rows[:200])
    return {
        "id": custom["table_id"],
        "label": custom["label"],
        "category": "Custom",
        "description": custom["description"],
        "row_count": len(rows),
        "editable": True,
        "is_custom": True,
        "primary_key": "_row_id",
        "required_columns": [c["key"] for c in columns],
        "headline": {"label": "Columns", "value": len(columns), "format": "number"},
        "origins": {"custom": len(rows)},
        "filter_field": None,
        "kpis": [
            _kpi("Rows", len(rows)),
            _kpi("Columns", len(columns)),
            _kpi("Kind", "Custom BI", "text"),
        ],
        "breakdown": _bars(
            f"Top values in {first_col}",
            "number",
            [(label or "(empty)", count, "") for label, count in value_counts.most_common(8)],
        ),
        "columns": columns,
        "rows": rows,
    }


def _node_objects(rows: list[Row]) -> dict[str, list[Row]]:
    """Orders grouped by the process node they currently sit on (``process:node``)."""

    grouped: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        grouped[f"{r['process_id']}:{r['current_node_id']}"].append(
            {
                "object_number": r["order_number"],
                **{k: r[k] for k in ("sku", "status", "amount", "quantity", "priority")},
            }
        )
    return dict(sorted(grouped.items()))


def build_data_tables(
    snapshot: DataSnapshot,
    source_manifest: dict[str, Any],
    *,
    custom_tables: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project all 8 canonical tables (plus any custom BI tables) from one snapshot."""

    rows_by_table = build_tables(snapshot)
    tables = [_canonical_table(table_id, rows_by_table[table_id]) for table_id in _VIEWS]
    tables += [_custom_table(custom) for custom in custom_tables or []]
    orders = rows_by_table["sales_orders"] + rows_by_table["purchase_orders"]
    manifest = snapshot.manifest
    return cast(
        dict[str, Any],
        canonical_data(
            {
                "schema_version": "data-tables-v1",
                "snapshot_id": manifest.snapshot_id,
                "snapshot_hash": manifest.content_hash,
                "company_id": manifest.company_id,
                "as_of_time": manifest.as_of_time,
                "dataset_name": source_manifest.get("dataset", "Loaded Dataset"),
                "total_rows": sum(int(t["row_count"]) for t in tables),
                "tables": tables,
                "node_objects": _node_objects(orders),
                "resource_capacities": _resource_capacities(rows_by_table["resources"]),
            }
        ),
    )
