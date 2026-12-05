from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _validate_uuid_string(value: str) -> str:
    try:
        UUID(value)
    except ValueError as exc:
        raise ValueError("must be a valid UUID string") from exc
    return value


def _validate_aware_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("must include a timezone offset")
    return value


type UUIDString = Annotated[str, AfterValidator(_validate_uuid_string)]
type AwareDatetime = Annotated[datetime, AfterValidator(_validate_aware_datetime)]
type HashDigest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
StateType = Literal["actual", "simulated"]
RecordKind = Literal["object", "event", "activity_run"]
DataOrigin = Literal["source", "derived", "synthetic"]
ProcessId = Literal["order_to_cash", "procure_to_pay"]
ObjectType = Literal["sales_order", "purchase_order", "inventory", "balance"]
ResourceType = Literal[
    "sales_staff",
    "finance_staff",
    "warehouse_staff",
    "inventory_planner",
    "procurement_staff",
    "purchasing_staff",
    "supplier_capacity",
]
ScenarioEventType = Literal[
    "order_arrival",
    "resource_capacity_changed",
    "supplier_delivery_delayed",
    "inventory_replenishment",
    "activity_duration_changed",
    "process_parameter_changed",
]
type MetricValue = int | Decimal


def _default_process_versions() -> dict[ProcessId, int]:
    return {"order_to_cash": 2, "procure_to_pay": 2}


class CanonicalModel(BaseModel):
    """Immutable base class for values crossing workstream boundaries."""

    model_config = ConfigDict(frozen=True, extra="forbid")
