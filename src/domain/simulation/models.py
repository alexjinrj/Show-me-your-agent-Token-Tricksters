"""Simulation data models.

* ``StateRecord`` / ``StateRecordChange`` / ``ActivityRunStatus``: the simulator's mutable
  working copy of the business (built from a ``DataSnapshot``) and what changed in it.
* ``ScenarioEvent`` / ``SimulationSession`` / ``SimulationRunResult``: what the user asks for
  and what a run returns.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import Field, model_validator

from domain.model_types import (
    AwareDatetime,
    CanonicalModel,
    HashDigest,
    ProcessId,
    RecordKind,
    ScenarioEventType,
    StateType,
    UUIDString,
    _default_process_versions,
)

# --- Simulator working copy --------------------------------------------------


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


# --- Scenarios and results ---------------------------------------------------


class ScenarioEvent(CanonicalModel):
    scenario_event_id: UUIDString | None = None
    event_type: ScenarioEventType
    effective_day: Decimal = Field(default=Decimal("0"), ge=0)
    effective_at: AwareDatetime | None = None
    payload: dict[str, Any]
    state_type: Literal["simulated"] = "simulated"

    @model_validator(mode="after")
    def validate_payload(self) -> ScenarioEvent:
        required = {
            "order_arrival": {"sku", "quantity"},
            "resource_capacity_changed": {"resource_type", "capacity_delta"},
            "supplier_delivery_delayed": set(),
            "inventory_replenishment": {"sku", "quantity"},
            "activity_duration_changed": {"process_id", "activity_id", "hours"},
            "process_parameter_changed": {"process_id", "parameter", "value"},
        }[self.event_type]
        missing = sorted(required - self.payload.keys())
        if missing:
            raise ValueError(f"{self.event_type} payload is missing: {missing}")
        if self.event_type == "order_arrival":
            try:
                quantity = Decimal(str(self.payload["quantity"]))
                unit_price = Decimal(str(self.payload.get("unit_price", "1")))
            except InvalidOperation as exc:
                raise ValueError("order arrival quantity and unit price must be numeric") from exc
            if not quantity.is_finite() or quantity <= 0:
                raise ValueError("order arrival quantity must be greater than zero")
            if not unit_price.is_finite() or unit_price <= 0:
                raise ValueError("order arrival unit price must be greater than zero")
            priority = self.payload.get("priority", 0)
            if not isinstance(priority, int) or isinstance(priority, bool) or priority < 0:
                raise ValueError("order arrival priority must be a nonnegative integer")
        if self.event_type == "inventory_replenishment":
            sku = str(self.payload["sku"]).strip()
            if not sku:
                raise ValueError("inventory replenishment SKU cannot be empty")
            try:
                quantity = Decimal(str(self.payload["quantity"]))
            except InvalidOperation as exc:
                raise ValueError("inventory replenishment quantity must be numeric") from exc
            if not quantity.is_finite() or quantity <= 0:
                raise ValueError("inventory replenishment quantity must be greater than zero")
        if self.event_type in {"activity_duration_changed", "process_parameter_changed"}:
            key = "hours" if self.event_type == "activity_duration_changed" else "value"
            try:
                number = Decimal(str(self.payload[key]))
            except InvalidOperation as exc:
                raise ValueError(f"{self.event_type} {key} must be numeric") from exc
            if not number.is_finite() or number <= 0 or number > Decimal("8760"):
                raise ValueError(f"{self.event_type} {key} must be between 0 and 8760 hours")
        if self.event_type == "resource_capacity_changed":
            delta = self.payload["capacity_delta"]
            if not isinstance(delta, int) or isinstance(delta, bool) or delta == 0:
                raise ValueError("capacity_delta must be a non-zero integer")
        if self.event_type == "supplier_delivery_delayed":
            delay_key = "days_delta" if "days_delta" in self.payload else "delay_days"
            if delay_key not in self.payload:
                raise ValueError("supplier_delivery_delayed payload requires days_delta")
            try:
                delta_days = Decimal(str(self.payload[delay_key]))
            except InvalidOperation as exc:
                raise ValueError("days_delta must be numeric") from exc
            if not delta_days.is_finite() or delta_days == 0:
                raise ValueError("days_delta must be a non-zero finite number")
        return self


class AccountingLine(CanonicalModel):
    account: str = Field(min_length=1)
    debit: Decimal = Field(default=Decimal("0"), ge=0)
    credit: Decimal = Field(default=Decimal("0"), ge=0)


class AccountingImpact(CanonicalModel):
    event_type: str
    object_id: str
    simulated_hour: Decimal
    lines: tuple[AccountingLine, ...]


class SimulationTraceEvent(CanonicalModel):
    sequence: int
    simulated_hour: Decimal
    event_type: str = Field(min_length=1)
    object_id: str
    process_id: str
    occurred_at: AwareDatetime | None = None
    node_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    state_type: Literal["simulated"] = "simulated"


class SimulationMetrics(CanonicalModel):
    ending_backlog: int
    average_waiting_hours: Decimal = Decimal("0")
    fulfilment_rate: Decimal = Decimal("0")
    resource_utilization: dict[str, Decimal] = Field(default_factory=dict)
    stockout_count: int = 0
    ending_inventory_quantity: Decimal = Decimal("0")
    ending_inventory_value: Decimal = Decimal("0")
    revenue: Decimal = Decimal("0")
    cost_of_goods_sold: Decimal = Decimal("0")
    gross_profit: Decimal = Decimal("0")
    accounts_receivable: Decimal = Decimal("0")
    accounts_payable: Decimal = Decimal("0")
    ending_cash: Decimal = Decimal("0")
    minimum_cash: Decimal = Decimal("0")


class SimulationCheckpoint(CanonicalModel):
    day: int = Field(ge=0)
    simulated_hour: Decimal = Field(ge=0)
    state_version: int = Field(ge=0)
    changes: tuple[StateRecordChange, ...] = ()
    new_event_record_ids: tuple[str, ...] = ()
    active_activities: tuple[ActivityRunStatus, ...] = ()
    state_hash: HashDigest


class NodeTimelineCounts(CanonicalModel):
    queued: int = 0
    in_progress: int = 0
    blocked: int = 0
    completed_today: int = 0


class PoolTimelineStatus(CanonicalModel):
    capacity: int = 0
    busy: int = 0


class InventoryTimelineSummary(CanonicalModel):
    shortage: int = 0
    low: int = 0
    healthy: int = 0
    total_on_hand: Decimal = Decimal("0")


class NodeTimelineEntry(CanonicalModel):
    day: int = Field(ge=0)
    nodes: dict[str, NodeTimelineCounts] = Field(default_factory=dict)
    pools: dict[str, PoolTimelineStatus] = Field(default_factory=dict)
    inventory: InventoryTimelineSummary = Field(default_factory=InventoryTimelineSummary)


class SimulationRunResult(CanonicalModel):
    simulation_run_id: UUIDString
    simulation_session_id: UUIDString | None = None
    status: Literal["completed"] = "completed"
    state_type: Literal["simulated"] = "simulated"
    snapshot_hash: HashDigest
    process_definition_version: str = ""
    process_definition_versions: dict[ProcessId, int] = Field(
        default_factory=_default_process_versions
    )
    process_definition_hash: HashDigest
    scenario_event_hash: HashDigest
    horizon_days: int = Field(gt=0)
    random_seed: int
    result_hash: HashDigest
    summary_metrics: SimulationMetrics
    event_trace: tuple[SimulationTraceEvent, ...]
    accounting_impacts: tuple[AccountingImpact, ...] = ()
    checkpoints: tuple[SimulationCheckpoint, ...] = ()
    node_timeline: tuple[NodeTimelineEntry, ...] = ()


class SimulationSession(CanonicalModel):
    simulation_session_id: UUIDString
    base_snapshot_id: UUIDString
    name: str = Field(min_length=1)
    description: str = ""
    parent_session_id: UUIDString | None = None
    scenario_events: tuple[ScenarioEvent, ...] = ()
    state_type: Literal["simulated"] = "simulated"
