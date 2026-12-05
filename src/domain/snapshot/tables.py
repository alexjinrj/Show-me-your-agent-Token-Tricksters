"""Flatten an immutable DataSnapshot into the 8 canonical business tables.

This is the single place that knows how snapshot records map to table rows. The Data & BI
page, the dashboard, and the AI query tool all read rows from here, so they always agree.
Values stay as ``Decimal``/``bool``/``str``; callers serialize with ``canonical_data``.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any, Literal, get_args

from domain.serialization import to_decimal
from domain.snapshot.models import DataSnapshot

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
TABLE_NAMES: tuple[TableName, ...] = get_args(TableName)

Row = dict[str, Any]


def records_of(snapshot: DataSnapshot, record_type: str) -> list[dict[str, Any]]:
    """Return the data dicts of one record type (orders are keyed by their object_type)."""

    if record_type in {"sales_order", "purchase_order"}:
        return [
            rec.data
            for rec in snapshot.records
            if rec.record_type == "business_object" and rec.data.get("object_type") == record_type
        ]
    return [rec.data for rec in snapshot.records if rec.record_type == record_type]


def _details(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get("details")
    return raw if isinstance(raw, dict) else {}


def _origin(data: dict[str, Any]) -> str:
    return str(data.get("data_origin", "unknown"))


def _order_row(data: dict[str, Any], *, is_sales: bool) -> Row:
    details = _details(data)
    row: Row = {
        "order_number": str(data["object_number"]),
        "sku": str(details.get("sku", "")),
        "quantity": to_decimal(data.get("quantity")),
        "amount": to_decimal(data.get("amount")),
        "status": str(data.get("status", "")),
        "process_id": str(data.get("process_id", "")),
        "current_node_id": str(data.get("current_node_id", "")),
        "priority": int(data.get("priority", 0)),
        "order_date": str(details.get("order_date", data.get("business_timestamp", ""))),
        "due_date": str(details.get("due_date", "")),
        "data_origin": _origin(data),
    }
    if is_sales:
        row["customer_number"] = str(details.get("customer_number", ""))
        row["unit_price"] = to_decimal(details.get("unit_price"))
    else:
        row["supplier_number"] = str(details.get("supplier_number", ""))
        row["unit_cost"] = to_decimal(details.get("unit_cost"))
    return row


def _item_row(data: dict[str, Any]) -> Row:
    cost = to_decimal(data.get("standard_cost"))
    price = to_decimal(data.get("list_price"))
    margin = price - cost
    margin_pct = (margin / price * Decimal("100")) if price > 0 else Decimal("0")
    return {
        "sku": str(data["sku"]),
        "name": str(data["name"]),
        "standard_cost": cost,
        "list_price": price,
        "unit_margin": margin,
        "margin_pct": margin_pct.quantize(Decimal("0.1")),
        "reorder_point": to_decimal(data.get("reorder_point")),
        "active": bool(data.get("active", True)),
        "data_origin": _origin(data),
    }


def _stock_status(quantity: Decimal, reorder_point: Decimal) -> str:
    if quantity <= 0:
        return "out_of_stock"
    if quantity <= reorder_point:
        return "low_stock"
    return "healthy"


def _inventory_row(data: dict[str, Any], item: dict[str, Any]) -> Row:
    sku = str(item.get("sku", data.get("item_id", "")))
    quantity = to_decimal(data.get("quantity"))
    reorder_point = to_decimal(item.get("reorder_point"))
    standard_cost = to_decimal(item.get("standard_cost"))
    return {
        "sku": sku,
        "item_name": str(item.get("name", sku)),
        "warehouse": str(data.get("warehouse", "")),
        "quantity": quantity,
        "reorder_point": reorder_point,
        "standard_cost": standard_cost,
        "stock_value": (quantity * standard_cost).quantize(Decimal("0.01")),
        "stock_status": _stock_status(quantity, reorder_point),
        "data_origin": _origin(data),
    }


def build_tables(snapshot: DataSnapshot) -> dict[TableName, list[Row]]:
    """Return every canonical table's rows, sorted deterministically."""

    sales = [_order_row(d, is_sales=True) for d in records_of(snapshot, "sales_order")]
    purchases = [_order_row(d, is_sales=False) for d in records_of(snapshot, "purchase_order")]
    item_data = records_of(snapshot, "item")
    items_by_id = {str(d["id"]): d for d in item_data}

    # Customer / supplier rows are joined with their order totals.
    sales_by_customer: dict[str, Row] = defaultdict(
        lambda: {"order_count": 0, "total_order_value": Decimal("0"), "backlog_orders": 0}
    )
    for row in sales:
        agg = sales_by_customer[row["customer_number"]]
        agg["order_count"] += 1
        agg["total_order_value"] += row["amount"]
        agg["backlog_orders"] += int(row["status"] == "backlog")
    po_by_supplier: dict[str, Row] = defaultdict(
        lambda: {"po_count": 0, "total_po_value": Decimal("0")}
    )
    for row in purchases:
        agg = po_by_supplier[row["supplier_number"]]
        agg["po_count"] += 1
        agg["total_po_value"] += row["amount"]

    customers = [
        {
            "customer_number": str(d["customer_number"]),
            "name": str(d["name"]),
            "active": bool(d.get("active", True)),
            **sales_by_customer[str(d["customer_number"])],
            "data_origin": _origin(d),
        }
        for d in records_of(snapshot, "customer")
    ]
    suppliers = [
        {
            "supplier_number": str(d["supplier_number"]),
            "name": str(d["name"]),
            "active": bool(d.get("active", True)),
            **po_by_supplier[str(d["supplier_number"])],
            "data_origin": _origin(d),
        }
        for d in records_of(snapshot, "supplier")
    ]
    resources = [
        {
            "process_id": str(d.get("process_id", "")),
            "node_id": str(d.get("node_id", "")),
            "resource_type": str(d.get("resource_type", "")),
            "capacity_units": to_decimal(d.get("capacity_units")),
            "effective_at": str(d.get("effective_at", "")),
            "data_origin": _origin(d),
        }
        for d in records_of(snapshot, "resource")
    ]
    balances = [
        {
            "account_code": str(d["account_code"]),
            "amount": to_decimal(d.get("amount")),
            "currency": str(d.get("currency", "SGD")),
            "business_timestamp": str(d.get("business_timestamp", "")),
            "data_origin": _origin(d),
        }
        for d in records_of(snapshot, "balance")
    ]
    inventory = [
        _inventory_row(d, items_by_id.get(str(d.get("item_id", "")), {}))
        for d in records_of(snapshot, "inventory")
    ]

    return {
        "sales_orders": sorted(sales, key=lambda r: r["order_number"]),
        "purchase_orders": sorted(purchases, key=lambda r: r["order_number"]),
        "inventory": sorted(inventory, key=lambda r: (r["sku"], r["warehouse"])),
        "items": sorted((_item_row(d) for d in item_data), key=lambda r: r["sku"]),
        "customers": sorted(
            customers, key=lambda r: (-r["total_order_value"], r["customer_number"])
        ),
        "suppliers": sorted(suppliers, key=lambda r: (-r["total_po_value"], r["supplier_number"])),
        "resources": sorted(resources, key=lambda r: (r["process_id"], r["node_id"])),
        "opening_balances": sorted(balances, key=lambda r: r["account_code"]),
    }
