from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from db.models import (
    BalanceRow,
    BusinessEventRow,
    BusinessObjectRow,
    CustomerRow,
    IngestionRunRow,
    InventoryPositionRow,
    ItemRow,
    ResourceRow,
    SnapshotRecordRow,
    SourceFileRow,
    StateSnapshotRow,
    SupplierRow,
)
from domain.models import (
    DataSnapshot,
    EnterpriseState,
    ProcessId,
    SnapshotMeta,
    SnapshotRecord,
    StateRecord,
)
from domain.simulation.process_runtime import load_runtime_process_catalog
from domain.simulation.state import snapshot_to_state
from ingest.csv_ingestion import (
    SourceInspection,
    ValidationReport,
    inspect_csv,
    parse_and_validate,
    resolve_field_mapping,
)

NAMESPACE = uuid.UUID("02dd49ce-1c5f-4efc-9678-7ad4e30fbfc5")


def _id(*parts: object) -> str:
    return str(uuid.uuid5(NAMESPACE, ":".join(str(part) for part in parts)))


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"cannot encode {type(value)!r}")


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_json_default)


def _hash(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode()).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _to_storage_time(value: datetime) -> datetime:
    """Normalize an aware timestamp to naive UTC for SQLite portability."""
    if value.tzinfo is None:
        raise ValueError("database timestamps must be timezone-aware")
    return value.astimezone(UTC).replace(tzinfo=None)


