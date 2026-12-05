"""DataSnapshot: the frozen, content-hashed view of the database that every reader uses.

Only ``db.snapshots.SnapshotStore.create_snapshot`` makes one. Readers (pages, simulations,
AI tools) get a snapshot or a ``SnapshotLoader`` and never a database handle.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field, field_validator

from domain.model_types import AwareDatetime, CanonicalModel, HashDigest, ProcessId, UUIDString
from domain.serialization import canonical_hash


class SnapshotRecord(CanonicalModel):
    record_type: str = Field(min_length=1)
    record_key: str = Field(min_length=1)
    data: dict[str, Any]


class SnapshotMeta(CanonicalModel):
    snapshot_id: UUIDString
    company_id: str = Field(min_length=1)
    as_of_time: AwareDatetime
    created_at: AwareDatetime
    source_event_watermark: str | None
    process_definition_versions: dict[ProcessId, int]
    content_hash: HashDigest
    state_type: Literal["actual"] = "actual"

    @field_validator("process_definition_versions")
    @classmethod
    def validate_process_versions(cls, value: dict[ProcessId, int]) -> dict[ProcessId, int]:
        required = {"order_to_cash", "procure_to_pay"}
        if set(value) != required:
            raise ValueError(f"must contain exactly these process IDs: {sorted(required)}")
        if any(version < 1 for version in value.values()):
            raise ValueError("process-definition versions must be positive integers")
        return value


class DataSnapshot(CanonicalModel):
    manifest: SnapshotMeta
    records: tuple[SnapshotRecord, ...]
    state_type: Literal["actual"] = "actual"

    @field_validator("records")
    @classmethod
    def sort_and_validate_records(
        cls, records: tuple[SnapshotRecord, ...]
    ) -> tuple[SnapshotRecord, ...]:
        ordered = tuple(sorted(records, key=lambda record: (record.record_type, record.record_key)))
        keys = [(record.record_type, record.record_key) for record in ordered]
        if len(keys) != len(set(keys)):
            raise ValueError("snapshot record keys must be unique within each record type")
        return ordered


SnapshotLoader = Callable[[str], DataSnapshot]
"""Read-only access by ID: the only data access handed to readers such as AI tools."""


def snapshot_fingerprint(snapshot: DataSnapshot) -> str:
    """Hash of the in-memory snapshot. Equal before and after a run ⇒ the run changed nothing."""

    return canonical_hash(snapshot)
