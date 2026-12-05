"""Record types used *inside* the simulator (not the database, not the snapshot).

The simulator turns a ``DataSnapshot`` into mutable ``StateRecord``s, advances them,
and reports ``StateRecordChange``s / ``ActivityRunStatus`` in its checkpoints.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from domain.model_types import CanonicalModel, RecordKind, StateType


class StateRecord(CanonicalModel):
    """One addressable row in the simulator's working copy of the business."""

    record_id: str = Field(min_length=1)
    record_kind: RecordKind
    record_type: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    project_id: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)
    references: tuple[str, ...] = ()
    version: int = Field(default=1, gt=0)
    state_type: StateType = "simulated"


class StateRecordChange(CanonicalModel):
    record_id: str = Field(min_length=1)
    record_kind: RecordKind
    record_type: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    operation: Literal["created", "updated"]
    changed_fields: dict[str, Any] = Field(default_factory=dict)


class ActivityRunStatus(CanonicalModel):
    activity_id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    subject_record_id: str = Field(min_length=1)
    status: Literal["waiting", "running", "completed"]
