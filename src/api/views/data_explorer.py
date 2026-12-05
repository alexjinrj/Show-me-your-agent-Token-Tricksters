"""Read-only Power BI table and process-overlay projections over a DataSnapshot."""

from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
from typing import Any, cast

from db.table_manager import CANONICAL_TABLE_SPECS
from domain.models import DataSnapshot, SnapshotRecord
from domain.serialization import canonical_data


def _dec(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


def _col(key: str, label: str, kind: str = "text") -> dict[str, str]:
    return {"key": key, "label": label, "type": kind}


def _kpi(label: str, value: Any, fmt: str = "number", tone: str = "") -> dict[str, Any]:
    return {"label": label, "value": value, "format": fmt, "tone": tone}


def _origin_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(str(row.get("data_origin") or "unknown") for row in rows)
    return dict(sorted(counts.items()))


def build_data_tables(
    snapshot: DataSnapshot,
    source_manifest: dict[str, Any],
    *,
    custom_tables: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project all 8 canonical tables and process-node overlays from an immutable DataSnapshot."""

    by_type: dict[str, list[SnapshotRecord]] = defaultdict(list)
    for rec in snapshot.records:
        if rec.record_type == "business_object":
            obj_type = str(rec.data.get("object_type") or "unknown")
            by_type[obj_type].append(rec)
        else:
            by_type[rec.record_type].append(rec)

    items_by_id: dict[str, dict[str, Any]] = {}
    items_rows: list[dict[str, Any]] = []
    for rec in by_type["item"]:
        d = rec.data
        items_by_id[str(d["id"])] = d
        cost = _dec(d.get("standard_cost"))
        price = _dec(d.get("list_price"))
        margin = price - cost
        margin_pct = (margin / price * Decimal("100")) if price > 0 else Decimal("0")
        items_rows.append(
            {
                "row_key": d["sku"],
                "sku": d["sku"],
                "name": d["name"],
                "standard_cost": cost,
                "list_price": price,
                "unit_margin": margin,
                "margin_pct": margin_pct.quantize(Decimal("0.1")),
                "reorder_point": _dec(d.get("reorder_point")),
                "active": bool(d.get("active", True)),
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    items_rows.sort(key=lambda r: str(r["sku"]))

    # Pre-aggregate sales & purchase orders while building transaction rows
    sales_by_customer: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "value": Decimal("0"), "backlog": 0}
    )
    sales_rows: list[dict[str, Any]] = []
    node_objects: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for rec in by_type["sales_order"]:
        d = rec.data
        raw_details = d.get("details")
        details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
        cust_num = str(details.get("customer_number", ""))
        sku = str(details.get("sku", ""))
        amt = _dec(d.get("amount"))
        qty = _dec(d.get("quantity"))
        status = str(d.get("status", ""))
        node_id = str(d.get("current_node_id", ""))
        proc_id = str(d.get("process_id", "order_to_cash"))
        priority = int(d.get("priority", 0))

        if cust_num:
            sales_by_customer[cust_num]["count"] += 1
            sales_by_customer[cust_num]["value"] += amt
            if status == "backlog":
                sales_by_customer[cust_num]["backlog"] += 1

        node_objects[f"{proc_id}:{node_id}"].append(
            {
                "object_number": str(d["object_number"]),
                "sku": sku,
                "status": status,
                "amount": amt,
                "quantity": qty,
                "priority": priority,
            }
        )
        sales_rows.append(
            {
                "row_key": str(d["object_number"]),
                "order_number": str(d["object_number"]),
                "customer_number": cust_num,
                "sku": sku,
                "quantity": qty,
                "unit_price": _dec(details.get("unit_price")),
                "amount": amt,
                "status": status,
                "current_node_id": node_id,
                "priority": priority,
                "order_date": str(details.get("order_date", d.get("business_timestamp", ""))),
                "due_date": str(details.get("due_date", "")),
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    sales_rows.sort(key=lambda r: str(r["order_number"]))

    po_by_supplier: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "value": Decimal("0")}
    )
    po_rows: list[dict[str, Any]] = []
    for rec in by_type["purchase_order"]:
        d = rec.data
        raw_details = d.get("details")
        details = raw_details if isinstance(raw_details, dict) else {}
        supp_num = str(details.get("supplier_number", ""))
        sku = str(details.get("sku", ""))
        amt = _dec(d.get("amount"))
        qty = _dec(d.get("quantity"))
        status = str(d.get("status", ""))
        node_id = str(d.get("current_node_id", ""))
        proc_id = str(d.get("process_id", "procure_to_pay"))
        priority = int(d.get("priority", 0))

        if supp_num:
            po_by_supplier[supp_num]["count"] += 1
            po_by_supplier[supp_num]["value"] += amt

        node_objects[f"{proc_id}:{node_id}"].append(
            {
                "object_number": str(d["object_number"]),
                "sku": sku,
                "status": status,
                "amount": amt,
                "quantity": qty,
                "priority": priority,
            }
        )
        po_rows.append(
            {
                "row_key": str(d["object_number"]),
                "order_number": str(d["object_number"]),
                "supplier_number": supp_num,
                "sku": sku,
                "quantity": qty,
                "unit_cost": _dec(details.get("unit_cost")),
                "amount": amt,
                "status": status,
                "current_node_id": node_id,
                "order_date": str(details.get("order_date", d.get("business_timestamp", ""))),
                "due_date": str(details.get("due_date", "")),
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    po_rows.sort(key=lambda r: str(r["order_number"]))

    inventory_rows: list[dict[str, Any]] = []
    for rec in by_type["inventory"]:
        d = rec.data
        item = items_by_id.get(str(d.get("item_id", "")), {})
        sku = str(item.get("sku", d.get("item_id", "")))
        qty = _dec(d.get("quantity"))
        reorder_pt = _dec(item.get("reorder_point"))
        std_cost = _dec(item.get("standard_cost"))
        stock_val = (qty * std_cost).quantize(Decimal("0.01"))
        if qty <= 0:
            stock_status = "out_of_stock"
        elif qty <= reorder_pt:
            stock_status = "low_stock"
        else:
            stock_status = "healthy"
        inventory_rows.append(
            {
                "row_key": f"{sku}|{d.get('warehouse', '')}",
                "sku": sku,
                "item_name": str(item.get("name", sku)),
                "warehouse": str(d.get("warehouse", "")),
                "quantity": qty,
                "reorder_point": reorder_pt,
                "standard_cost": std_cost,
                "stock_value": stock_val,
                "stock_status": stock_status,
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    inventory_rows.sort(key=lambda r: (str(r["sku"]), str(r["warehouse"])))

    customer_rows: list[dict[str, Any]] = []
    for rec in by_type["customer"]:
        d = rec.data
        cnum = str(d["customer_number"])
        agg = sales_by_customer[cnum]
        customer_rows.append(
            {
                "row_key": cnum,
                "customer_number": cnum,
                "name": str(d["name"]),
                "active": bool(d.get("active", True)),
                "order_count": agg["count"],
                "total_order_value": agg["value"],
                "backlog_orders": agg["backlog"],
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    customer_rows.sort(key=lambda r: (-_dec(r["total_order_value"]), str(r["customer_number"])))

    supplier_rows: list[dict[str, Any]] = []
    for rec in by_type["supplier"]:
        d = rec.data
        snum = str(d["supplier_number"])
        agg = po_by_supplier[snum]
        supplier_rows.append(
            {
                "row_key": snum,
                "supplier_number": snum,
                "name": str(d["name"]),
                "active": bool(d.get("active", True)),
                "po_count": agg["count"],
                "total_po_value": agg["value"],
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    supplier_rows.sort(key=lambda r: (-_dec(r["total_po_value"]), str(r["supplier_number"])))

    resource_rows: list[dict[str, Any]] = []
    resource_capacities: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for rec in by_type["resource"]:
        d = rec.data
        rtype = str(d.get("resource_type", ""))
        units = _dec(d.get("capacity_units"))
        if units > resource_capacities[rtype]:
            resource_capacities[rtype] = units
        resource_rows.append(
            {
                "row_key": f"{rtype}|{d.get('node_id', '')}",
                "process_id": str(d.get("process_id", "")),
                "node_id": str(d.get("node_id", "")),
                "resource_type": rtype,
                "capacity_units": units,
                "effective_at": str(d.get("effective_at", "")),
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    resource_rows.sort(key=lambda r: (str(r["process_id"]), str(r["node_id"])))

    balance_rows: list[dict[str, Any]] = []
    balance_by_code: dict[str, Decimal] = {}
    for rec in by_type["balance"]:
        d = rec.data
        code = str(d["account_code"])
        amt = _dec(d.get("amount"))
        balance_by_code[code] = amt
        balance_rows.append(
            {
                "row_key": code,
                "account_code": code,
                "amount": amt,
                "currency": str(d.get("currency", "SGD")),
                "business_timestamp": str(d.get("business_timestamp", "")),
                "data_origin": str(d.get("data_origin", "unknown")),
            }
        )
    balance_rows.sort(key=lambda r: str(r["account_code"]))

    # Compute KPIs and visual breakdowns per table
    sales_total = sum((_dec(r["amount"]) for r in sales_rows), Decimal("0"))
    sales_status_counts = Counter(str(r["status"]) for r in sales_rows)
    sales_backlog_count = sales_status_counts.get("backlog", 0)
    sales_fulfilled_count = sales_status_counts.get("paid", 0) + sales_status_counts.get(
        "shipped", 0
    )

    po_total = sum((_dec(r["amount"]) for r in po_rows), Decimal("0"))
    po_status_counts = Counter(str(r["status"]) for r in po_rows)

    inv_total_units = sum((_dec(r["quantity"]) for r in inventory_rows), Decimal("0"))
    inv_total_val = sum((_dec(r["stock_value"]) for r in inventory_rows), Decimal("0"))
    inv_low_count = sum(1 for r in inventory_rows if r["stock_status"] != "healthy")

    avg_margin = (
        (sum((_dec(r["margin_pct"]) for r in items_rows), Decimal("0")) / len(items_rows))
        if items_rows
        else Decimal("0")
    ).quantize(Decimal("0.1"))
    avg_price = (
        (sum((_dec(r["list_price"]) for r in items_rows), Decimal("0")) / len(items_rows))
        if items_rows
        else Decimal("0")
    ).quantize(Decimal("0.01"))

    cust_total_ordered = sum((_dec(r["total_order_value"]) for r in customer_rows), Decimal("0"))
    cust_with_backlog = sum(1 for r in customer_rows if int(r["backlog_orders"]) > 0)

    res_by_type: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for r in resource_rows:
        res_by_type[str(r["resource_type"])] += _dec(r["capacity_units"])

    tables: list[dict[str, Any]] = [
        {
            "id": "sales_orders",
            "label": "Sales Orders",
            "category": "Transactions",
            "description": "Customer sales orders driving the Order-to-Cash process.",
            "row_count": len(sales_rows),
            "headline": {"label": "Total value", "value": sales_total, "format": "sgd"},
            "origins": _origin_counts(sales_rows),
            "filter_field": "status",
            "kpis": [
                _kpi("Total orders", len(sales_rows)),
                _kpi("Order value", sales_total, "sgd"),
                _kpi(
                    "Backlog orders",
                    sales_backlog_count,
                    "number",
                    "attention" if sales_backlog_count else "",
                ),
                _kpi("Fulfilled (shipped/paid)", sales_fulfilled_count),
            ],
            "breakdown": {
                "title": "Orders by status",
                "format": "number",
                "items": [
                    {
                        "label": status,
                        "value": count,
                        "tone": "attention" if status == "backlog" else "",
                    }
                    for status, count in sorted(sales_status_counts.items())
                ],
            },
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
            "rows": sales_rows,
        },
        {
            "id": "purchase_orders",
            "label": "Purchase Orders",
            "category": "Transactions",
            "description": "Supplier replenishment orders flowing through Procure-to-Pay.",
            "row_count": len(po_rows),
            "headline": {"label": "PO value", "value": po_total, "format": "sgd"},
            "origins": _origin_counts(po_rows),
            "filter_field": "status",
            "kpis": [
                _kpi("Total POs", len(po_rows)),
                _kpi("PO value", po_total, "sgd"),
                _kpi("Ordered / open", po_status_counts.get("ordered", 0)),
                _kpi("Received", po_status_counts.get("received", 0)),
            ],
            "breakdown": {
                "title": "Purchase orders by status",
                "format": "number",
                "items": [
                    {"label": status, "value": count, "tone": ""}
                    for status, count in sorted(po_status_counts.items())
                ],
            },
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
            "rows": po_rows,
        },
        {
            "id": "inventory",
            "label": "Inventory Positions",
            "category": "Operations",
            "description": "Shared warehouse stock levels joined with item reorder thresholds.",
            "row_count": len(inventory_rows),
            "headline": {"label": "Stock value", "value": inv_total_val, "format": "sgd"},
            "origins": _origin_counts(inventory_rows),
            "filter_field": "stock_status",
            "kpis": [
                _kpi("SKU positions", len(inventory_rows)),
                _kpi("On-hand units", inv_total_units),
                _kpi("Value at std cost", inv_total_val, "sgd"),
                _kpi(
                    "Low / out of stock",
                    inv_low_count,
                    "number",
                    "critical" if inv_low_count else "",
                ),
            ],
            "breakdown": {
                "title": "On-hand quantity by SKU",
                "format": "number",
                "items": [
                    {
                        "label": str(r["sku"]),
                        "value": r["quantity"],
                        "tone": "critical"
                        if r["stock_status"] == "out_of_stock"
                        else ("attention" if r["stock_status"] == "low_stock" else ""),
                    }
                    for r in sorted(
                        inventory_rows, key=lambda x: _dec(x["quantity"]), reverse=True
                    )[:8]
                ],
            },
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
            "rows": inventory_rows,
        },
        {
            "id": "items",
            "label": "Item Catalog",
            "category": "Master Data",
            "description": "SKU master data with standard costs, list prices, and margins.",
            "row_count": len(items_rows),
            "headline": {"label": "Avg margin", "value": f"{avg_margin}%", "format": "text"},
            "origins": _origin_counts(items_rows),
            "filter_field": "data_origin",
            "kpis": [
                _kpi("Total SKUs", len(items_rows)),
                _kpi("Active SKUs", sum(1 for r in items_rows if r["active"])),
                _kpi("Avg margin %", f"{avg_margin}%", "text"),
                _kpi("Avg list price", avg_price, "sgd"),
            ],
            "breakdown": {
                "title": "List price by SKU (SGD)",
                "format": "sgd",
                "items": [
                    {"label": str(r["sku"]), "value": r["list_price"], "tone": ""}
                    for r in sorted(
                        items_rows, key=lambda x: _dec(x["list_price"]), reverse=True
                    )[:8]
                ],
            },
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
            "rows": items_rows,
        },
        {
            "id": "customers",
            "label": "Customers",
            "category": "Master Data",
            "description": "Customer directory joined with sales order totals and backlog counts.",
            "row_count": len(customer_rows),
            "headline": {"label": "Ordered", "value": cust_total_ordered, "format": "sgd"},
            "origins": _origin_counts(customer_rows),
            "filter_field": "data_origin",
            "kpis": [
                _kpi("Total customers", len(customer_rows)),
                _kpi("Active", sum(1 for r in customer_rows if r["active"])),
                _kpi("Total ordered", cust_total_ordered, "sgd"),
                _kpi(
                    "With backlog",
                    cust_with_backlog,
                    "number",
                    "attention" if cust_with_backlog else "",
                ),
            ],
            "breakdown": {
                "title": "Top customers by order value (SGD)",
                "format": "sgd",
                "items": [
                    {
                        "label": str(r["name"]),
                        "value": r["total_order_value"],
                        "tone": "attention" if int(r["backlog_orders"]) > 0 else "",
                    }
                    for r in customer_rows[:8]
                ],
            },
            "columns": [
                _col("customer_number", "Customer #"),
                _col("name", "Name"),
                _col("active", "Active", "boolean"),
                _col("order_count", "Orders", "number"),
                _col("total_order_value", "Order Value", "sgd"),
                _col("backlog_orders", "Backlog", "number"),
                _col("data_origin", "Origin", "status"),
            ],
            "rows": customer_rows,
        },
        {
            "id": "suppliers",
            "label": "Suppliers",
            "category": "Master Data",
            "description": "Vendor directory joined with Procure-to-Pay purchase totals.",
            "row_count": len(supplier_rows),
            "headline": {"label": "PO volume", "value": po_total, "format": "sgd"},
            "origins": _origin_counts(supplier_rows),
            "filter_field": "data_origin",
            "kpis": [
                _kpi("Total suppliers", len(supplier_rows)),
                _kpi("Active", sum(1 for r in supplier_rows if r["active"])),
                _kpi("Total PO value", po_total, "sgd"),
            ],
            "breakdown": {
                "title": "Purchase volume by supplier (SGD)",
                "format": "sgd",
                "items": [
                    {"label": str(r["name"]), "value": r["total_po_value"], "tone": ""}
                    for r in supplier_rows[:8]
                ],
            },
            "columns": [
                _col("supplier_number", "Supplier #"),
                _col("name", "Name"),
                _col("active", "Active", "boolean"),
                _col("po_count", "POs", "number"),
                _col("total_po_value", "PO Value", "sgd"),
                _col("data_origin", "Origin", "status"),
            ],
            "rows": supplier_rows,
        },
        {
            "id": "resources",
            "label": "Process Resources",
            "category": "Operations",
            "description": "Staffing & capacity constraints attached to YAML process activities.",
            "row_count": len(resource_rows),
            "headline": {
                "label": "Role types",
                "value": len(resource_capacities),
                "format": "number",
            },
            "origins": _origin_counts(resource_rows),
            "filter_field": "process_id",
            "kpis": [
                _kpi("Node assignments", len(resource_rows)),
                _kpi("Resource roles", len(resource_capacities)),
                _kpi(
                    "Peak pool units",
                    sum(resource_capacities.values(), Decimal("0")),
                ),
            ],
            "breakdown": {
                "title": "Configured capacity units by role",
                "format": "number",
                "items": [
                    {"label": role, "value": units, "tone": ""}
                    for role, units in sorted(resource_capacities.items())
                ],
            },
            "columns": [
                _col("process_id", "Process"),
                _col("node_id", "Activity Node"),
                _col("resource_type", "Resource Role"),
                _col("capacity_units", "Capacity Units", "number"),
                _col("effective_at", "Effective At", "date"),
                _col("data_origin", "Origin", "status"),
            ],
            "rows": resource_rows,
        },
        {
            "id": "opening_balances",
            "label": "Opening Balances",
            "category": "Finance",
            "description": "Starting general-ledger balances anchoring simulation accounting.",
            "row_count": len(balance_rows),
            "headline": {
                "label": "Cash",
                "value": balance_by_code.get("CASH", Decimal("0")),
                "format": "sgd",
            },
            "origins": _origin_counts(balance_rows),
            "filter_field": "data_origin",
            "kpis": [
                _kpi("Ledger accounts", len(balance_rows)),
                _kpi("Cash", balance_by_code.get("CASH", Decimal("0")), "sgd"),
                _kpi("Inventory ledger", balance_by_code.get("INVENTORY", Decimal("0")), "sgd"),
                _kpi(
                    "A/R vs A/P",
                    balance_by_code.get("ACCOUNTS_RECEIVABLE", Decimal("0"))
                    - balance_by_code.get("ACCOUNTS_PAYABLE", Decimal("0")),
                    "sgd",
                ),
            ],
            "breakdown": {
                "title": "Starting ledger balances (SGD)",
                "format": "sgd",
                "items": [
                    {
                        "label": str(r["account_code"]),
                        "value": r["amount"],
                        "tone": "attention" if str(r["account_code"]) == "ACCOUNTS_PAYABLE" else "",
                    }
                    for r in balance_rows
                ],
            },
            "columns": [
                _col("account_code", "Account Code"),
                _col("amount", "Balance", "sgd"),
                _col("currency", "Currency"),
                _col("business_timestamp", "As-of Timestamp", "date"),
                _col("data_origin", "Origin", "status"),
            ],
            "rows": balance_rows,
        },
    ]

    for tbl in tables:
        spec = CANONICAL_TABLE_SPECS[str(tbl["id"])]
        tbl["editable"] = True
        tbl["is_custom"] = False
        tbl["primary_key"] = spec["primary_key"]
        tbl["required_columns"] = spec["required_columns"]

    for custom in custom_tables or []:
        c_rows = [
            {**row, "row_key": str(row.get("_row_id", idx))}
            for idx, row in enumerate(custom["rows"], start=1)
        ]
        c_cols = list(custom["columns"])
        first_col = c_cols[0]["key"] if c_cols else "row_key"
        value_counts = Counter(str(r.get(first_col, "")) for r in c_rows[:200])
        tables.append(
            {
                "id": custom["table_id"],
                "label": custom["label"],
                "category": "Custom",
                "description": custom["description"],
                "row_count": len(c_rows),
                "editable": True,
                "is_custom": True,
                "primary_key": "_row_id",
                "required_columns": [c["key"] for c in c_cols],
                "headline": {"label": "Columns", "value": len(c_cols), "format": "number"},
                "origins": {"custom": len(c_rows)},
                "filter_field": None,
                "kpis": [
                    _kpi("Rows", len(c_rows)),
                    _kpi("Columns", len(c_cols)),
                    _kpi("Kind", "Custom BI", "text"),
                ],
                "breakdown": {
                    "title": f"Top values in {first_col}",
                    "format": "number",
                    "items": [
                        {"label": label or "(empty)", "value": count, "tone": ""}
                        for label, count in value_counts.most_common(8)
                    ],
                },
                "columns": c_cols,
                "rows": c_rows,
            }
        )

    return cast(
        dict[str, Any],
        canonical_data(
            {
                "schema_version": "data-tables-v1",
                "snapshot_id": snapshot.manifest.snapshot_id,
                "snapshot_hash": snapshot.manifest.content_hash,
                "company_id": snapshot.manifest.company_id,
                "as_of_time": snapshot.manifest.as_of_time,
                "dataset_name": source_manifest.get("dataset", "Loaded Dataset"),
                "total_rows": sum(int(t["row_count"]) for t in tables),
                "tables": tables,
                "node_objects": dict(sorted(node_objects.items())),
                "resource_capacities": dict(sorted(resource_capacities.items())),
            }
        ),
    )
