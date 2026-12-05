"""Published DataSnapshots: one header row plus one row per record, never updated."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from db.tables.base import Base


class StateSnapshotRow(Base):
    __tablename__ = "state_snapshots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    company_id: Mapped[str] = mapped_column(String(80))
    as_of_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    source_event_watermark: Mapped[str | None] = mapped_column(String(36))
    process_definition_versions: Mapped[dict[str, int]] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))


class SnapshotRecordRow(Base):
    __tablename__ = "snapshot_records"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("state_snapshots.id"))
    record_type: Mapped[str] = mapped_column(String(80))
    record_key: Mapped[str] = mapped_column(String(255))
    serialized_data: Mapped[dict[str, Any]] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("snapshot_id", "record_type", "record_key"),)
