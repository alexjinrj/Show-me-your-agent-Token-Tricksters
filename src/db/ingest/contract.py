"""The import contract: which 8 CSV files make one dataset and what each must contain.

One import = all 8 files together (``DATASET_FILE_ORDER``), validated before anything is
written, so every snapshot comes from one consistent set of files.
``csv_validation`` checks rows against ``SOURCE_TYPES``; the Data & BI page shows
``TABLE_SPECS`` and offers ``csv_template`` downloads.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from typing import Any

from domain.process.order_status import PURCHASE_STATUS_TO_NODE, SALES_STATUS_TO_NODE

# Import order: master data first, so orders and stock can reference items/parties.
DATASET_FILE_ORDER = (
    "customers",
    "suppliers",
    "items",
    "inventory",
    "sales_orders",
    "purchase_orders",
    "resources",
    "opening_balances",
)

TABLE_SPECS: dict[str, dict[str, Any]] = {
    "sales_orders": {
        "id": "sales_orders",
        "label": "Sales Orders",
        "category": "Transactions",
        "primary_key": "order_number",
        "required_columns": [
            "order_number",
            "customer_number",
            "sku",
            "quantity",
            "unit_price",
            "order_date",
            "due_date",
            "status",
            "priority",
        ],
        "optional_columns": ["data_origin", "source_record_id"],
        "description": "Customer orders flowing through the Order-to-Cash YAML process.",
        "example_row": {
            "order_number": "SO-2026-101",
            "customer_number": "CUST-001",
            "sku": "KB-M87",
            "quantity": "5",
            "unit_price": "89.00",
            "order_date": "2026-09-10T10:00:00+08:00",
            "due_date": "2026-09-15T18:00:00+08:00",
            "status": "open",
            "priority": "1",
            "data_origin": "source",
            "source_record_id": "so-tpl-1",
        },
    },
    "purchase_orders": {
        "id": "purchase_orders",
        "label": "Purchase Orders",
        "category": "Transactions",
        "primary_key": "order_number",
        "required_columns": [
            "order_number",
            "supplier_number",
            "sku",
            "quantity",
            "unit_cost",
            "order_date",
            "due_date",
            "status",
            "priority",
        ],
        "optional_columns": ["data_origin", "source_record_id"],
        "description": "Supplier replenishment orders flowing through Procure-to-Pay.",
        "example_row": {
            "order_number": "PO-2026-101",
            "supplier_number": "SUPP-KEY01",
            "sku": "HP-ANC",
            "quantity": "20",
            "unit_cost": "68.00",
            "order_date": "2026-09-10T09:00:00+08:00",
            "due_date": "2026-09-20T18:00:00+08:00",
            "status": "ordered",
            "priority": "1",
            "data_origin": "source",
            "source_record_id": "po-tpl-1",
        },
    },
    "inventory": {
        "id": "inventory",
        "label": "Inventory Positions",
        "category": "Operations",
        "primary_key": "sku|warehouse",
        "required_columns": ["sku", "warehouse", "quantity"],
        "optional_columns": ["business_timestamp", "data_origin", "source_record_id"],
        "description": "Shared warehouse stock gates checked by Order-to-Cash & Procure-to-Pay.",
        "example_row": {
            "sku": "KB-M87",
            "warehouse": "SG-WH-01",
            "quantity": "50",
            "business_timestamp": "2026-09-12T23:59:00+08:00",
            "data_origin": "source",
            "source_record_id": "inv-tpl-1",
        },
    },
    "items": {
        "id": "items",
        "label": "Item Catalog",
        "category": "Master Data",
        "primary_key": "sku",
        "required_columns": [
            "sku",
            "name",
            "standard_cost",
            "list_price",
            "reorder_point",
            "active",
        ],
        "optional_columns": ["business_timestamp", "data_origin", "source_record_id"],
        "description": "SKU master records with standard cost, list price, and reorder threshold.",
        "example_row": {
            "sku": "SKU-DEMO-01",
            "name": "Demo Mechanical Keyboard",
            "standard_cost": "45.00",
            "list_price": "89.00",
            "reorder_point": "10",
            "active": "true",
            "business_timestamp": "2026-09-12T23:59:00+08:00",
            "data_origin": "source",
            "source_record_id": "item-tpl-1",
        },
    },
    "customers": {
        "id": "customers",
        "label": "Customers",
        "category": "Master Data",
        "primary_key": "customer_number",
        "required_columns": ["customer_number", "name", "active"],
        "optional_columns": ["business_timestamp", "data_origin", "source_record_id"],
        "description": "Customer directory linked to Sales Orders and CRM.",
        "example_row": {
            "customer_number": "CUST-101",
            "name": "Acme Robotics Pte Ltd",
            "active": "true",
            "business_timestamp": "2026-09-12T23:59:00+08:00",
            "data_origin": "source",
            "source_record_id": "cust-tpl-1",
        },
    },
    "suppliers": {
        "id": "suppliers",
        "label": "Suppliers",
        "category": "Master Data",
        "primary_key": "supplier_number",
        "required_columns": ["supplier_number", "name", "active"],
        "optional_columns": ["business_timestamp", "data_origin", "source_record_id"],
        "description": "Vendor directory linked to Purchase Orders.",
        "example_row": {
            "supplier_number": "SUPP-101",
            "name": "Apex Components Ltd",
            "active": "true",
            "business_timestamp": "2026-09-12T23:59:00+08:00",
            "data_origin": "source",
            "source_record_id": "supp-tpl-1",
        },
    },
    "resources": {
        "id": "resources",
        "label": "Process Resources",
        "category": "Operations",
        "primary_key": "resource_type|node_id",
        "required_columns": [
            "resource_type",
            "process_id",
            "node_id",
            "capacity_units",
            "effective_at",
        ],
        "optional_columns": ["data_origin", "source_record_id"],
        "description": "Staffing & capacity constraints attached to YAML process activities.",
        "example_row": {
            "resource_type": "warehouse_staff",
            "process_id": "order_to_cash",
            "node_id": "pick_and_pack",
            "capacity_units": "3",
            "effective_at": "2026-09-12T23:59:00+08:00",
            "data_origin": "source",
            "source_record_id": "res-tpl-1",
        },
    },
    "opening_balances": {
        "id": "opening_balances",
        "label": "Opening Balances",
        "category": "Finance",
        "primary_key": "account_code",
        "required_columns": ["account_code", "amount", "currency"],
        "optional_columns": ["business_timestamp", "data_origin", "source_record_id"],
        "description": "Starting ledger accounts (SGD) anchoring simulation accounting.",
        "example_row": {
            "account_code": "CASH",
            "amount": "50000.00",
            "currency": "SGD",
            "business_timestamp": "2026-09-12T23:59:00+08:00",
            "data_origin": "source",
            "source_record_id": "bal-tpl-1",
        },
    },
}


SOURCE_TYPES: dict[str, tuple[str, ...]] = {
    table_id: (*spec["required_columns"], *spec["optional_columns"])
    for table_id, spec in TABLE_SPECS.items()
}
"""Every accepted column per file, in template order."""


def schemas() -> dict[str, Any]:
    return {
        "schema_version": "data-schemas-v2",
        "dataset_files": list(DATASET_FILE_ORDER),
        "canonical_tables": [TABLE_SPECS[table_id] for table_id in DATASET_FILE_ORDER],
        "sales_statuses": list(SALES_STATUS_TO_NODE),
        "purchase_statuses": list(PURCHASE_STATUS_TO_NODE),
    }


def csv_template(table_id: str) -> str:
    spec = TABLE_SPECS.get(table_id)
    if spec is None:
        raise ValueError(f"no template for table {table_id!r}")
    columns = list(SOURCE_TYPES[table_id])
    now_iso = datetime.now(UTC).isoformat()
    row = dict(spec["example_row"])
    for ts_key in ("business_timestamp", "effective_at", "order_date", "due_date"):
        if ts_key in row:
            row[ts_key] = now_iso
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns)
    writer.writeheader()
    writer.writerow({col: row.get(col, "") for col in columns})
    return buf.getvalue()
