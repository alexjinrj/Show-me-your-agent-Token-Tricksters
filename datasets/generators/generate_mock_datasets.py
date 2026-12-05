#!/usr/bin/env python3
"""Generate small, human-readable mock test datasets for SME Business State Coordinator.

This script creates two small test datasets under datasets/:
1. synthetic_sme/  - Digital hardware SME (6 customers, 3 suppliers, 6 SKUs, 12 sales orders).
2. northwind_mini/ - A mini extract inspired by Microsoft Northwind Traders (Chai, Chang, etc.).

Both datasets conform 100% to the system's CSV schemas (adventureworks-v1.yaml)
and validation rules in ingest/csv_ingestion.py.
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = ROOT.parent

SOURCE_TYPES: dict[str, tuple[str, ...]] = {
    "customers": (
        "customer_number",
        "name",
        "active",
        "business_timestamp",
        "data_origin",
        "source_record_id",
    ),
    "suppliers": (
        "supplier_number",
        "name",
        "active",
        "business_timestamp",
        "data_origin",
        "source_record_id",
    ),
    "items": (
        "sku",
        "name",
        "standard_cost",
        "list_price",
        "reorder_point",
        "active",
        "business_timestamp",
        "data_origin",
        "source_record_id",
    ),
    "inventory": (
        "sku",
        "warehouse",
        "quantity",
        "business_timestamp",
        "data_origin",
        "source_record_id",
    ),
    "sales_orders": (
        "order_number",
        "customer_number",
        "sku",
        "quantity",
        "unit_price",
        "order_date",
        "due_date",
        "status",
        "priority",
        "data_origin",
        "source_record_id",
    ),
    "purchase_orders": (
        "order_number",
        "supplier_number",
        "sku",
        "quantity",
        "unit_cost",
        "order_date",
        "due_date",
        "status",
        "priority",
        "data_origin",
        "source_record_id",
    ),
    "resources": (
        "resource_type",
        "process_id",
        "node_id",
        "capacity_units",
        "effective_at",
        "data_origin",
        "source_record_id",
    ),
    "opening_balances": (
        "account_code",
        "amount",
        "currency",
        "business_timestamp",
        "data_origin",
        "source_record_id",
    ),
}

TARGET_AS_OF = "2026-09-12T23:59:00+08:00"
ORDER = (
    "customers",
    "suppliers",
    "items",
    "inventory",
    "sales_orders",
    "purchase_orders",
    "resources",
    "opening_balances",
)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_csv(directory: Path, name: str, rows: list[dict[str, Any]]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    file_path = directory / f"{name}.csv"
    fields = list(SOURCE_TYPES[name])
    with file_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_manifest(directory: Path, dataset_name: str, description: str, company: str) -> None:
    row_counts = {}
    hashes = {}
    for name in ORDER:
        file_path = directory / f"{name}.csv"
        with file_path.open(newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            next(reader, None)  # header
            row_counts[name] = sum(1 for _ in reader)
        hashes[name] = file_sha256(file_path)

    manifest = {
        "dataset": dataset_name,
        "description": description,
        "license": "MIT",
        "row_counts": row_counts,
        "source_file_sha256": hashes,
        "transform": {
            "target_as_of": TARGET_AS_OF,
            "target_company": company,
            "target_currency": "SGD",
            "target_timezone": "Asia/Singapore (+08:00)",
        },
    }
    manifest_path = directory / "SOURCE_MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def generate_synthetic_sme(output_dir: Path) -> None:
    """Generate modern office & digital hardware distributor test data."""
    customers = [
        {
            "customer_number": "CUST-001",
            "name": "TechNova Solutions Pte Ltd",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "cust:001",
        },
        {
            "customer_number": "CUST-002",
            "name": "Apex Creative Media",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "cust:002",
        },
        {
            "customer_number": "CUST-003",
            "name": "Urban Coworking Hub",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "cust:003",
        },
        {
            "customer_number": "CUST-004",
            "name": "Beacon FinTech Labs",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "cust:004",
        },
        {
            "customer_number": "CUST-005",
            "name": "Horizon Digital Agency",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "cust:005",
        },
        {
            "customer_number": "CUST-006",
            "name": "Starlight Consulting SG",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "cust:006",
        },
    ]

    suppliers = [
        {
            "supplier_number": "SUPP-KEY01",
            "name": "KeyCraft Peripherals Asia",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "supp:001",
        },
        {
            "supplier_number": "SUPP-ERGO02",
            "name": "ErgoMotion Singapore",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "supp:002",
        },
        {
            "supplier_number": "SUPP-DISP03",
            "name": "VisionDisplays Regional",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "supp:003",
        },
    ]

    items = [
        {
            "sku": "KB-M87",
            "name": "Mechanical Keyboard TKL (Brown Switch)",
            "standard_cost": "45.0000",
            "list_price": "89.0000",
            "reorder_point": "15",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "item:001",
        },
        {
            "sku": "MO-W10",
            "name": "Ergonomic Wireless Mouse",
            "standard_cost": "18.5000",
            "list_price": "39.9000",
            "reorder_point": "20",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "item:002",
        },
        {
            "sku": "HP-ANC",
            "name": "Active Noise Cancelling Headset",
            "standard_cost": "68.0000",
            "list_price": "149.0000",
            "reorder_point": "10",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "item:003",
        },
        {
            "sku": "CH-E01",
            "name": "Ergonomic Mesh Task Chair",
            "standard_cost": "140.0000",
            "list_price": "299.0000",
            "reorder_point": "5",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "item:004",
        },
        {
            "sku": "MN-4K27",
            "name": "27-inch 4K IPS Monitor",
            "standard_cost": "210.0000",
            "list_price": "429.0000",
            "reorder_point": "8",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "item:005",
        },
        {
            "sku": "USBC-HUB",
            "name": "8-in-1 Aluminum USB-C Hub",
            "standard_cost": "15.0000",
            "list_price": "34.5000",
            "reorder_point": "25",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "item:006",
        },
    ]

    inventory = [
        # Note: HP-ANC and CH-E01 have intentionally low stock to demonstrate backlog/stockout
        {
            "sku": "KB-M87",
            "warehouse": "SG-WH-01",
            "quantity": "40",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "inv:001",
        },
        {
            "sku": "MO-W10",
            "warehouse": "SG-WH-01",
            "quantity": "65",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "inv:002",
        },
        {
            "sku": "HP-ANC",
            "warehouse": "SG-WH-01",
            "quantity": "2",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "inv:003",
        },
        {
            "sku": "CH-E01",
            "warehouse": "SG-WH-01",
            "quantity": "1",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "inv:004",
        },
        {
            "sku": "MN-4K27",
            "warehouse": "SG-WH-01",
            "quantity": "18",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "inv:005",
        },
        {
            "sku": "USBC-HUB",
            "warehouse": "SG-WH-01",
            "quantity": "90",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "inv:006",
        },
    ]

    sales_orders = [
        # Normal shipped/paid orders
        {
            "order_number": "SO-2026-001",
            "customer_number": "CUST-001",
            "sku": "KB-M87",
            "quantity": "5",
            "unit_price": "89.0000",
            "order_date": "2026-08-20T10:00:00+08:00",
            "due_date": "2026-08-25T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:001",
        },
        {
            "order_number": "SO-2026-002",
            "customer_number": "CUST-002",
            "sku": "MO-W10",
            "quantity": "10",
            "unit_price": "39.9000",
            "order_date": "2026-08-22T14:30:00+08:00",
            "due_date": "2026-08-27T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:002",
        },
        {
            "order_number": "SO-2026-003",
            "customer_number": "CUST-003",
            "sku": "USBC-HUB",
            "quantity": "15",
            "unit_price": "34.5000",
            "order_date": "2026-08-25T09:15:00+08:00",
            "due_date": "2026-08-30T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:003",
        },
        {
            "order_number": "SO-2026-004",
            "customer_number": "CUST-004",
            "sku": "MN-4K27",
            "quantity": "4",
            "unit_price": "429.0000",
            "order_date": "2026-08-28T11:00:00+08:00",
            "due_date": "2026-09-02T18:00:00+08:00",
            "status": "paid",
            "priority": "1",
            "data_origin": "synthetic",
            "source_record_id": "so:004",
        },
        {
            "order_number": "SO-2026-005",
            "customer_number": "CUST-005",
            "sku": "KB-M87",
            "quantity": "8",
            "unit_price": "89.0000",
            "order_date": "2026-09-01T15:00:00+08:00",
            "due_date": "2026-09-06T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:005",
        },
        {
            "order_number": "SO-2026-006",
            "customer_number": "CUST-006",
            "sku": "MO-W10",
            "quantity": "6",
            "unit_price": "39.9000",
            "order_date": "2026-09-03T16:20:00+08:00",
            "due_date": "2026-09-08T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:006",
        },
        {
            "order_number": "SO-2026-007",
            "customer_number": "CUST-001",
            "sku": "USBC-HUB",
            "quantity": "20",
            "unit_price": "34.5000",
            "order_date": "2026-09-05T10:45:00+08:00",
            "due_date": "2026-09-10T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:007",
        },
        {
            "order_number": "SO-2026-008",
            "customer_number": "CUST-002",
            "sku": "MN-4K27",
            "quantity": "2",
            "unit_price": "429.0000",
            "order_date": "2026-09-07T13:00:00+08:00",
            "due_date": "2026-09-12T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:008",
        },
        {
            "order_number": "SO-2026-009",
            "customer_number": "CUST-003",
            "sku": "KB-M87",
            "quantity": "4",
            "unit_price": "89.0000",
            "order_date": "2026-09-08T14:10:00+08:00",
            "due_date": "2026-09-13T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:009",
        },
        {
            "order_number": "SO-2026-010",
            "customer_number": "CUST-004",
            "sku": "MO-W10",
            "quantity": "12",
            "unit_price": "39.9000",
            "order_date": "2026-09-09T09:30:00+08:00",
            "due_date": "2026-09-14T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "so:010",
        },
        # Backlog stockout orders (demonstrating customer exception & CRM triage)
        {
            "order_number": "SO-2026-011",
            "customer_number": "CUST-005",
            "sku": "HP-ANC",
            "quantity": "10",
            "unit_price": "149.0000",
            "order_date": "2026-09-10T11:00:00+08:00",
            "due_date": "2026-09-15T18:00:00+08:00",
            "status": "backlog",
            "priority": "2",
            "data_origin": "synthetic",
            "source_record_id": "so:011",
        },
        {
            "order_number": "SO-2026-012",
            "customer_number": "CUST-006",
            "sku": "CH-E01",
            "quantity": "6",
            "unit_price": "299.0000",
            "order_date": "2026-09-11T16:00:00+08:00",
            "due_date": "2026-09-16T18:00:00+08:00",
            "status": "backlog",
            "priority": "1",
            "data_origin": "synthetic",
            "source_record_id": "so:012",
        },
    ]

    purchase_orders = [
        {
            "order_number": "PO-2026-001",
            "supplier_number": "SUPP-KEY01",
            "sku": "KB-M87",
            "quantity": "50",
            "unit_cost": "45.0000",
            "order_date": "2026-08-01T09:00:00+08:00",
            "due_date": "2026-08-15T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "po:001",
        },
        {
            "order_number": "PO-2026-002",
            "supplier_number": "SUPP-KEY01",
            "sku": "MO-W10",
            "quantity": "80",
            "unit_cost": "18.5000",
            "order_date": "2026-08-05T09:00:00+08:00",
            "due_date": "2026-08-19T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "po:002",
        },
        {
            "order_number": "PO-2026-003",
            "supplier_number": "SUPP-DISP03",
            "sku": "MN-4K27",
            "quantity": "25",
            "unit_cost": "210.0000",
            "order_date": "2026-08-10T09:00:00+08:00",
            "due_date": "2026-08-25T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "po:003",
        },
        {
            "order_number": "PO-2026-004",
            "supplier_number": "SUPP-KEY01",
            "sku": "USBC-HUB",
            "quantity": "100",
            "unit_cost": "15.0000",
            "order_date": "2026-08-15T09:00:00+08:00",
            "due_date": "2026-08-30T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "synthetic",
            "source_record_id": "po:004",
        },
        {
            "order_number": "PO-2026-005",
            "supplier_number": "SUPP-KEY01",
            "sku": "HP-ANC",
            "quantity": "30",
            "unit_cost": "68.0000",
            "order_date": "2026-09-08T09:00:00+08:00",
            "due_date": "2026-09-22T18:00:00+08:00",
            "status": "received",
            "priority": "1",
            "data_origin": "synthetic",
            "source_record_id": "po:005",
        },
        {
            "order_number": "PO-2026-006",
            "supplier_number": "SUPP-ERGO02",
            "sku": "CH-E01",
            "quantity": "15",
            "unit_cost": "140.0000",
            "order_date": "2026-09-09T09:00:00+08:00",
            "due_date": "2026-09-25T18:00:00+08:00",
            "status": "received",
            "priority": "1",
            "data_origin": "synthetic",
            "source_record_id": "po:006",
        },
    ]

    resources = [
        {
            "resource_type": "sales_staff",
            "process_id": "order_to_cash",
            "node_id": "review_credit",
            "capacity_units": "2",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "res:001",
        },
        {
            "resource_type": "warehouse_staff",
            "process_id": "order_to_cash",
            "node_id": "pick_and_pack",
            "capacity_units": "3",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "res:002",
        },
        {
            "resource_type": "finance_staff",
            "process_id": "order_to_cash",
            "node_id": "record_customer_invoice",
            "capacity_units": "1",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "res:003",
        },
        {
            "resource_type": "purchasing_staff",
            "process_id": "procure_to_pay",
            "node_id": "place_purchase_order",
            "capacity_units": "1",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "res:004",
        },
        {
            "resource_type": "warehouse_staff",
            "process_id": "procure_to_pay",
            "node_id": "receive_goods",
            "capacity_units": "2",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "res:005",
        },
        {
            "resource_type": "finance_staff",
            "process_id": "procure_to_pay",
            "node_id": "record_supplier_invoice",
            "capacity_units": "1",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "res:006",
        },
    ]

    opening_balances = [
        {
            "account_code": "CASH",
            "amount": "65000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "bal:001",
        },
        {
            "account_code": "ACCOUNTS_RECEIVABLE",
            "amount": "28500.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "bal:002",
        },
        {
            "account_code": "ACCOUNTS_PAYABLE",
            "amount": "19200.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "bal:003",
        },
        {
            "account_code": "REVENUE",
            "amount": "180000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "bal:004",
        },
        {
            "account_code": "COST_OF_GOODS_SOLD",
            "amount": "92000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "bal:005",
        },
        {
            "account_code": "INVENTORY",
            "amount": "34500.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "bal:006",
        },
    ]

    write_csv(output_dir, "customers", customers)
    write_csv(output_dir, "suppliers", suppliers)
    write_csv(output_dir, "items", items)
    write_csv(output_dir, "inventory", inventory)
    write_csv(output_dir, "sales_orders", sales_orders)
    write_csv(output_dir, "purchase_orders", purchase_orders)
    write_csv(output_dir, "resources", resources)
    write_csv(output_dir, "opening_balances", opening_balances)

    write_manifest(
        output_dir,
        dataset_name="SME Digital Hardware Distributor (Synthetic Mock)",
        description=(
            "A lightweight, readable 6-customer / 6-SKU test dataset "
            "with intentional backlog orders."
        ),
        company="SG-TECH-001",
    )


def generate_northwind_mini(output_dir: Path) -> None:
    """Generate mini test dataset inspired by Microsoft Northwind sample database."""
    customers = [
        {
            "customer_number": "NW-ALFKI",
            "name": "Alfreds Futterkiste",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "ALFKI",
        },
        {
            "customer_number": "NW-BONAP",
            "name": "Bon app'",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "BONAP",
        },
        {
            "customer_number": "NW-QUICK",
            "name": "QUICK-Stop",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "QUICK",
        },
        {
            "customer_number": "NW-FRANK",
            "name": "Frankenversand",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "FRANK",
        },
        {
            "customer_number": "NW-RATTC",
            "name": "Rattlesnake Canyon Grocery",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "RATTC",
        },
    ]

    suppliers = [
        {
            "supplier_number": "NW-EXOTIC",
            "name": "Exotic Liquids",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "1",
        },
        {
            "supplier_number": "NW-TOKYO",
            "name": "Tokyo Traders",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "4",
        },
        {
            "supplier_number": "NW-CAJUN",
            "name": "New Orleans Cajun Delights",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "2",
        },
    ]

    items = [
        {
            "sku": "NW-CHAI",
            "name": "Dharamsala Chai Tea (Box of 10)",
            "standard_cost": "9.5000",
            "list_price": "18.0000",
            "reorder_point": "10",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "1",
        },
        {
            "sku": "NW-CHANG",
            "name": "Tibetan Chang Barley Beer",
            "standard_cost": "11.2000",
            "list_price": "19.0000",
            "reorder_point": "15",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "2",
        },
        {
            "sku": "NW-ANISEED",
            "name": "Aniseed Syrup (500 ml)",
            "standard_cost": "6.0000",
            "list_price": "10.0000",
            "reorder_point": "5",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "3",
        },
        {
            "sku": "NW-GUMBO",
            "name": "Chef Anton's Gumbo Mix",
            "standard_cost": "12.5000",
            "list_price": "21.3500",
            "reorder_point": "8",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "5",
        },
        {
            "sku": "NW-IKURA",
            "name": "Tokyo Ikura Salmon Caviar",
            "standard_cost": "21.0000",
            "list_price": "31.0000",
            "reorder_point": "5",
            "active": "true",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "10",
        },
    ]

    inventory = [
        {
            "sku": "NW-CHAI",
            "warehouse": "SG-WH-01",
            "quantity": "39",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "inv:nw:1",
        },
        {
            "sku": "NW-CHANG",
            "warehouse": "SG-WH-01",
            "quantity": "17",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "inv:nw:2",
        },
        {
            "sku": "NW-ANISEED",
            "warehouse": "SG-WH-01",
            "quantity": "13",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "inv:nw:3",
        },
        {
            "sku": "NW-GUMBO",
            "warehouse": "SG-WH-01",
            "quantity": "1",  # Intentionally low
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "inv:nw:5",
        },
        {
            "sku": "NW-IKURA",
            "warehouse": "SG-WH-01",
            "quantity": "31",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "derived",
            "source_record_id": "inv:nw:10",
        },
    ]

    sales_orders = [
        {
            "order_number": "NW-10248",
            "customer_number": "NW-ALFKI",
            "sku": "NW-CHAI",
            "quantity": "12",
            "unit_price": "18.0000",
            "order_date": "2026-08-15T09:00:00+08:00",
            "due_date": "2026-08-20T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10248:1",
        },
        {
            "order_number": "NW-10249",
            "customer_number": "NW-BONAP",
            "sku": "NW-CHANG",
            "quantity": "10",
            "unit_price": "19.0000",
            "order_date": "2026-08-18T10:30:00+08:00",
            "due_date": "2026-08-23T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10249:2",
        },
        {
            "order_number": "NW-10250",
            "customer_number": "NW-QUICK",
            "sku": "NW-ANISEED",
            "quantity": "5",
            "unit_price": "10.0000",
            "order_date": "2026-08-22T11:00:00+08:00",
            "due_date": "2026-08-27T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10250:3",
        },
        {
            "order_number": "NW-10251",
            "customer_number": "NW-FRANK",
            "sku": "NW-IKURA",
            "quantity": "6",
            "unit_price": "31.0000",
            "order_date": "2026-08-26T14:15:00+08:00",
            "due_date": "2026-08-31T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10251:10",
        },
        {
            "order_number": "NW-10252",
            "customer_number": "NW-RATTC",
            "sku": "NW-CHAI",
            "quantity": "8",
            "unit_price": "18.0000",
            "order_date": "2026-09-01T15:00:00+08:00",
            "due_date": "2026-09-06T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10252:1",
        },
        {
            "order_number": "NW-10253",
            "customer_number": "NW-ALFKI",
            "sku": "NW-CHANG",
            "quantity": "5",
            "unit_price": "19.0000",
            "order_date": "2026-09-03T16:00:00+08:00",
            "due_date": "2026-09-08T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10253:2",
        },
        {
            "order_number": "NW-10254",
            "customer_number": "NW-BONAP",
            "sku": "NW-IKURA",
            "quantity": "4",
            "unit_price": "31.0000",
            "order_date": "2026-09-05T09:40:00+08:00",
            "due_date": "2026-09-10T18:00:00+08:00",
            "status": "shipped",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10254:10",
        },
        {
            "order_number": "NW-10255",
            "customer_number": "NW-QUICK",
            "sku": "NW-CHAI",
            "quantity": "10",
            "unit_price": "18.0000",
            "order_date": "2026-09-08T11:20:00+08:00",
            "due_date": "2026-09-13T18:00:00+08:00",
            "status": "paid",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "10255:1",
        },
        # Backlog order for low-stock item
        {
            "order_number": "NW-10256",
            "customer_number": "NW-FRANK",
            "sku": "NW-GUMBO",
            "quantity": "12",
            "unit_price": "21.3500",
            "order_date": "2026-09-10T13:30:00+08:00",
            "due_date": "2026-09-15T18:00:00+08:00",
            "status": "backlog",
            "priority": "1",
            "data_origin": "derived",
            "source_record_id": "10256:5",
        },
    ]

    purchase_orders = [
        {
            "order_number": "NW-PO-01",
            "supplier_number": "NW-EXOTIC",
            "sku": "NW-CHAI",
            "quantity": "50",
            "unit_cost": "9.5000",
            "order_date": "2026-08-01T08:30:00+08:00",
            "due_date": "2026-08-14T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "nwpo:1",
        },
        {
            "order_number": "NW-PO-02",
            "supplier_number": "NW-EXOTIC",
            "sku": "NW-CHANG",
            "quantity": "40",
            "unit_cost": "11.2000",
            "order_date": "2026-08-03T08:30:00+08:00",
            "due_date": "2026-08-16T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "nwpo:2",
        },
        {
            "order_number": "NW-PO-03",
            "supplier_number": "NW-EXOTIC",
            "sku": "NW-ANISEED",
            "quantity": "30",
            "unit_cost": "6.0000",
            "order_date": "2026-08-05T08:30:00+08:00",
            "due_date": "2026-08-18T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "nwpo:3",
        },
        {
            "order_number": "NW-PO-04",
            "supplier_number": "NW-TOKYO",
            "sku": "NW-IKURA",
            "quantity": "25",
            "unit_cost": "21.0000",
            "order_date": "2026-08-10T08:30:00+08:00",
            "due_date": "2026-08-24T18:00:00+08:00",
            "status": "received",
            "priority": "0",
            "data_origin": "derived",
            "source_record_id": "nwpo:4",
        },
        {
            "order_number": "NW-PO-05",
            "supplier_number": "NW-CAJUN",
            "sku": "NW-GUMBO",
            "quantity": "20",
            "unit_cost": "12.5000",
            "order_date": "2026-09-08T08:30:00+08:00",
            "due_date": "2026-09-22T18:00:00+08:00",
            "status": "received",
            "priority": "1",
            "data_origin": "derived",
            "source_record_id": "nwpo:5",
        },
    ]

    resources = [
        {
            "resource_type": "sales_staff",
            "process_id": "order_to_cash",
            "node_id": "review_credit",
            "capacity_units": "2",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwres:1",
        },
        {
            "resource_type": "warehouse_staff",
            "process_id": "order_to_cash",
            "node_id": "pick_and_pack",
            "capacity_units": "2",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwres:2",
        },
        {
            "resource_type": "finance_staff",
            "process_id": "order_to_cash",
            "node_id": "record_customer_invoice",
            "capacity_units": "1",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwres:3",
        },
        {
            "resource_type": "purchasing_staff",
            "process_id": "procure_to_pay",
            "node_id": "place_purchase_order",
            "capacity_units": "1",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwres:4",
        },
        {
            "resource_type": "warehouse_staff",
            "process_id": "procure_to_pay",
            "node_id": "receive_goods",
            "capacity_units": "2",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwres:5",
        },
        {
            "resource_type": "finance_staff",
            "process_id": "procure_to_pay",
            "node_id": "record_supplier_invoice",
            "capacity_units": "1",
            "effective_at": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwres:6",
        },
    ]

    opening_balances = [
        {
            "account_code": "CASH",
            "amount": "50000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwbal:1",
        },
        {
            "account_code": "ACCOUNTS_RECEIVABLE",
            "amount": "15000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwbal:2",
        },
        {
            "account_code": "ACCOUNTS_PAYABLE",
            "amount": "12000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwbal:3",
        },
        {
            "account_code": "REVENUE",
            "amount": "95000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwbal:4",
        },
        {
            "account_code": "COST_OF_GOODS_SOLD",
            "amount": "52000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwbal:5",
        },
        {
            "account_code": "INVENTORY",
            "amount": "18000.00",
            "currency": "SGD",
            "business_timestamp": TARGET_AS_OF,
            "data_origin": "synthetic",
            "source_record_id": "nwbal:6",
        },
    ]

    write_csv(output_dir, "customers", customers)
    write_csv(output_dir, "suppliers", suppliers)
    write_csv(output_dir, "items", items)
    write_csv(output_dir, "inventory", inventory)
    write_csv(output_dir, "sales_orders", sales_orders)
    write_csv(output_dir, "purchase_orders", purchase_orders)
    write_csv(output_dir, "resources", resources)
    write_csv(output_dir, "opening_balances", opening_balances)

    write_manifest(
        output_dir,
        dataset_name="Microsoft Northwind Traders (Mini Extract)",
        description="A classic compact trading company extract with Chai, Chang, and Gumbo items.",
        company="NW-TRADERS-001",
    )


def _validate_row(source_type: str, row: dict[str, str], row_num: int) -> list[str]:
    issues = []
    # Check non-empty
    for k, v in row.items():
        if v is None or v.strip() == "":
            issues.append(f"Row {row_num}: empty value for column '{k}'")

    # Timestamp checks
    for key in ("business_timestamp", "order_date", "due_date", "effective_at"):
        if key in row:
            try:
                dt = datetime.fromisoformat(row[key].replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    issues.append(f"Row {row_num}: {key} requires timezone offset")
            except Exception as e:
                issues.append(f"Row {row_num}: invalid datetime '{row[key]}' ({e})")

    # Numeric checks
    for key in (
        "standard_cost",
        "list_price",
        "reorder_point",
        "quantity",
        "unit_price",
        "unit_cost",
        "capacity_units",
        "amount",
    ):
        if key in row:
            try:
                val = Decimal(row[key])
                if key in {"unit_price", "unit_cost", "capacity_units"} and val <= 0:
                    issues.append(f"Row {row_num}: {key} must be > 0 (got {val})")
                if key in {"standard_cost", "list_price", "reorder_point", "quantity"} and val < 0:
                    issues.append(f"Row {row_num}: {key} must be >= 0 (got {val})")
            except (InvalidOperation, ValueError) as e:
                issues.append(f"Row {row_num}: invalid decimal for {key} '{row[key]}' ({e})")

    # Active boolean check
    if "active" in row and row["active"].lower() not in {"true", "false", "1", "0"}:
        issues.append(f"Row {row_num}: active must be boolean")

    # Priority check
    if "priority" in row:
        try:
            if int(row["priority"]) < 0:
                issues.append(f"Row {row_num}: priority must be >= 0")
        except ValueError:
            issues.append(f"Row {row_num}: invalid integer for priority")

    # Data origin
    if row.get("data_origin") not in {"source", "derived", "synthetic"}:
        issues.append(f"Row {row_num}: data_origin must be source, derived, or synthetic")

    # Order date vs Due date
    if (
        source_type in {"sales_orders", "purchase_orders"}
        and "order_date" in row
        and "due_date" in row
    ):
        try:
            o_dt = datetime.fromisoformat(row["order_date"].replace("Z", "+00:00"))
            d_dt = datetime.fromisoformat(row["due_date"].replace("Z", "+00:00"))
            if d_dt < o_dt:
                issues.append(f"Row {row_num}: due_date cannot be earlier than order_date")
        except Exception:
            pass

    # Currency SGD check
    if source_type == "opening_balances" and row.get("currency") != "SGD":
        issues.append(f"Row {row_num}: currency must be 'SGD'")

    return issues


def validate_dataset(directory: Path) -> bool:
    print(f"\n--- Validating dataset in {directory.name} ---")
    all_valid = True
    for name in ORDER:
        file_path = directory / f"{name}.csv"
        if not file_path.exists():
            print(f"  [FAIL] Missing {name}.csv")
            all_valid = False
            continue

        with file_path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            actual_cols = tuple(reader.fieldnames or ())
            expected_cols = SOURCE_TYPES[name]
            if actual_cols != expected_cols:
                print(
                    f"  [FAIL] {name:<18} Column mismatch! "
                    f"Expected {expected_cols}, got {actual_cols}"
                )
                all_valid = False
                continue

            file_issues = []
            row_count = 0
            for row_idx, row in enumerate(reader, start=2):
                row_count += 1
                row_issues = _validate_row(name, row, row_idx)
                file_issues.extend(row_issues)

            if file_issues:
                all_valid = False
                print(f"  [FAIL] {name:<18} ({len(file_issues)} issues found)")
                for err in file_issues[:3]:
                    print(f"         {err}")
            else:
                print(f"  [OK]   {name:<18} ({row_count} rows, schema & types valid)")
    return all_valid


def main() -> None:
    synthetic_dir = ROOT / "synthetic_sme"
    northwind_dir = ROOT / "northwind_mini"

    print("Generating synthetic SME dataset...")
    generate_synthetic_sme(synthetic_dir)

    print("Generating Northwind mini dataset...")
    generate_northwind_mini(northwind_dir)

    v1 = validate_dataset(synthetic_dir)
    v2 = validate_dataset(northwind_dir)

    if v1 and v2:
        print("\nAll datasets generated and successfully validated against application schemas!")
    else:
        print("\nValidation failed!")
        sys.exit(1)


if __name__ == "__main__":
    main()
