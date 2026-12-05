"""Business tables (the company's current state) and their import lineage.

Written only by ``db.ingest.importer`` (whole-dataset CSV import).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from db.tables.base import Base


class SourceFileRow(Base):
    __tablename__ = "source_files"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_system: Mapped[str] = mapped_column(String(100))
    file_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    row_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IngestionRunRow(Base):
    __tablename__ = "ingestion_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_file_id: Mapped[str] = mapped_column(ForeignKey("source_files.id"))
    source_type: Mapped[str] = mapped_column(String(50))
    mapping_version: Mapped[str] = mapped_column(String(50))
    validation_status: Mapped[str] = mapped_column(String(20))
    validation_report: Mapped[dict[str, Any]] = mapped_column(JSON)
    staged_rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DatasetImportRow(Base):
    """One row per successful whole-dataset import: which dataset the business tables hold."""

    __tablename__ = "dataset_imports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)  # the import batch_id
    dataset: Mapped[str] = mapped_column(String(255))
    source_system: Mapped[str] = mapped_column(String(100))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    row_counts: Mapped[dict[str, int]] = mapped_column(JSON)
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LineageMixin:
    source_system: Mapped[str] = mapped_column(String(100))
    source_file_id: Mapped[str] = mapped_column(ForeignKey("source_files.id"))
    source_record_id: Mapped[str] = mapped_column(String(255))
    ingestion_run_id: Mapped[str] = mapped_column(ForeignKey("ingestion_runs.id"))
    business_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    mapping_version: Mapped[str] = mapped_column(String(50))
    validation_status: Mapped[str] = mapped_column(String(20), default="valid")
    data_origin: Mapped[str] = mapped_column(String(20))


class CustomerRow(LineageMixin, Base):
    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    customer_number: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(Boolean)


class SupplierRow(LineageMixin, Base):
    __tablename__ = "suppliers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    supplier_number: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(Boolean)


class ItemRow(LineageMixin, Base):
    __tablename__ = "items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    sku: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(255))
    standard_cost: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    list_price: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    reorder_point: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    active: Mapped[bool] = mapped_column(Boolean)


class ResourceRow(LineageMixin, Base):
    __tablename__ = "resources"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    resource_type: Mapped[str] = mapped_column(String(80))
    process_id: Mapped[str] = mapped_column(String(80))
    node_id: Mapped[str] = mapped_column(String(80))
    capacity_units: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InventoryPositionRow(LineageMixin, Base):
    __tablename__ = "inventory_positions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("items.id"))
    warehouse: Mapped[str] = mapped_column(String(80))
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    __table_args__ = (UniqueConstraint("item_id", "warehouse"),)


class BalanceRow(LineageMixin, Base):
    __tablename__ = "balances"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_code: Mapped[str] = mapped_column(String(80), unique=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    currency: Mapped[str] = mapped_column(String(3))


class BusinessEventRow(LineageMixin, Base):
    __tablename__ = "business_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    object_id: Mapped[str] = mapped_column(String(36))
    object_type: Mapped[str] = mapped_column(String(30))
    event_type: Mapped[str] = mapped_column(String(80))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    state_type: Mapped[str] = mapped_column(String(10), default="actual")


class BusinessObjectRow(LineageMixin, Base):
    __tablename__ = "business_objects"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    object_number: Mapped[str] = mapped_column(String(80), unique=True)
    object_type: Mapped[str] = mapped_column(String(30))
    process_id: Mapped[str] = mapped_column(String(80))
    current_node_id: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(40))
    entered_node_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    priority: Mapped[int] = mapped_column(Integer)
    state_type: Mapped[str] = mapped_column(String(10), default="actual")
