"""Publish and read DataSnapshots: the read side of the database.

``create_snapshot`` copies the business tables (as of a time) into an immutable, content-hashed
``DataSnapshot`` and stores it by ID; ``load_snapshot`` reads one back. Nothing here writes the
business tables; that is ``db.ingest``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from db.tables.base import from_storage_time, stable_id, to_storage_time
from db.tables.business import (
    BalanceRow,
    BusinessEventRow,
    BusinessObjectRow,
    CustomerRow,
    DatasetImportRow,
    InventoryPositionRow,
    ItemRow,
    ResourceRow,
    SupplierRow,
)
from db.tables.snapshots import SnapshotRecordRow, StateSnapshotRow
from domain.model_types import ProcessId
from domain.serialization import canonical_hash, canonical_json
from domain.snapshot.models import DataSnapshot, SnapshotMeta, SnapshotRecord


def _snapshot_value(value: object) -> object:
    if isinstance(value, datetime):
        return from_storage_time(value)
    return value


class SnapshotStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def actual_state_hash(self) -> str:
        return canonical_hash(self._snapshot_content())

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
                        model.business_timestamp <= to_storage_time(as_of_time)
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
                    BusinessEventRow.business_timestamp <= to_storage_time(as_of_time)
                )
            order_payloads = {
                row.object_id: json.loads(canonical_json(row.payload))
                for row in session.scalars(event_statement).all()
                if row.object_type in {"sales_order", "purchase_order"}
            }
            for record in records:
                if record["record_type"] == "business_object":
                    record["data"]["details"] = order_payloads.get(record["data"]["id"], {})
        records.sort(key=lambda value: (value["record_type"], value["record_key"]))
        return cast(list[dict[str, Any]], json.loads(canonical_json(records)))

    def create_snapshot(self, as_of_time: datetime, company_id: str = "SG-SME-001") -> SnapshotMeta:
        if as_of_time.tzinfo is None:
            raise ValueError("as_of_time must be timezone-aware")
        normalized_as_of_time = to_storage_time(as_of_time)
        canonical_as_of_time = from_storage_time(normalized_as_of_time)
        records = self._snapshot_content(canonical_as_of_time)
        content_hash = canonical_hash(records)
        snapshot_id = stable_id(
            "snapshot", company_id, canonical_as_of_time.isoformat(), content_hash
        )
        created_at = datetime.now(UTC)
        with Session(self.engine) as session, session.begin():
            existing = session.get(StateSnapshotRow, snapshot_id)
            if existing is None:
                watermark = session.scalar(select(func.max(BusinessEventRow.id)))
                snapshot = StateSnapshotRow(
                    id=snapshot_id,
                    company_id=company_id,
                    as_of_time=normalized_as_of_time,
                    created_at=to_storage_time(created_at),
                    source_event_watermark=watermark,
                    process_definition_versions={"order_to_cash": 2, "procure_to_pay": 2},
                    content_hash=content_hash,
                )
                session.add(snapshot)
                session.flush()
                for record in records:
                    session.add(
                        SnapshotRecordRow(
                            id=stable_id(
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
                created_at = from_storage_time(existing.created_at)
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
                as_of_time=from_storage_time(snapshot.as_of_time),
                created_at=from_storage_time(snapshot.created_at),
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
                    data=json.loads(canonical_json(row.serialized_data)),
                )
                for row in rows
            )
        return DataSnapshot(manifest=manifest, records=record_data)

    def current_dataset(self) -> dict[str, Any] | None:
        """Describe the dataset the business tables hold (the latest import), or None."""

        with Session(self.engine) as session:
            row = session.scalar(
                select(DatasetImportRow).order_by(DatasetImportRow.imported_at.desc()).limit(1)
            )
            if row is None:
                return None
            return {
                **row.manifest,
                "dataset": row.dataset,
                "batch_id": row.id,
                "imported_at": from_storage_time(row.imported_at).isoformat(),
                "row_counts": dict(row.row_counts),
            }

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
                from_storage_time(value)
                for column in columns
                if (value := session.scalar(select(func.max(column)))) is not None
            ]
        return max(candidates) if candidates else datetime.now(UTC)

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
