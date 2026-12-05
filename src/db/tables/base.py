"""Declarative base plus the storage conventions every table writer follows."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import DeclarativeBase

NAMESPACE = uuid.UUID("02dd49ce-1c5f-4efc-9678-7ad4e30fbfc5")


class Base(DeclarativeBase):
    pass


def stable_id(*parts: object) -> str:
    """Deterministic UUID from its parts, so re-importing the same data yields the same IDs."""

    return str(uuid.uuid5(NAMESPACE, ":".join(str(part) for part in parts)))


def to_storage_time(value: datetime) -> datetime:
    """Normalize an aware timestamp to naive UTC for SQLite portability."""

    if value.tzinfo is None:
        raise ValueError("database timestamps must be timezone-aware")
    return value.astimezone(UTC).replace(tzinfo=None)


def from_storage_time(value: datetime) -> datetime:
    """Restore the UTC meaning of a timestamp read from SQLite."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