def _from_storage_time(value: datetime) -> datetime:
    """Restore the UTC meaning of a timestamp read from SQLite."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _snapshot_value(value: object) -> object:
    if isinstance(value, datetime):
        return _from_storage_time(value)
    return value


class StateStore:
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
    ) -> tuple[str, ValidationReport]:
        inspection = inspect_csv(path)
        report = parse_and_validate(
            path,
            source_type,
            mapping_version,
            field_mapping=field_mapping,
            default_data_origin=default_data_origin,
            default_business_timestamp=default_business_timestamp,
        )
        now = _utcnow()
        source_file_id = _id("source-file", inspection.sha256)
        run_id = _id(
            "ingestion-run",
            inspection.sha256,
            source_type,
            mapping_version,
            _hash(report.rows),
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
                        created_at=_to_storage_time(now),
                    )
                )
            run = session.get(IngestionRunRow, run_id)
            serialized_rows = json.loads(_canonical_json(report.rows))
            serialized_report = json.loads(_canonical_json(report.model_dump(exclude={"rows"})))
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
                        created_at=_to_storage_time(now),
                        committed_at=None,
                    )
                )
        return run_id, report

    def import_csv(
        self,
        path: str | Path,
        *,
        source_type: str | None = None,
        mapping_version: str = "user-upload-v1",
        field_mapping: dict[str, str] | None = None,
        default_data_origin: str = "source",
        default_business_timestamp: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Inspect, map, validate and atomically commit one uploaded CSV."""

        inspection = inspect_csv(path)
        resolved_type = source_type or inspection.probable_source_type
        if resolved_type is None:
            raise ValueError(
                "source_type cannot be inferred; provide source_type and a canonical-to-uploaded "
                "field_mapping"
            )
        resolved_mapping = resolve_field_mapping(
            inspection.columns,
            resolved_type,
            field_mapping,
        )
        run_id, report = self.validate_csv(
            path,
            resolved_type,
            mapping_version,
            field_mapping=resolved_mapping,
            default_data_origin=default_data_origin,
            default_business_timestamp=default_business_timestamp,
        )
        result: dict[str, Any] = {
            "ingestion_run_id": run_id,
            "source_type": resolved_type,
            "mapping_version": mapping_version,
            "field_mapping": resolved_mapping,
            "ignored_columns": sorted(set(inspection.columns) - set(resolved_mapping.values())),
            "validation": report.model_dump(mode="json", exclude={"rows"}),
            "committed": False,
        }
        if not report.valid:
            return result
        key = idempotency_key or f"upload:{resolved_type}:{inspection.sha256}:{run_id}"
        result.update(self.commit_ingestion(run_id, key))
        return result

    def commit_ingestion(self, validated_run_id: str, idempotency_key: str) -> dict[str, Any]:
        with Session(self.engine) as session, session.begin():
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
            now = _utcnow()
            for row in run.staged_rows:
                self._commit_row(session, run, source, row, now)
            run.idempotency_key = idempotency_key
            run.validation_status = "committed"
            run.committed_at = _to_storage_time(now)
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
        timestamp = row.get("business_timestamp") or row.get("order_date") or row.get(
            "effective_at"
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
            "business_timestamp": _to_storage_time(timestamp),
            "ingested_at": _to_storage_time(now),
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
                    id=_id("customer", row["customer_number"]),
                    customer_number=row["customer_number"],
                    name=row["name"],
                    active=row["active"],
                    **lineage,
                )
            )
        elif kind == "suppliers":
            session.add(
                SupplierRow(
                    id=_id("supplier", row["supplier_number"]),
                    supplier_number=row["supplier_number"],
                    name=row["name"],
                    active=row["active"],
                    **lineage,
                )
            )
        elif kind == "items":
            session.add(
                ItemRow(
                    id=_id("item", row["sku"]),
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
                    id=_id("resource", row["resource_type"], row["node_id"]),
                    resource_type=row["resource_type"],
                    process_id=row["process_id"],
                    node_id=row["node_id"],
                    capacity_units=Decimal(row["capacity_units"]),
                    effective_at=_to_storage_time(datetime.fromisoformat(row["effective_at"])),
                    **lineage,
                )
            )
        elif kind == "inventory":
            item_id = self._require_item(session, row["sku"])
            object_id = _id("inventory", row["sku"], row["warehouse"])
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
            object_id = _id("balance", row["account_code"])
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
        object_id = _id(object_type, row["order_number"])
        quantity = Decimal(row["quantity"])
        amount = quantity * Decimal(row[price_field])
        status = row["status"]
        sales_node_map = {
            "open": "receive_order",
            "credit_review": "review_credit",
            "approved": "approve_order",
            "backlog": "allocate_inventory",
            "picking": "pick_and_pack",
            "shipped": "ship_goods",
            "invoiced": "record_customer_invoice",
            "paid": "collect_customer_payment",
        }
        purchase_node_map = {
            "evaluating": "evaluate_reorder",
            "open": "place_purchase_order",
            "ordered": "wait_for_supplier_delivery",
            "received": "receive_goods",
            "invoiced": "record_supplier_invoice",
            "paid": "pay_supplier",
        }
        node_map = sales_node_map if is_sales else purchase_node_map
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
                entered_node_at=_to_storage_time(datetime.fromisoformat(row["order_date"])),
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
        event_id = _id("event", run.id, row["source_record_id"])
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

    def actual_state_hash(self) -> str:
        return _hash(self._snapshot_content())

    def get_enterprise_state(
        self,
        as_of_time: datetime,
        company_id: str = "SG-SME-001",
    ) -> EnterpriseState:
        """Build the canonical state document without persisting a separate snapshot."""

        if as_of_time.tzinfo is None:
            raise ValueError("as_of_time must be timezone-aware")
        normalized = _from_storage_time(_to_storage_time(as_of_time))
        serialized = self._snapshot_content(normalized)
        content_hash = _hash(serialized)
        bundle = DataSnapshot(
            manifest=SnapshotMeta(
                snapshot_id=_id(
                    "enterprise-state", company_id, normalized.isoformat(), content_hash
                ),
                company_id=company_id,
                as_of_time=normalized,
                created_at=normalized,
                source_event_watermark=None,
                process_definition_versions={"order_to_cash": 2, "procure_to_pay": 2},
                content_hash=content_hash,
            ),
            records=tuple(
                SnapshotRecord(
                    record_type=record["record_type"],
                    record_key=record["record_key"],
                    data=record["data"],
                )
                for record in serialized
            ),
        )
        simulation_state = snapshot_to_state(bundle, require_simulation_readiness=False)
        actual_records = {
            record_id: record.model_copy(update={"state_type": "actual"}, deep=True)
            for record_id, record in simulation_state.records.items()
        }
        with Session(self.engine) as session:
            event_rows = session.scalars(
                select(BusinessEventRow)
                .where(BusinessEventRow.business_timestamp <= _to_storage_time(normalized))
                .order_by(BusinessEventRow.business_timestamp, BusinessEventRow.id)
            ).all()
            for row in event_rows:
                actual_records[row.id] = StateRecord(
                    record_id=row.id,
                    record_kind="event",
                    record_type=row.event_type,
                    project_id=company_id,
                    data={
                        "occurred_at": _from_storage_time(row.business_timestamp),
                        "source_system": row.source_system,
                        "source_record_id": row.source_record_id,
                        "mapping_version": row.mapping_version,
                        "data_origin": row.data_origin,
                        "semantic_status": "baseline",
                        "payload": json.loads(_canonical_json(row.payload)),
                    },
                    references=(row.object_id,),
                    state_type="actual",
                )
        process_catalog = load_runtime_process_catalog()
        return EnterpriseState(
            scope_id=bundle.manifest.snapshot_id,
            project_id=company_id,
            state_version=0,
            as_of_time=normalized,
            process_definition_hash=process_catalog.content_hash,
            records=actual_records,
            state_type="actual",
        )

    def _snapshot_content(self, as_of_time: datetime | None = None) -> list[dict[str, Any]]:
        lineage_fields = (
            "source_system",
            "source_file_id",
            "source_record_id",
            "ingestion_run_id",
            "business_timestamp",
            "mapping_version",
            "validation_status",
            "data_origin",
        )
        specs: list[tuple[str, type[Any], str, tuple[str, ...]]] = [
            (
                "customer",
                CustomerRow,
                "customer_number",
                ("customer_number", "name", "active") + lineage_fields,
            ),
            (
                "supplier",
                SupplierRow,
                "supplier_number",
                ("supplier_number", "name", "active") + lineage_fields,
            ),
            (
                "item",
                ItemRow,
                "sku",
                ("id", "sku", "name", "standard_cost", "list_price", "reorder_point", "active")
                + lineage_fields,
            ),
            (
                "resource",
                ResourceRow,
                "id",
                ("resource_type", "process_id", "node_id", "capacity_units", "effective_at")
                + lineage_fields,
            ),
            (
                "inventory",
                InventoryPositionRow,
                "id",
                ("item_id", "warehouse", "quantity") + lineage_fields,
            ),
            (
                "balance",
                BalanceRow,
                "account_code",
                ("account_code", "amount", "currency") + lineage_fields,
            ),
            (
                "business_object",
                BusinessObjectRow,
                "object_number",
                (
                    "id",
                    "object_number",
                    "object_type",
                    "process_id",
                    "current_node_id",
                    "status",
                    "entered_node_at",
                    "amount",
                    "quantity",
                    "priority",
                    "state_type",
                )
                + lineage_fields,
            ),
        ]
        records: list[dict[str, Any]] = []
        with Session(self.engine) as session:
            for record_type, model, key_name, fields in specs:
                statement = select(model)
                if as_of_time is not None and hasattr(model, "business_timestamp"):
                    statement = statement.where(
                        model.business_timestamp <= _to_storage_time(as_of_time)
                    )
                rows = session.scalars(statement).all()
                for row in rows:
                    records.append(
                        {
                            "record_type": record_type,
                            "record_key": str(getattr(row, key_name)),
                            "data": {
                                field: _snapshot_value(getattr(row, field)) for field in fields
                            },
                        }
                    )
            # A simulation must receive all pending-obligation facts through the
            # detached snapshot.  Keep the imported order payload beside the
            # business object rather than making the simulator query Actual State.
            event_statement = select(BusinessEventRow)
            if as_of_time is not None:
                event_statement = event_statement.where(
                    BusinessEventRow.business_timestamp <= _to_storage_time(as_of_time)
                )
            order_payloads = {
                row.object_id: json.loads(_canonical_json(row.payload))
                for row in session.scalars(event_statement).all()
                if row.object_type in {"sales_order", "purchase_order"}
            }
            for record in records:
                if record["record_type"] == "business_object":
                    record["data"]["details"] = order_payloads.get(record["data"]["id"], {})
        records.sort(key=lambda value: (value["record_type"], value["record_key"]))
        return cast(list[dict[str, Any]], json.loads(_canonical_json(records)))

    def create_snapshot(
        self, as_of_time: datetime, company_id: str = "SG-SME-001"
    ) -> SnapshotMeta:
        if as_of_time.tzinfo is None:
            raise ValueError("as_of_time must be timezone-aware")
        normalized_as_of_time = _to_storage_time(as_of_time)
        canonical_as_of_time = _from_storage_time(normalized_as_of_time)
        records = self._snapshot_content(canonical_as_of_time)
        content_hash = _hash(records)
        snapshot_id = _id("snapshot", company_id, canonical_as_of_time.isoformat(), content_hash)
        created_at = _utcnow()
        with Session(self.engine) as session, session.begin():
            existing = session.get(StateSnapshotRow, snapshot_id)
            if existing is None:
                watermark = session.scalar(select(func.max(BusinessEventRow.id)))
                snapshot = StateSnapshotRow(
                    id=snapshot_id,
                    company_id=company_id,
                    as_of_time=normalized_as_of_time,
                    created_at=_to_storage_time(created_at),
                    source_event_watermark=watermark,
                    process_definition_versions={"order_to_cash": 2, "procure_to_pay": 2},
                    content_hash=content_hash,
                )
                session.add(snapshot)
                session.flush()
                for record in records:
                    session.add(
                        SnapshotRecordRow(
                            id=_id(
                                "snapshot-record",
                                snapshot_id,
                                record["record_type"],
                                record["record_key"],
                            ),
                            snapshot_id=snapshot_id,
                            record_type=record["record_type"],
                            record_key=record["record_key"],
                            serialized_data=record["data"],
                        )
                    )
            else:
                created_at = _from_storage_time(existing.created_at)
        return self.load_snapshot(snapshot_id).manifest

    def load_snapshot(self, snapshot_id: str) -> DataSnapshot:
        with Session(self.engine) as session:
            snapshot = session.get(StateSnapshotRow, snapshot_id)
            if snapshot is None:
                raise ValueError("snapshot does not exist")
            rows = session.scalars(
                select(SnapshotRecordRow)
                .where(SnapshotRecordRow.snapshot_id == snapshot_id)
                .order_by(SnapshotRecordRow.record_type, SnapshotRecordRow.record_key)
            ).all()
            manifest = SnapshotMeta(
                snapshot_id=snapshot.id,
                company_id=snapshot.company_id,
                as_of_time=_from_storage_time(snapshot.as_of_time),
                created_at=_from_storage_time(snapshot.created_at),
                source_event_watermark=snapshot.source_event_watermark,
                process_definition_versions=cast(
                    dict[ProcessId, int], dict(snapshot.process_definition_versions)
                ),
                content_hash=snapshot.content_hash,
                state_type="actual",
            )
            record_data = tuple(
                SnapshotRecord(
                    record_type=row.record_type,
                    record_key=row.record_key,
                    data=json.loads(_canonical_json(row.serialized_data)),
                )
                for row in rows
            )
        return DataSnapshot(manifest=manifest, records=record_data)

    def latest_business_timestamp(self) -> datetime:
        """Return the latest timezone-aware UTC business timestamp across Actual State tables."""

        columns = (
            CustomerRow.business_timestamp,
            SupplierRow.business_timestamp,
            ItemRow.business_timestamp,
            InventoryPositionRow.business_timestamp,
            BalanceRow.business_timestamp,
            ResourceRow.effective_at,
            BusinessObjectRow.business_timestamp,
            BusinessEventRow.business_timestamp,
        )
        with Session(self.engine) as session:
            candidates = [
                _from_storage_time(value)
                for column in columns
                if (value := session.scalar(select(func.max(column)))) is not None
            ]
        return max(candidates) if candidates else _utcnow()

    def counts(self) -> dict[str, int]:
        models = {
            "customers": CustomerRow,
            "suppliers": SupplierRow,
            "items": ItemRow,
            "resources": ResourceRow,
            "inventory": InventoryPositionRow,
            "balances": BalanceRow,
            "business_events": BusinessEventRow,
            "business_objects": BusinessObjectRow,
        }
        with Session(self.engine) as session:
            return {
                name: session.scalar(select(func.count()).select_from(model)) or 0
                for name, model in models.items()
            }


def commit_demo_files(service: StateStore, files: Iterable[tuple[str, Path]]) -> None:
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


def seed_dataset(
    store: StateStore,
    data_dir: Path,
    *,
    as_of: datetime | None = None,
    company_id: str = "SG-SME-001",
) -> SnapshotMeta:
    """Ingest a canonical 8-file CSV dataset idempotently and return its DataSnapshot meta."""

    commit_demo_files(store, ((name, data_dir / f"{name}.csv") for name in DATASET_FILE_ORDER))
    resolved_as_of = as_of if as_of is not None else store.latest_business_timestamp()
    return store.create_snapshot(resolved_as_of, company_id=company_id)
