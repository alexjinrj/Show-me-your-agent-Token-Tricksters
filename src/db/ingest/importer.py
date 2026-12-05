"""CSV files → business tables: the only code that writes the company's data.

``CsvImporter.import_dataset`` replaces the whole dataset from 8 files, all or nothing:
map columns → validate every file (``csv_validation``) → stage ingestion runs →
one transaction clears the business tables and commits every row with lineage.
``seed_dataset`` loads a demo dataset on first start; ``import_demo_dataset`` switches to one.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from db.ingest.contract import DATASET_FILE_ORDER
from db.ingest.csv_validation import (
    SourceInspection,
    ValidationReport,
    inspect_csv,
    parse_and_validate,
    resolve_field_mapping,
)
from db.snapshots import SnapshotStore
from db.tables.base import stable_id, to_storage_time
from db.tables.business import (
    BalanceRow,
    BusinessEventRow,
    BusinessObjectRow,
    CustomerRow,
    IngestionRunRow,
    InventoryPositionRow,
    ItemRow,
    ResourceRow,
    SourceFileRow,
    SupplierRow,
)
from domain.process.order_status import status_to_node
from domain.serialization import canonical_hash, canonical_json
from domain.snapshot.models import SnapshotMeta

# Children before parents so foreign keys never point at a deleted row.
BUSINESS_TABLES_CHILD_FIRST = (
    BusinessEventRow,
    BusinessObjectRow,
    InventoryPositionRow,
    BalanceRow,
    ResourceRow,
    ItemRow,
    CustomerRow,
    SupplierRow,
)


class CsvImporter:
    """Validate a CSV, stage it as an ingestion run, then commit its rows to the business tables."""

    def __init__(self, engine: Engine, *, source_system: str = "demo") -> None:
        self.engine = engine
        self.source_system = source_system

    def inspect_csv(self, path: str | Path) -> SourceInspection:
        return inspect_csv(path)

    def validate_csv(
        self,
        path: str | Path,
        source_type: str,
        mapping_version: str,
        *,
        field_mapping: dict[str, str] | None = None,
        default_data_origin: str = "source",
        default_business_timestamp: str | None = None,
        batch_id: str | None = None,
    ) -> tuple[str, ValidationReport]:
        """Stage one file as an ingestion run (no business-table writes)."""

        inspection = inspect_csv(path)
        report = parse_and_validate(
            path,
            source_type,
            mapping_version,
            field_mapping=field_mapping,
            default_data_origin=default_data_origin,
            default_business_timestamp=default_business_timestamp,
        )
        now = datetime.now(UTC)
        source_file_id = stable_id("source-file", inspection.sha256)
        run_id = stable_id(
            "ingestion-run",
            inspection.sha256,
            source_type,
            mapping_version,
            canonical_hash(report.rows),
            *((batch_id,) if batch_id else ()),
        )
        with Session(self.engine) as session, session.begin():
            source = session.get(SourceFileRow, source_file_id)
            if source is None:
                session.add(
                    SourceFileRow(
                        id=source_file_id,
                        source_system=self.source_system,
                        file_name=Path(path).name,
                        sha256=inspection.sha256,
                        row_count=inspection.row_count,
                        created_at=to_storage_time(now),
                    )
                )
            run = session.get(IngestionRunRow, run_id)
            serialized_rows = json.loads(canonical_json(report.rows))
            serialized_report = json.loads(canonical_json(report.model_dump(exclude={"rows"})))
            if run is None:
                session.add(
                    IngestionRunRow(
                        id=run_id,
                        source_file_id=source_file_id,
                        source_type=source_type,
                        mapping_version=mapping_version,
                        validation_status="validated" if report.valid else "rejected",
                        validation_report=serialized_report,
                        staged_rows=serialized_rows,
                        idempotency_key=None,
                        created_at=to_storage_time(now),
                        committed_at=None,
                    )
                )
        return run_id, report

    def import_dataset(
        self,
        files: Mapping[str, Path],
        *,
        mapping_version: str = "dataset-import-v1",
        field_mappings: Mapping[str, dict[str, str]] | None = None,
        default_data_origin: str = "source",
        default_business_timestamp: str | None = None,
    ) -> dict[str, Any]:
        """Replace the whole business dataset with 8 CSV files, all or nothing.

        1. Every file is mapped and validated first; if any is invalid nothing is written.
        2. One transaction clears the business tables and commits all 8 files in order.
           A cross-file problem (e.g. an order for an unknown SKU) rolls everything back.
        """

        missing = [name for name in DATASET_FILE_ORDER if name not in files]
        unknown = sorted(set(files) - set(DATASET_FILE_ORDER))
        if missing or unknown:
            raise ValueError(
                f"a dataset needs exactly these files; missing={missing}, unknown={unknown}"
            )

        batch_id = str(uuid.uuid4())
        runs: dict[str, str] = {}
        report: dict[str, Any] = {}
        for name in DATASET_FILE_ORDER:
            inspection = inspect_csv(files[name])
            mapping = resolve_field_mapping(
                inspection.columns, name, (field_mappings or {}).get(name)
            )
            run_id, validation = self.validate_csv(
                files[name],
                name,
                mapping_version,
                field_mapping=mapping,
                default_data_origin=default_data_origin,
                default_business_timestamp=default_business_timestamp,
                batch_id=batch_id,
            )
            runs[name] = run_id
            report[name] = {
                "valid": validation.valid,
                "row_count": validation.row_count,
                "issues": [issue.model_dump(mode="json") for issue in validation.issues[:20]],
                "ignored_columns": sorted(set(inspection.columns) - set(mapping.values())),
            }
        if not all(item["valid"] for item in report.values()):
            return {"imported": False, "batch_id": batch_id, "files": report}

        with Session(self.engine) as session, session.begin():
            for table in BUSINESS_TABLES_CHILD_FIRST:
                session.execute(delete(table))
            for name in DATASET_FILE_ORDER:
                self._commit_run(session, runs[name], f"dataset:{batch_id}:{name}")
        return {"imported": True, "batch_id": batch_id, "files": report}

    def commit_ingestion(self, validated_run_id: str, idempotency_key: str) -> dict[str, Any]:
        with Session(self.engine) as session, session.begin():
            return self._commit_run(session, validated_run_id, idempotency_key)

    def _commit_run(
        self, session: Session, validated_run_id: str, idempotency_key: str
    ) -> dict[str, Any]:
        existing = session.scalar(
            select(IngestionRunRow).where(IngestionRunRow.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return {"ingestion_run_id": existing.id, "committed": False, "duplicate": True}
        run = session.get(IngestionRunRow, validated_run_id)
        if run is None:
            raise ValueError("ingestion run does not exist")
        if run.validation_status != "validated":
            raise ValueError("only a fully validated ingestion may be committed")
        if run.committed_at is not None:
            return {"ingestion_run_id": run.id, "committed": False, "duplicate": True}
        source = session.get(SourceFileRow, run.source_file_id)
        if source is None:
            raise RuntimeError("source file lineage is missing")
        now = datetime.now(UTC)
        for row in run.staged_rows:
            self._commit_row(session, run, source, row, now)
        run.idempotency_key = idempotency_key
        run.validation_status = "committed"
        run.committed_at = to_storage_time(now)
        return {
            "ingestion_run_id": run.id,
            "committed": True,
            "duplicate": False,
            "row_count": len(run.staged_rows),
        }

    def has_committed_ingestion(self, source_type: str, mapping_version: str) -> bool:
        """Check whether a versioned source contract has already populated Actual State."""

        with Session(self.engine) as session:
            return (
                session.scalar(
                    select(func.count())
                    .select_from(IngestionRunRow)
                    .where(
                        IngestionRunRow.source_type == source_type,
                        IngestionRunRow.mapping_version == mapping_version,
                        IngestionRunRow.committed_at.is_not(None),
                    )
                )
                or 0
            ) > 0

    def _lineage(
        self, run: IngestionRunRow, source: SourceFileRow, row: dict[str, Any], now: datetime
    ) -> dict[str, Any]:
        timestamp = (
            row.get("business_timestamp") or row.get("order_date") or row.get("effective_at")
        )
        if timestamp is None:
            timestamp = now
        if isinstance(timestamp, str):
            timestamp = datetime.fromisoformat(timestamp)
        if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
            raise ValueError("lineage timestamp must be timezone-aware")
        return {
            "source_system": source.source_system,
            "source_file_id": source.id,
            "source_record_id": row["source_record_id"],
            "ingestion_run_id": run.id,
            "business_timestamp": to_storage_time(timestamp),
            "ingested_at": to_storage_time(now),
            "mapping_version": run.mapping_version,
            "validation_status": "valid",
            "data_origin": row["data_origin"],
        }

    def _commit_row(
        self,
        session: Session,
        run: IngestionRunRow,
        source: SourceFileRow,
        row: dict[str, Any],
        now: datetime,
    ) -> None:
        lineage = self._lineage(run, source, row, now)
        kind = run.source_type
        if kind == "customers":
            session.add(
                CustomerRow(
                    id=stable_id("customer", row["customer_number"]),
                    customer_number=row["customer_number"],
                    name=row["name"],
                    active=row["active"],
                    **lineage,
                )
            )
        elif kind == "suppliers":
            session.add(
                SupplierRow(
                    id=stable_id("supplier", row["supplier_number"]),
                    supplier_number=row["supplier_number"],
                    name=row["name"],
                    active=row["active"],
                    **lineage,
                )
            )
        elif kind == "items":
            session.add(
                ItemRow(
                    id=stable_id("item", row["sku"]),
                    sku=row["sku"],
                    name=row["name"],
                    standard_cost=Decimal(row["standard_cost"]),
                    list_price=Decimal(row["list_price"]),
                    reorder_point=Decimal(row["reorder_point"]),
                    active=row["active"],
                    **lineage,
                )
            )
        elif kind == "resources":
            session.add(
                ResourceRow(
                    id=stable_id("resource", row["resource_type"], row["node_id"]),
                    resource_type=row["resource_type"],
                    process_id=row["process_id"],
                    node_id=row["node_id"],
                    capacity_units=Decimal(row["capacity_units"]),
                    effective_at=to_storage_time(datetime.fromisoformat(row["effective_at"])),
                    **lineage,
                )
            )
        elif kind == "inventory":
            item_id = self._require_item(session, row["sku"])
            object_id = stable_id("inventory", row["sku"], row["warehouse"])
            session.add(
                InventoryPositionRow(
                    id=object_id,
                    item_id=item_id,
                    warehouse=row["warehouse"],
                    quantity=Decimal(row["quantity"]),
                    **lineage,
                )
            )
            self._add_event(
                session, run, source, row, now, object_id, "inventory", "inventory_opened"
            )
        elif kind == "opening_balances":
            object_id = stable_id("balance", row["account_code"])
            session.add(
                BalanceRow(
                    id=object_id,
                    account_code=row["account_code"],
                    amount=Decimal(row["amount"]),
                    currency=row["currency"],
                    **lineage,
                )
            )
            self._add_event(session, run, source, row, now, object_id, "balance", "balance_opened")
        elif kind in {"sales_orders", "purchase_orders"}:
            self._commit_order(session, run, source, row, now)
        else:
            raise ValueError(f"unsupported source type: {kind}")

    def _require_item(self, session: Session, sku: str) -> str:
        item_id = session.scalar(select(ItemRow.id).where(ItemRow.sku == sku))
        if item_id is None:
            raise ValueError(f"unknown SKU: {sku}")
        return item_id

    def _commit_order(
        self,
        session: Session,
        run: IngestionRunRow,
        source: SourceFileRow,
        row: dict[str, Any],
        now: datetime,
    ) -> None:
        is_sales = run.source_type == "sales_orders"
        party_column = "customer_number" if is_sales else "supplier_number"
        if is_sales:
            party_id = session.scalar(
                select(CustomerRow.id).where(CustomerRow.customer_number == row[party_column])
            )
        else:
            party_id = session.scalar(
                select(SupplierRow.id).where(SupplierRow.supplier_number == row[party_column])
            )
        if party_id is None:
            raise ValueError(f"unknown party: {row[party_column]}")
        self._require_item(session, row["sku"])
        object_type = "sales_order" if is_sales else "purchase_order"
        process_id = "order_to_cash" if is_sales else "procure_to_pay"
        price_field = "unit_price" if is_sales else "unit_cost"
        object_id = stable_id(object_type, row["order_number"])
        quantity = Decimal(row["quantity"])
        amount = quantity * Decimal(row[price_field])
        status = row["status"]
        node_map = status_to_node(is_sales=is_sales)
        if status not in node_map:
            raise ValueError(f"unsupported {object_type} status: {status!r}")
        session.add(
            BusinessObjectRow(
                id=object_id,
                object_number=row["order_number"],
                object_type=object_type,
                process_id=process_id,
                current_node_id=node_map[status],
                status=status,
                entered_node_at=to_storage_time(datetime.fromisoformat(row["order_date"])),
                amount=amount,
                quantity=quantity,
                priority=int(row["priority"]),
                state_type="actual",
                **self._lineage(run, source, row, now),
            )
        )
        self._add_event(
            session, run, source, row, now, object_id, object_type, f"{object_type}_imported"
        )

    def _add_event(
        self,
        session: Session,
        run: IngestionRunRow,
        source: SourceFileRow,
        row: dict[str, Any],
        now: datetime,
        object_id: str,
        object_type: str,
        event_type: str,
    ) -> None:
        event_id = stable_id("event", run.id, row["source_record_id"])
        session.add(
            BusinessEventRow(
                id=event_id,
                object_id=object_id,
                object_type=object_type,
                event_type=event_type,
                payload=row,
                state_type="actual",
                **self._lineage(run, source, row, now),
            )
        )


def commit_demo_files(service: CsvImporter, files: Iterable[tuple[str, Path]]) -> None:
    file_list = list(files)
    default_business_timestamp: str | None = None
    if file_list:
        manifest_path = file_list[0][1].parent / "SOURCE_MANIFEST.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            default_business_timestamp = manifest.get("transform", {}).get("target_as_of")
    for source_type, path in file_list:
        if service.has_committed_ingestion(source_type, "adventureworks-v1"):
            continue
        run_id, report = service.validate_csv(
            path,
            source_type,
            "adventureworks-v1",
            default_business_timestamp=default_business_timestamp,
        )
        if not report.valid:
            raise ValueError(f"invalid demo file {path}: {report.issues}")
        service.commit_ingestion(run_id, f"demo:{source_type}:{service.inspect_csv(path).sha256}")


def dataset_files(data_dir: Path) -> dict[str, Path]:
    return {name: data_dir / f"{name}.csv" for name in DATASET_FILE_ORDER}


def read_source_manifest(data_dir: Path) -> dict[str, Any]:
    path = data_dir / "SOURCE_MANIFEST.json"
    return dict(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else {}


def import_demo_dataset(engine: Engine, data_dir: Path) -> dict[str, Any]:
    """Replace the business tables with one of the bundled demo datasets."""

    manifest = read_source_manifest(data_dir)
    result = CsvImporter(engine, source_system=f"dataset:{data_dir.name}").import_dataset(
        dataset_files(data_dir),
        mapping_version="adventureworks-v1",
        default_business_timestamp=manifest.get("transform", {}).get("target_as_of"),
    )
    return {**result, "source_manifest": manifest}


def seed_dataset(
    engine: Engine,
    data_dir: Path,
    *,
    as_of: datetime | None = None,
    company_id: str = "SG-SME-001",
    source_system: str = "demo",
) -> SnapshotMeta:
    """Ingest a canonical 8-file CSV dataset idempotently and publish its first DataSnapshot."""

    commit_demo_files(
        CsvImporter(engine, source_system=source_system),
        dataset_files(data_dir).items(),
    )
    snapshots = SnapshotStore(engine)
    resolved_as_of = as_of if as_of is not None else snapshots.latest_business_timestamp()
    return snapshots.create_snapshot(resolved_as_of, company_id=company_id)
