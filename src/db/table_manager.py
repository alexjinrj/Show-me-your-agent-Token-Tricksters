"""Manage canonical business tables (CSV replace, clear, row CRUD, reset) and custom BI tables."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import CursorResult, Engine, delete, select
from sqlalchemy.orm import Session

from db.models import (
    BalanceRow,
    Base,
    BusinessEventRow,
    BusinessObjectRow,
    CustomerRow,
    CustomTableRow,
    IngestionRunRow,
    InventoryPositionRow,
    ItemRow,
    ResourceRow,
    SourceFileRow,
    SupplierRow,
)
from db.store import DATASET_FILE_ORDER, StateStore
from ingest.csv_ingestion import SOURCE_TYPES, parse_and_validate

CUSTOM_TABLE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,60}$")

SALES_STATUS_TO_NODE = {
    "open": "receive_order",
    "credit_review": "review_credit",
    "approved": "approve_order",
    "backlog": "allocate_inventory",
    "picking": "pick_and_pack",
    "shipped": "ship_goods",
    "invoiced": "record_customer_invoice",
    "paid": "collect_customer_payment",
}

PURCHASE_STATUS_TO_NODE = {
    "evaluating": "evaluate_reorder",
    "open": "place_purchase_order",
    "ordered": "wait_for_supplier_delivery",
    "received": "receive_goods",
    "invoiced": "record_supplier_invoice",
    "paid": "pay_supplier",
}

SALES_NODE_TO_STATUS = {node: status for status, node in SALES_STATUS_TO_NODE.items()}
PURCHASE_NODE_TO_STATUS = {node: status for status, node in PURCHASE_STATUS_TO_NODE.items()}

CANONICAL_TABLE_SPECS: dict[str, dict[str, Any]] = {
    "sales_orders": {
        "id": "sales_orders",
        "label": "Sales Orders",
        "category": "Transactions",
        "primary_key": "order_number",
        "feeds_operation_model": True,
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
        "feeds_operation_model": True,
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
        "feeds_operation_model": True,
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
        "feeds_operation_model": True,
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
        "feeds_operation_model": True,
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
        "feeds_operation_model": True,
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
        "feeds_operation_model": True,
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
        "feeds_operation_model": True,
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


def _row_uuid(*parts: object) -> str:
    return str(uuid5(NAMESPACE_URL, ":".join(str(p) for p in parts)))


def _infer_col_type(values: list[str]) -> str:
    non_empty = [v.strip() for v in values if v is not None and v.strip() != ""]
    if not non_empty:
        return "text"
    if all(v.lower() in {"true", "false"} for v in non_empty):
        return "boolean"
    is_num = True
    for v in non_empty:
        try:
            Decimal(v)
        except Exception:
            is_num = False
            break
    if is_num:
        return "number"
    is_date = True
    for v in non_empty[:10]:
        try:
            datetime.fromisoformat(v.replace("Z", "+00:00"))
        except Exception:
            is_date = False
            break
    return "date" if is_date else "text"


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    norm = str(value).strip().lower()
    if norm in {"true", "1", "yes"}:
        return True
    if norm in {"false", "0", "no"}:
        return False
    raise ValueError("active must be true/false or 1/0")


def _parse_dt(value: Any, fallback: str) -> datetime:
    raw = str(value or "").strip() or fallback
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timezone offset is required on timestamp: {raw!r}")
    return dt.astimezone(UTC)


def _exec_delete(session: Session, stmt: Any) -> int:
    result = cast(CursorResult[Any], session.execute(stmt))
    return int(result.rowcount or 0)


class TableManager:
    """Authoritative CRUD, CSV replacement, reset, and custom-table manager."""

    def __init__(self, engine: Engine, source_system: str = "ui-table-manager") -> None:
        self.engine = engine
        self.source_system = source_system
        Base.metadata.create_all(
            engine,
            tables=[Base.metadata.tables[CustomTableRow.__tablename__]],
        )

    def get_schemas(self) -> dict[str, Any]:
        return {
            "schema_version": "data-schemas-v1",
            "canonical_tables": list(CANONICAL_TABLE_SPECS.values()),
            "sales_statuses": list(SALES_STATUS_TO_NODE.keys()),
            "purchase_statuses": list(PURCHASE_STATUS_TO_NODE.keys()),
            "custom_table_rules": {
                "table_id_pattern": "^[a-z][a-z0-9_-]{1,60}$",
                "feeds_operation_model": False,
                "note": (
                    "Canonical tables feed the OOP Operation Model and SimPy simulator; "
                    "custom CSV tables are stored for Power BI exploration."
                ),
            },
        }

    def csv_template(self, table_id: str) -> str:
        spec = CANONICAL_TABLE_SPECS.get(table_id)
        if spec is None:
            raise ValueError(f"no canonical template for table {table_id!r}")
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

    def list_custom_tables(self) -> list[dict[str, Any]]:
        with Session(self.engine) as session:
            rows = session.scalars(
                select(CustomTableRow).order_by(CustomTableRow.created_at, CustomTableRow.table_id)
            ).all()
            return [
                {
                    "table_id": row.table_id,
                    "label": row.label,
                    "description": row.description,
                    "columns": list(row.columns),
                    "rows": list(row.rows),
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                }
                for row in rows
            ]

    def create_or_replace_custom_table(
        self,
        *,
        table_id: str,
        label: str,
        description: str,
        csv_text: str,
    ) -> dict[str, Any]:
        slug = table_id.strip().lower().replace(" ", "_")
        if not CUSTOM_TABLE_ID_RE.match(slug):
            raise ValueError(
                "table_id must start with a lowercase letter and contain 2-61 chars "
                "(a-z, 0-9, -, _)"
            )
        if slug in CANONICAL_TABLE_SPECS:
            raise ValueError(f"{slug!r} is a reserved canonical table; use replace CSV instead")
        reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
        fieldnames = [col.strip() for col in (reader.fieldnames or []) if col and col.strip()]
        if not fieldnames:
            raise ValueError("CSV must contain at least one header column")
        raw_rows = list(reader)
        if not raw_rows:
            raise ValueError("CSV must contain at least one data row")

        columns = [
            {
                "key": col,
                "label": col.replace("_", " ").title(),
                "type": _infer_col_type([str(r.get(col, "")) for r in raw_rows]),
            }
            for col in fieldnames
        ]
        normalized_rows: list[dict[str, Any]] = []
        for idx, raw in enumerate(raw_rows, start=1):
            item: dict[str, Any] = {"_row_id": f"row-{idx}"}
            for col in columns:
                val = raw.get(col["key"])
                if col["type"] == "boolean" and val is not None and str(val).strip() != "":
                    item[col["key"]] = _parse_bool(val)
                else:
                    item[col["key"]] = "" if val is None else str(val).strip()
            normalized_rows.append(item)

        now = datetime.now(UTC)
        with Session(self.engine) as session, session.begin():
            existing = session.get(CustomTableRow, slug)
            if existing is None:
                session.add(
                    CustomTableRow(
                        table_id=slug,
                        label=label.strip() or slug,
                        description=description.strip() or "User-uploaded custom BI table.",
                        columns=columns,
                        rows=normalized_rows,
                        created_at=now,
                        updated_at=now,
                    )
                )
            else:
                existing.label = label.strip() or existing.label
                existing.description = description.strip() or existing.description
                existing.columns = columns
                existing.rows = normalized_rows
                existing.updated_at = now
        return {
            "table_id": slug,
            "label": label.strip() or slug,
            "row_count": len(normalized_rows),
            "columns": columns,
        }

    def _clear_canonical(self, session: Session, table_id: str, *, cascade: bool) -> int:
        if table_id == "customers":
            orders = session.scalars(
                select(BusinessObjectRow).where(BusinessObjectRow.object_type == "sales_order")
            ).all()
            if orders and not cascade:
                raise ValueError(
                    "Cannot clear customers while sales orders exist. "
                    "Clear sales_orders first or pass cascade=true."
                )
            deleted = 0
            if orders and cascade:
                deleted += self._clear_canonical(session, "sales_orders", cascade=True)
            return deleted + _exec_delete(session, delete(CustomerRow))

        if table_id == "suppliers":
            pos = session.scalars(
                select(BusinessObjectRow).where(BusinessObjectRow.object_type == "purchase_order")
            ).all()
            if pos and not cascade:
                raise ValueError(
                    "Cannot clear suppliers while purchase orders exist. "
                    "Clear purchase_orders first or pass cascade=true."
                )
            deleted = 0
            if pos and cascade:
                deleted += self._clear_canonical(session, "purchase_orders", cascade=True)
            return deleted + _exec_delete(session, delete(SupplierRow))

        if table_id == "items":
            inv_count = len(session.scalars(select(InventoryPositionRow.id)).all())
            order_count = len(session.scalars(select(BusinessObjectRow.id)).all())
            if (inv_count or order_count) and not cascade:
                raise ValueError(
                    "Cannot clear items while inventory or orders reference them. "
                    "Pass cascade=true to clear dependent tables too."
                )
            deleted = 0
            if cascade:
                deleted += _exec_delete(session, delete(InventoryPositionRow))
                deleted += self._clear_canonical(session, "sales_orders", cascade=True)
                deleted += self._clear_canonical(session, "purchase_orders", cascade=True)
            return deleted + _exec_delete(session, delete(ItemRow))

        if table_id == "inventory":
            deleted = _exec_delete(session, delete(InventoryPositionRow))
            _exec_delete(
                session, delete(BusinessEventRow).where(BusinessEventRow.object_type == "inventory")
            )
            return deleted

        if table_id == "opening_balances":
            deleted = _exec_delete(session, delete(BalanceRow))
            _exec_delete(
                session, delete(BusinessEventRow).where(BusinessEventRow.object_type == "balance")
            )
            return deleted

        if table_id == "resources":
            return _exec_delete(session, delete(ResourceRow))

        if table_id in {"sales_orders", "purchase_orders"}:
            obj_type = "sales_order" if table_id == "sales_orders" else "purchase_order"
            deleted = _exec_delete(
                session,
                delete(BusinessObjectRow).where(BusinessObjectRow.object_type == obj_type),
            )
            _exec_delete(
                session,
                delete(BusinessEventRow).where(BusinessEventRow.object_type == obj_type),
            )
            return deleted

        raise ValueError(f"unknown canonical table: {table_id}")

    def clear_or_delete_table(self, table_id: str, *, cascade: bool = False) -> dict[str, Any]:
        if table_id in CANONICAL_TABLE_SPECS:
            with Session(self.engine) as session, session.begin():
                deleted = self._clear_canonical(session, table_id, cascade=cascade)
            return {
                "table_id": table_id,
                "kind": "canonical",
                "cleared": True,
                "deleted_rows": deleted,
            }

        with Session(self.engine) as session, session.begin():
            row = session.get(CustomTableRow, table_id)
            if row is None:
                raise ValueError(f"table not found: {table_id}")
            session.delete(row)
        return {"table_id": table_id, "kind": "custom", "deleted": True}

    def replace_canonical_table_csv(
        self,
        table_id: str,
        csv_text: str,
        *,
        data_origin: str = "source",
        default_as_of: str | None = None,
        cascade: bool = False,
    ) -> dict[str, Any]:
        if table_id not in CANONICAL_TABLE_SPECS:
            raise ValueError(f"not a canonical table: {table_id}")
        resolved_as_of = default_as_of or datetime.now(UTC).isoformat()
        store = StateStore(self.engine, source_system=self.source_system)
        with TemporaryDirectory(prefix="table-replace-") as tmp:
            path = Path(tmp) / f"{table_id}.csv"
            path.write_text(csv_text, encoding="utf-8")
            report = parse_and_validate(
                path,
                table_id,
                "table-replace-v1",
                default_data_origin=data_origin,
                default_business_timestamp=resolved_as_of,
            )
            if not report.valid:
                return {
                    "replaced": False,
                    "validation": report.model_dump(mode="json", exclude={"rows"}),
                }
            # Clear existing table rows first, then commit via StateStore
            with Session(self.engine) as session, session.begin():
                self._clear_canonical(session, table_id, cascade=cascade)
            result = store.import_csv(
                path,
                source_type=table_id,
                mapping_version="table-replace-v1",
                default_data_origin=data_origin,
                default_business_timestamp=resolved_as_of,
                idempotency_key=f"replace:{table_id}:{uuid4()}",
            )
            return {"replaced": bool(result.get("committed")), **result}

    def _ensure_editor_lineage(
        self,
        session: Session,
        *,
        source_type: str,
        source_record_id: str,
        business_timestamp: datetime,
        data_origin: str,
    ) -> dict[str, Any]:
        sha = hashlib.sha256(b"ui-table-editor").hexdigest()
        source = session.scalar(select(SourceFileRow).where(SourceFileRow.sha256 == sha))
        now = datetime.now(UTC)
        if source is None:
            source = SourceFileRow(
                id=str(uuid4()),
                source_system=self.source_system,
                file_name="ui_table_editor",
                sha256=sha,
                row_count=1,
                created_at=now,
            )
            session.add(source)
            session.flush()

        run_id = _row_uuid("ui-editor-run", source_type)
        run = session.get(IngestionRunRow, run_id)
        if run is None:
            run = IngestionRunRow(
                id=run_id,
                source_file_id=source.id,
                source_type=source_type,
                mapping_version="ui-editor-v1",
                validation_status="committed",
                validation_report={"valid": True},
                staged_rows=[],
                idempotency_key=f"ui-editor:{source_type}",
                created_at=now,
                committed_at=now,
            )
            session.add(run)
            session.flush()

        return {
            "source_system": self.source_system,
            "source_file_id": source.id,
            "source_record_id": source_record_id,
            "ingestion_run_id": run.id,
            "business_timestamp": business_timestamp,
            "ingested_at": now,
            "mapping_version": "ui-editor-v1",
            "validation_status": "valid",
            "data_origin": data_origin
            if data_origin in {"source", "derived", "synthetic"}
            else "source",
        }

    def upsert_row(
        self,
        table_id: str,
        row_data: dict[str, Any],
        *,
        row_key: str | None = None,
        default_as_of: str | None = None,
    ) -> dict[str, Any]:
        if table_id not in CANONICAL_TABLE_SPECS:
            return self._upsert_custom_row(table_id, row_data, row_key=row_key)

        resolved_as_of = default_as_of or datetime.now(UTC).isoformat()
        origin = str(row_data.get("data_origin") or "source")
        default_ts = _parse_dt(resolved_as_of, resolved_as_of)
        default_as_of = resolved_as_of

        with Session(self.engine) as session, session.begin():
            if table_id == "customers":
                key = str(row_key or row_data.get("customer_number") or "").strip()
                if not key:
                    raise ValueError("customer_number is required")
                name = str(row_data.get("name") or "").strip()
                if not name:
                    raise ValueError("name is required")
                active = _parse_bool(row_data.get("active", True))
                existing = session.scalar(
                    select(CustomerRow).where(CustomerRow.customer_number == key)
                )
                if existing is None:
                    lineage = self._ensure_editor_lineage(
                        session,
                        source_type="customers",
                        source_record_id=f"cust:{key}",
                        business_timestamp=default_ts,
                        data_origin=origin,
                    )
                    session.add(
                        CustomerRow(
                            id=_row_uuid("customer", key),
                            customer_number=key,
                            name=name,
                            active=active,
                            **lineage,
                        )
                    )
                else:
                    existing.name = name
                    existing.active = active
                    existing.data_origin = origin
                return {"table_id": table_id, "row_key": key}

            if table_id == "suppliers":
                key = str(row_key or row_data.get("supplier_number") or "").strip()
                if not key:
                    raise ValueError("supplier_number is required")
                name = str(row_data.get("name") or "").strip()
                if not name:
                    raise ValueError("name is required")
                active = _parse_bool(row_data.get("active", True))
                existing_s = session.scalar(
                    select(SupplierRow).where(SupplierRow.supplier_number == key)
                )
                if existing_s is None:
                    lineage = self._ensure_editor_lineage(
                        session,
                        source_type="suppliers",
                        source_record_id=f"supp:{key}",
                        business_timestamp=default_ts,
                        data_origin=origin,
                    )
                    session.add(
                        SupplierRow(
                            id=_row_uuid("supplier", key),
                            supplier_number=key,
                            name=name,
                            active=active,
                            **lineage,
                        )
                    )
                else:
                    existing_s.name = name
                    existing_s.active = active
                    existing_s.data_origin = origin
                return {"table_id": table_id, "row_key": key}

            if table_id == "items":
                sku = str(row_key or row_data.get("sku") or "").strip()
                if not sku:
                    raise ValueError("sku is required")
                name = str(row_data.get("name") or "").strip()
                if not name:
                    raise ValueError("name is required")
                std_cost = Decimal(str(row_data.get("standard_cost", "0")))
                list_price = Decimal(str(row_data.get("list_price", "0")))
                reorder_pt = Decimal(str(row_data.get("reorder_point", "0")))
                if std_cost < 0 or list_price < 0 or reorder_pt < 0:
                    raise ValueError("item prices and reorder_point must be non-negative")
                active = _parse_bool(row_data.get("active", True))
                existing_i = session.scalar(select(ItemRow).where(ItemRow.sku == sku))
                if existing_i is None:
                    lineage = self._ensure_editor_lineage(
                        session,
                        source_type="items",
                        source_record_id=f"item:{sku}",
                        business_timestamp=default_ts,
                        data_origin=origin,
                    )
                    session.add(
                        ItemRow(
                            id=_row_uuid("item", sku),
                            sku=sku,
                            name=name,
                            standard_cost=std_cost,
                            list_price=list_price,
                            reorder_point=reorder_pt,
                            active=active,
                            **lineage,
                        )
                    )
                else:
                    existing_i.name = name
                    existing_i.standard_cost = std_cost
                    existing_i.list_price = list_price
                    existing_i.reorder_point = reorder_pt
                    existing_i.active = active
                    existing_i.data_origin = origin
                return {"table_id": table_id, "row_key": sku}

            if table_id == "inventory":
                if row_key and "|" in row_key:
                    sku_val, wh_val = row_key.split("|", 1)
                else:
                    sku_val = str(row_data.get("sku") or "").strip()
                    wh_val = str(row_data.get("warehouse") or "").strip()
                if not sku_val or not wh_val:
                    raise ValueError("sku and warehouse are required")
                item_row = session.scalar(select(ItemRow).where(ItemRow.sku == sku_val))
                if item_row is None:
                    raise ValueError(f"unknown SKU: {sku_val}")
                qty = Decimal(str(row_data.get("quantity", "0")))
                if qty < 0:
                    raise ValueError("quantity must be zero or greater")
                existing_inv = session.scalar(
                    select(InventoryPositionRow).where(
                        InventoryPositionRow.item_id == item_row.id,
                        InventoryPositionRow.warehouse == wh_val,
                    )
                )
                if existing_inv is None:
                    obj_id = _row_uuid("inventory", sku_val, wh_val)
                    lineage = self._ensure_editor_lineage(
                        session,
                        source_type="inventory",
                        source_record_id=f"inv:{sku_val}:{wh_val}",
                        business_timestamp=default_ts,
                        data_origin=origin,
                    )
                    session.add(
                        InventoryPositionRow(
                            id=obj_id,
                            item_id=item_row.id,
                            warehouse=wh_val,
                            quantity=qty,
                            **lineage,
                        )
                    )
                else:
                    existing_inv.quantity = qty
                    existing_inv.data_origin = origin
                return {"table_id": table_id, "row_key": f"{sku_val}|{wh_val}"}

            if table_id == "opening_balances":
                code = str(row_key or row_data.get("account_code") or "").strip()
                if not code:
                    raise ValueError("account_code is required")
                amt = Decimal(str(row_data.get("amount", "0")))
                currency = str(row_data.get("currency") or "SGD").strip()
                if currency != "SGD":
                    raise ValueError("opening balances must use SGD")
                existing_b = session.scalar(
                    select(BalanceRow).where(BalanceRow.account_code == code)
                )
                if existing_b is None:
                    lineage = self._ensure_editor_lineage(
                        session,
                        source_type="opening_balances",
                        source_record_id=f"bal:{code}",
                        business_timestamp=default_ts,
                        data_origin=origin,
                    )
                    session.add(
                        BalanceRow(
                            id=_row_uuid("balance", code),
                            account_code=code,
                            amount=amt,
                            currency=currency,
                            **lineage,
                        )
                    )
                else:
                    existing_b.amount = amt
                    existing_b.data_origin = origin
                return {"table_id": table_id, "row_key": code}

            if table_id == "resources":
                if row_key and "|" in row_key:
                    rtype, node_id = row_key.split("|", 1)
                else:
                    rtype = str(row_data.get("resource_type") or "").strip()
                    node_id = str(row_data.get("node_id") or "").strip()
                proc_id = str(row_data.get("process_id") or "order_to_cash").strip()
                if not rtype or not node_id:
                    raise ValueError("resource_type and node_id are required")
                cap = Decimal(str(row_data.get("capacity_units", "1")))
                if cap <= 0:
                    raise ValueError("capacity_units must be greater than zero")
                eff_at = _parse_dt(row_data.get("effective_at"), default_as_of)
                existing_r = session.scalar(
                    select(ResourceRow).where(
                        ResourceRow.resource_type == rtype,
                        ResourceRow.node_id == node_id,
                    )
                )
                if existing_r is None:
                    lineage = self._ensure_editor_lineage(
                        session,
                        source_type="resources",
                        source_record_id=f"res:{rtype}:{node_id}",
                        business_timestamp=default_ts,
                        data_origin=origin,
                    )
                    session.add(
                        ResourceRow(
                            id=_row_uuid("resource", rtype, node_id),
                            resource_type=rtype,
                            process_id=proc_id,
                            node_id=node_id,
                            capacity_units=cap,
                            effective_at=eff_at,
                            **lineage,
                        )
                    )
                else:
                    existing_r.process_id = proc_id
                    existing_r.capacity_units = cap
                    existing_r.effective_at = eff_at
                    existing_r.data_origin = origin
                return {"table_id": table_id, "row_key": f"{rtype}|{node_id}"}

            if table_id in {"sales_orders", "purchase_orders"}:
                return self._upsert_order_row(
                    session,
                    table_id=table_id,
                    row_data=row_data,
                    row_key=row_key,
                    default_as_of=default_as_of,
                    origin=origin,
                )

        raise ValueError(f"unsupported table: {table_id}")

    def _upsert_order_row(
        self,
        session: Session,
        *,
        table_id: str,
        row_data: dict[str, Any],
        row_key: str | None,
        default_as_of: str,
        origin: str,
    ) -> dict[str, Any]:
        is_sales = table_id == "sales_orders"
        object_type = "sales_order" if is_sales else "purchase_order"
        process_id = "order_to_cash" if is_sales else "procure_to_pay"
        status_map = SALES_STATUS_TO_NODE if is_sales else PURCHASE_STATUS_TO_NODE
        node_to_status = SALES_NODE_TO_STATUS if is_sales else PURCHASE_NODE_TO_STATUS
        party_field = "customer_number" if is_sales else "supplier_number"
        price_field = "unit_price" if is_sales else "unit_cost"

        order_num = str(row_key or row_data.get("order_number") or "").strip()
        if not order_num:
            raise ValueError("order_number is required")
        party_num = str(row_data.get(party_field) or "").strip()
        if is_sales:
            if (
                session.scalar(
                    select(CustomerRow.id).where(CustomerRow.customer_number == party_num)
                )
                is None
            ):
                raise ValueError(f"unknown customer: {party_num}")
        else:
            if (
                session.scalar(
                    select(SupplierRow.id).where(SupplierRow.supplier_number == party_num)
                )
                is None
            ):
                raise ValueError(f"unknown supplier: {party_num}")

        sku = str(row_data.get("sku") or "").strip()
        if session.scalar(select(ItemRow.id).where(ItemRow.sku == sku)) is None:
            raise ValueError(f"unknown SKU: {sku}")

        qty = Decimal(str(row_data.get("quantity", "1")))
        unit_val = Decimal(str(row_data.get(price_field, "1")))
        if qty <= 0 or unit_val <= 0:
            raise ValueError(f"quantity and {price_field} must be greater than zero")
        amount = qty * unit_val
        priority = int(row_data.get("priority", 0))
        if priority < 0:
            raise ValueError("priority must be zero or greater")

        req_node = str(row_data.get("current_node_id") or "").strip()
        req_status = str(row_data.get("status") or "").strip()
        if req_node and req_node in node_to_status:
            node_id = req_node
            status = (
                req_status
                if req_status in status_map and status_map[req_status] == node_id
                else node_to_status[node_id]
            )
        else:
            status = req_status or "open"
            if status not in status_map:
                raise ValueError(
                    f"unsupported status {status!r}; expected one of {sorted(status_map)}"
                )
            node_id = status_map[status]

        order_dt = _parse_dt(row_data.get("order_date"), default_as_of)
        due_dt = _parse_dt(row_data.get("due_date"), default_as_of)
        if due_dt < order_dt:
            raise ValueError("due_date cannot be earlier than order_date")

        source_record_id = str(row_data.get("source_record_id") or f"{object_type}:{order_num}")
        payload: dict[str, Any] = {
            "order_number": order_num,
            party_field: party_num,
            "sku": sku,
            "quantity": str(qty),
            price_field: str(unit_val),
            "order_date": order_dt.isoformat(),
            "due_date": due_dt.isoformat(),
            "status": status,
            "priority": priority,
            "data_origin": origin,
            "source_record_id": source_record_id,
        }

        existing = session.scalar(
            select(BusinessObjectRow).where(
                BusinessObjectRow.object_number == order_num,
                BusinessObjectRow.object_type == object_type,
            )
        )
        if existing is None:
            object_id = _row_uuid(object_type, order_num)
            lineage = self._ensure_editor_lineage(
                session,
                source_type=table_id,
                source_record_id=source_record_id,
                business_timestamp=_parse_dt(default_as_of, default_as_of),
                data_origin=origin,
            )
            session.add(
                BusinessObjectRow(
                    id=object_id,
                    object_number=order_num,
                    object_type=object_type,
                    process_id=process_id,
                    current_node_id=node_id,
                    status=status,
                    entered_node_at=order_dt,
                    amount=amount,
                    quantity=qty,
                    priority=priority,
                    state_type="actual",
                    **lineage,
                )
            )
            session.add(
                BusinessEventRow(
                    id=str(uuid4()),
                    object_id=object_id,
                    object_type=object_type,
                    event_type=f"{object_type}_imported",
                    payload=payload,
                    state_type="actual",
                    **lineage,
                )
            )
        else:
            existing.current_node_id = node_id
            existing.status = status
            existing.entered_node_at = order_dt
            existing.amount = amount
            existing.quantity = qty
            existing.priority = priority
            existing.data_origin = origin
            events = session.scalars(
                select(BusinessEventRow).where(BusinessEventRow.object_id == existing.id)
            ).all()
            if events:
                for ev in events:
                    ev.payload = payload
                    ev.data_origin = origin
            else:
                lineage = self._ensure_editor_lineage(
                    session,
                    source_type=table_id,
                    source_record_id=source_record_id,
                    business_timestamp=_parse_dt(default_as_of, default_as_of),
                    data_origin=origin,
                )
                session.add(
                    BusinessEventRow(
                        id=str(uuid4()),
                        object_id=existing.id,
                        object_type=object_type,
                        event_type=f"{object_type}_updated",
                        payload=payload,
                        state_type="actual",
                        **lineage,
                    )
                )
        return {"table_id": table_id, "row_key": order_num}

    def _upsert_custom_row(
        self, table_id: str, row_data: dict[str, Any], *, row_key: str | None
    ) -> dict[str, Any]:
        with Session(self.engine) as session, session.begin():
            table = session.get(CustomTableRow, table_id)
            if table is None:
                raise ValueError(f"table not found: {table_id}")
            rows = [dict(r) for r in table.rows]
            col_types = {col["key"]: col["type"] for col in table.columns}
            cleaned: dict[str, Any] = {}
            for col in table.columns:
                k = col["key"]
                val = row_data.get(k, "")
                if col_types[k] == "boolean" and val not in {"", None}:
                    cleaned[k] = _parse_bool(val)
                else:
                    cleaned[k] = "" if val is None else str(val).strip()

            target_key = row_key or f"row-{len(rows) + 1}-{str(uuid4())[:6]}"
            cleaned["_row_id"] = target_key
            replaced = False
            for idx, existing in enumerate(rows):
                if str(existing.get("_row_id")) == target_key:
                    rows[idx] = cleaned
                    replaced = True
                    break
            if not replaced:
                rows.append(cleaned)
            table.rows = rows
            table.updated_at = datetime.now(UTC)
            return {"table_id": table_id, "row_key": target_key}

    def delete_row(self, table_id: str, row_key: str) -> dict[str, Any]:
        with Session(self.engine) as session, session.begin():
            if table_id == "customers":
                row = session.scalar(
                    select(CustomerRow).where(CustomerRow.customer_number == row_key)
                )
                if row is None:
                    raise ValueError(f"customer not found: {row_key}")
                events = session.scalars(
                    select(BusinessEventRow).where(BusinessEventRow.object_type == "sales_order")
                ).all()
                if any(ev.payload.get("customer_number") == row_key for ev in events):
                    raise ValueError(f"Customer {row_key} is referenced by existing sales orders")
                session.delete(row)
                return {"table_id": table_id, "deleted": row_key}

            if table_id == "suppliers":
                row_s = session.scalar(
                    select(SupplierRow).where(SupplierRow.supplier_number == row_key)
                )
                if row_s is None:
                    raise ValueError(f"supplier not found: {row_key}")
                events = session.scalars(
                    select(BusinessEventRow).where(BusinessEventRow.object_type == "purchase_order")
                ).all()
                if any(ev.payload.get("supplier_number") == row_key for ev in events):
                    raise ValueError(
                        f"Supplier {row_key} is referenced by existing purchase orders"
                    )
                session.delete(row_s)
                return {"table_id": table_id, "deleted": row_key}

            if table_id == "items":
                row_i = session.scalar(select(ItemRow).where(ItemRow.sku == row_key))
                if row_i is None:
                    raise ValueError(f"item not found: {row_key}")
                if session.scalar(
                    select(InventoryPositionRow.id).where(InventoryPositionRow.item_id == row_i.id)
                ):
                    raise ValueError(
                        f"SKU {row_key} is referenced in inventory; remove inventory first"
                    )
                events = session.scalars(select(BusinessEventRow)).all()
                if any(ev.payload.get("sku") == row_key for ev in events):
                    raise ValueError(f"SKU {row_key} is referenced by existing orders")
                session.delete(row_i)
                return {"table_id": table_id, "deleted": row_key}

            if table_id == "inventory":
                if "|" not in row_key:
                    raise ValueError("inventory row key must be sku|warehouse")
                sku_val, wh_val = row_key.split("|", 1)
                item_id = session.scalar(select(ItemRow.id).where(ItemRow.sku == sku_val))
                row_inv = (
                    session.scalar(
                        select(InventoryPositionRow).where(
                            InventoryPositionRow.item_id == item_id,
                            InventoryPositionRow.warehouse == wh_val,
                        )
                    )
                    if item_id
                    else None
                )
                if row_inv is None:
                    raise ValueError(f"inventory row not found: {row_key}")
                session.delete(row_inv)
                return {"table_id": table_id, "deleted": row_key}

            if table_id == "opening_balances":
                row_b = session.scalar(select(BalanceRow).where(BalanceRow.account_code == row_key))
                if row_b is None:
                    raise ValueError(f"balance account not found: {row_key}")
                session.delete(row_b)
                return {"table_id": table_id, "deleted": row_key}

            if table_id == "resources":
                if "|" not in row_key:
                    raise ValueError("resource row key must be resource_type|node_id")
                rtype, node_id = row_key.split("|", 1)
                row_r = session.scalar(
                    select(ResourceRow).where(
                        ResourceRow.resource_type == rtype,
                        ResourceRow.node_id == node_id,
                    )
                )
                if row_r is None:
                    raise ValueError(f"resource row not found: {row_key}")
                session.delete(row_r)
                return {"table_id": table_id, "deleted": row_key}

            if table_id in {"sales_orders", "purchase_orders"}:
                obj_type = "sales_order" if table_id == "sales_orders" else "purchase_order"
                row_o = session.scalar(
                    select(BusinessObjectRow).where(
                        BusinessObjectRow.object_number == row_key,
                        BusinessObjectRow.object_type == obj_type,
                    )
                )
                if row_o is None:
                    raise ValueError(f"order not found: {row_key}")
                session.execute(
                    delete(BusinessEventRow).where(BusinessEventRow.object_id == row_o.id)
                )
                session.delete(row_o)
                return {"table_id": table_id, "deleted": row_key}

            custom = session.get(CustomTableRow, table_id)
            if custom is None:
                raise ValueError(f"table not found: {table_id}")
            new_rows = [r for r in custom.rows if str(r.get("_row_id")) != row_key]
            if len(new_rows) == len(custom.rows):
                raise ValueError(f"row not found: {row_key}")
            custom.rows = new_rows
            custom.updated_at = datetime.now(UTC)
            return {"table_id": table_id, "deleted": row_key}

    def reset_to_dataset(
        self,
        dataset_name: str,
        datasets_root: Path,
        *,
        default_as_of: str | None = None,
    ) -> dict[str, Any]:
        allowed = {"synthetic_sme", "northwind_mini", "adventureworks_demo"}
        if dataset_name not in allowed:
            raise ValueError(f"unknown dataset {dataset_name!r}; expected one of {sorted(allowed)}")
        data_dir = datasets_root / dataset_name
        if not data_dir.is_dir():
            raise ValueError(f"dataset directory not found: {data_dir}")

        manifest_path = data_dir / "SOURCE_MANIFEST.json"
        source_manifest = (
            json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
        )
        target_as_of = (
            source_manifest.get("transform", {}).get("target_as_of")
            or default_as_of
            or datetime.now(UTC).isoformat()
        )

        with Session(self.engine) as session, session.begin():
            self._clear_canonical(session, "items", cascade=True)
            self._clear_canonical(session, "customers", cascade=True)
            self._clear_canonical(session, "suppliers", cascade=True)
            self._clear_canonical(session, "resources", cascade=True)
            self._clear_canonical(session, "opening_balances", cascade=True)

        store = StateStore(self.engine, source_system=f"dataset:{dataset_name}")
        for source_type in DATASET_FILE_ORDER:
            csv_path = data_dir / f"{source_type}.csv"
            result = store.import_csv(
                csv_path,
                source_type=source_type,
                mapping_version="adventureworks-v1",
                default_data_origin="synthetic",
                default_business_timestamp=target_as_of,
                idempotency_key=f"reset:{dataset_name}:{source_type}:{uuid4()}",
            )
            if not result["validation"]["valid"]:
                raise ValueError(f"invalid dataset file {csv_path}")

        return {
            "dataset": dataset_name,
            "source_manifest": source_manifest,
        }
