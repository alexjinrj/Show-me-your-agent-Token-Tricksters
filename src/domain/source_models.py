from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import Field, model_validator

from domain.model_types import (
    AwareDatetime,
    CanonicalModel,
    DataOrigin,
    ObjectType,
    ProcessId,
    ResourceType,
    UUIDString,
)


class Lineage(CanonicalModel):
    source_system: str = Field(min_length=1)
    source_file_id: UUIDString
    source_record_id: str = Field(min_length=1)
    ingestion_run_id: UUIDString
    business_timestamp: AwareDatetime
    ingested_at: AwareDatetime
    mapping_version: str = Field(min_length=1)
    validation_status: Literal["valid"] = "valid"
    data_origin: DataOrigin


class Customer(Lineage):
    customer_id: UUIDString
    customer_number: str = Field(min_length=1)
    name: str = Field(min_length=1)
    active: bool
    state_type: Literal["actual"] = "actual"


class Supplier(Lineage):
    supplier_id: UUIDString
    supplier_number: str = Field(min_length=1)
    name: str = Field(min_length=1)
    active: bool
    state_type: Literal["actual"] = "actual"


class Item(Lineage):
    item_id: UUIDString
    sku: str = Field(min_length=1)
    name: str = Field(min_length=1)
    standard_cost: Decimal = Field(ge=0)
    list_price: Decimal = Field(ge=0)
    reorder_point: Decimal = Field(ge=0)
    active: bool
    state_type: Literal["actual"] = "actual"


class ResourceCapacity(Lineage):
    resource_id: UUIDString
    resource_type: ResourceType
    process_id: ProcessId
    node_id: str = Field(min_length=1)
    capacity_units: Decimal = Field(ge=0)
    effective_at: AwareDatetime
    state_type: Literal["actual"] = "actual"


class BusinessEvent(Lineage):
    event_id: UUIDString
    object_id: UUIDString
    object_type: ObjectType
    event_type: str = Field(min_length=1)
    payload: dict[str, Any]
    state_type: Literal["actual"] = "actual"


class BusinessObject(Lineage):
    object_id: UUIDString
    object_number: str = Field(min_length=1)
    object_type: Literal["sales_order", "purchase_order"]
    process_id: ProcessId
    current_node_id: str = Field(min_length=1)
    status: str = Field(min_length=1)
    entered_node_at: AwareDatetime
    amount: Decimal = Field(ge=0)
    quantity: Decimal = Field(gt=0)
    priority: int = Field(default=0, ge=0)
    state_type: Literal["actual"] = "actual"

    @model_validator(mode="after")
    def process_matches_object_type(self) -> BusinessObject:
        expected = {
            "sales_order": "order_to_cash",
            "purchase_order": "procure_to_pay",
        }
        if self.process_id != expected[self.object_type]:
            raise ValueError("process_id does not match object_type")
        return self
