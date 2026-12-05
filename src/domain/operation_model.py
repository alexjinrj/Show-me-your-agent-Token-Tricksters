"""Process Model page: place every order on its YAML process node and measure each node.

Built in five stages from one snapshot (see ``OperationModel.from_snapshot``):
index stock and resource pools → turn orders into process objects → apply stock gates →
build a queue per node → summarize shared resource and inventory pools.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, cast

from domain.model_types import ProcessId
from domain.processes import ProcessDefinition, ProcessNodeDefinition
from domain.serialization import canonical_data, parse_datetime, to_decimal
from domain.simulation.process_runtime import RuntimeProcessCatalog
from domain.snapshot_models import DataSnapshot
from domain.snapshot_tables import records_of

StepStatus = Literal["completed", "queued", "blocked", "upcoming"]
WorkloadStatus = Literal["blocked", "bottleneck", "active", "flowing", "idle"]


def _duration_label(node: ProcessNodeDefinition) -> str:
    d = node.duration
    if d.kind == "fixed" and d.hours is not None:
        return f"{d.hours}h fixed"
    if d.kind == "parameter" and d.parameter:
        return f"param: {d.parameter}"
    if d.field:
        return f"until {d.field}"
    return d.kind


@dataclass(frozen=True)
class _Stock:
    """On-hand stock for one SKU, summed across warehouses."""

    sku: str
    item_name: str
    warehouse: str
    on_hand: Decimal
    reorder_point: Decimal


@dataclass
class _ResourcePool:
    """A staff/capacity role shared by every process node that names it."""

    capacity: Decimal = Decimal("0")
    nodes: list[str] = field(default_factory=list)
    work_hours: Decimal = Decimal("0")
    queued: int = 0
    blocked: int = 0


@dataclass
class ProcessObject:
    """A sales or purchase order sitting on one node of its YAML process."""

    object_id: str
    object_number: str
    object_type: Literal["sales_order", "purchase_order"]
    process_id: ProcessId
    current_node_id: str
    status: str
    sku: str
    item_name: str
    quantity: Decimal
    amount: Decimal
    priority: int
    entered_node_at: datetime
    order_date: str
    due_date: str
    party_id: str
    party_name: str
    data_origin: str
    linked_replenishment_pos: list[str] = field(default_factory=list)
    blocking_reason: str | None = None

    def is_terminally_completed(self, definition: ProcessDefinition) -> bool:
        return self.current_node_id in definition.terminal_activity_ids and self.status == "paid"

    def is_overdue(self, as_of: datetime) -> tuple[bool, Decimal]:
        due = parse_datetime(self.due_date)
        if due is None or self.status in {"paid", "shipped", "received"}:
            return False, Decimal("0")
        diff_hours = Decimal(str((as_of - due).total_seconds() / 3600))
        if diff_hours <= 0:
            return False, Decimal("0")
        return True, diff_hours.quantize(Decimal("0.1"))

    def step_statuses(self, definition: ProcessDefinition) -> dict[str, StepStatus]:
        activity_ids = [activity.id for activity in definition.activities]
        current_idx = (
            activity_ids.index(self.current_node_id) if self.current_node_id in activity_ids else 0
        )
        terminal_done = self.is_terminally_completed(definition)
        statuses: dict[str, StepStatus] = {}
        for idx, act_id in enumerate(activity_ids):
            if idx < current_idx or (idx == current_idx and terminal_done):
                statuses[act_id] = "completed"
            elif idx == current_idx:
                statuses[act_id] = "blocked" if self.blocking_reason else "queued"
            else:
                statuses[act_id] = "upcoming"
        return statuses


# --- stage 1: index master data ---------------------------------------------------------


def _names(snapshot: DataSnapshot, record_type: str, key: str) -> dict[str, str]:
    return {str(d[key]): str(d["name"]) for d in records_of(snapshot, record_type)}


def _stock_by_sku(snapshot: DataSnapshot) -> dict[str, _Stock]:
    items_by_id = {str(d["id"]): d for d in records_of(snapshot, "item")}
    stock: dict[str, _Stock] = {}
    for d in records_of(snapshot, "inventory"):
        item = items_by_id.get(str(d.get("item_id", "")), {})
        sku = str(item.get("sku", d.get("item_id", "")))
        prior = stock[sku].on_hand if sku in stock else Decimal("0")
        stock[sku] = _Stock(
            sku=sku,
            item_name=str(item.get("name", sku)),
            warehouse=str(d.get("warehouse", "")),
            on_hand=prior + to_decimal(d.get("quantity")),
            reorder_point=to_decimal(item.get("reorder_point")),
        )
    return stock


def _resource_pools(snapshot: DataSnapshot) -> dict[str, _ResourcePool]:
    pools: dict[str, _ResourcePool] = defaultdict(_ResourcePool)
    for d in records_of(snapshot, "resource"):
        pool = pools[str(d.get("resource_type", ""))]
        pool.capacity = max(pool.capacity, to_decimal(d.get("capacity_units")))
        node_ref = f"{d.get('process_id', '')}.{d.get('node_id', '')}"
        if node_ref not in pool.nodes:
            pool.nodes.append(node_ref)
    return dict(pools)


# --- stage 2: hydrate orders into process objects ---------------------------------------


def _process_object(
    d: dict[str, Any],
    *,
    is_sales: bool,
    as_of: datetime,
    party_names: dict[str, str],
    item_names: dict[str, str],
) -> ProcessObject:
    raw_details = d.get("details")
    details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
    sku = str(details.get("sku", ""))
    party = str(details.get("customer_number" if is_sales else "supplier_number", ""))
    return ProcessObject(
        object_id=str(d["id"]),
        object_number=str(d["object_number"]),
        object_type="sales_order" if is_sales else "purchase_order",
        process_id="order_to_cash" if is_sales else "procure_to_pay",
        current_node_id=str(
            d.get("current_node_id", "receive_order" if is_sales else "place_purchase_order")
        ),
        status=str(d.get("status", "open")),
        sku=sku,
        item_name=item_names.get(sku, sku),
        quantity=to_decimal(d.get("quantity")),
        amount=to_decimal(d.get("amount")),
        priority=int(d.get("priority", 0)),
        entered_node_at=parse_datetime(d.get("entered_node_at")) or as_of,
        order_date=str(details.get("order_date", "")),
        due_date=str(details.get("due_date", "")),
        party_id=party,
        party_name=party_names.get(party, party),
        data_origin=str(d.get("data_origin", "unknown")),
    )


# --- stage 3: stock gates ---------------------------------------------------------------


def _stock_gate_nodes(catalog: RuntimeProcessCatalog) -> set[str]:
    """Order-to-cash nodes that wait when stock is insufficient (declared in YAML)."""

    return {
        act.id
        for act in catalog.definition("order_to_cash").activities
        if any(op.wait_if_insufficient for op in act.operations)
    }


def _at_gate(order: ProcessObject, gate_nodes: set[str]) -> bool:
    return order.current_node_id in gate_nodes and order.status != "paid"


def _apply_stock_gates(
    sales: list[ProcessObject], stock: dict[str, _Stock], gate_nodes: set[str]
) -> None:
    """Allocate stock to gated orders by priority, then age; mark the rest as blocked."""

    remaining = {sku: s.on_hand for sku, s in stock.items()}
    waiting = sorted(
        (so for so in sales if _at_gate(so, gate_nodes)),
        key=lambda o: (-o.priority, o.entered_node_at, o.object_number),
    )
    for so in waiting:
        available = remaining.get(so.sku, Decimal("0"))
        if available >= so.quantity:
            remaining[so.sku] = available - so.quantity
            continue
        so.blocking_reason = (
            f"Stock gate shortfall on {so.sku}: need {so.quantity.normalize()}, "
            f"available {available.normalize()} (short {(so.quantity - available).normalize()})"
        )


# --- stage 4: per-node queues -----------------------------------------------------------


def _workload_status(
    *, blocked: int, backlog: int, queued: int, moved_on: int, drain_hours: Decimal | None
) -> WorkloadStatus:
    if blocked > 0:
        return "blocked"
    if backlog > 0 or (drain_hours is not None and drain_hours >= Decimal("4")):
        return "bottleneck"
    if queued > 0:
        return "active"
    return "flowing" if moved_on > 0 else "idle"


def _yaml_meta(node: ProcessNodeDefinition) -> dict[str, Any]:
    return {
        "inputs": [item.model_dump(mode="python") for item in node.inputs],
        "operations": [item.model_dump(mode="python") for item in node.operations],
        "financial_effects": [item.model_dump(mode="python") for item in node.financial_effects],
        "on_start": node.on_start.model_dump(mode="python") if node.on_start else None,
        "on_complete": node.on_complete.model_dump(mode="python"),
        "next": [item.model_dump(mode="python") for item in node.next],
        "operational_metrics": list(node.operational_metrics),
        "touches_inventory": any(op.target.startswith("inventory.") for op in node.operations),
        "has_stock_gate": any(op.wait_if_insufficient for op in node.operations),
    }


def _queued_entry(obj: ProcessObject, as_of: datetime) -> dict[str, Any]:
    overdue, overdue_hours = obj.is_overdue(as_of)
    return {
        "object_number": obj.object_number,
        "object_type": obj.object_type,
        "party_id": obj.party_id,
        "party_name": obj.party_name,
        "sku": obj.sku,
        "item_name": obj.item_name,
        "quantity": obj.quantity,
        "amount": obj.amount,
        "status": obj.status,
        "priority": obj.priority,
        "overdue": overdue,
        "overdue_hours": overdue_hours,
        "blocking_reason": obj.blocking_reason,
        "linked_pos": obj.linked_replenishment_pos,
    }


def _build_queue(
    defn: ProcessDefinition,
    step_idx: int,
    objects: list[ProcessObject],
    pools: dict[str, _ResourcePool],
    as_of: datetime,
) -> ActivityQueue:
    """Classify every object relative to one node: passed, completed here, or queued here."""

    node = defn.activities[step_idx]
    index_by_id = {act.id: idx for idx, act in enumerate(defn.activities)}
    passed = completed = backlog = blocked = 0
    queued: list[ProcessObject] = []
    for obj in objects:
        obj_idx = index_by_id.get(obj.current_node_id, 0)
        if obj_idx > step_idx:
            passed += 1
        elif obj_idx == step_idx:
            if obj.is_terminally_completed(defn):
                completed += 1
                continue
            backlog += obj.status == "backlog"
            blocked += obj.blocking_reason is not None
            queued.append(obj)

    pool = pools.get(node.resource or "")
    capacity = pool.capacity if pool else Decimal("0")
    duration = node.duration.hours if node.duration.kind == "fixed" else None
    work_hours = (
        (Decimal(len(queued)) * duration).quantize(Decimal("0.01"))
        if duration is not None
        else Decimal("0")
    )
    drain_hours = (
        (work_hours / capacity).quantize(Decimal("0.01"))
        if capacity > 0 and duration is not None
        else None
    )
    if pool is not None:
        pool.work_hours += work_hours
        pool.queued += len(queued)
        pool.blocked += blocked

    entries = sorted(
        (_queued_entry(obj, as_of) for obj in queued),
        key=lambda row: (-int(row["priority"]), str(row["object_number"])),
    )
    return ActivityQueue(
        process_id=defn.process_id,
        node_id=node.id,
        label=node.label,
        step_index=step_idx,
        resource_type=node.resource,
        capacity_units=capacity,
        duration_kind=node.duration.kind,
        duration_hours=duration,
        duration_label=_duration_label(node),
        passed_count=passed,
        completed_count=completed,
        backlog_count=backlog,
        blocked_count=blocked,
        queued_objects=entries,
        queued_quantity=sum((o.quantity for o in queued), Decimal("0")),
        queued_value_sgd=sum((o.amount for o in queued), Decimal("0")),
        required_work_hours=work_hours,
        estimated_drain_hours=drain_hours,
        workload_status=_workload_status(
            blocked=blocked,
            backlog=backlog,
            queued=len(queued),
            moved_on=passed + completed,
            drain_hours=drain_hours,
        ),
        yaml_meta=_yaml_meta(node),
    )


def _build_lane(
    defn: ProcessDefinition,
    objects: list[ProcessObject],
    pools: dict[str, _ResourcePool],
    as_of: datetime,
) -> dict[str, Any]:
    queues = [
        _build_queue(defn, step_idx, objects, pools, as_of).to_dict()
        for step_idx in range(len(defn.activities))
    ]
    return {
        "process_id": defn.process_id,
        "label": defn.label,
        "version": defn.version,
        "primary_object_type": defn.primary_object_type,
        "object_count": len(objects),
        "active_in_queues": sum(int(q["queue_depth"]) for q in queues),
        "completed_count": sum(int(q["completed_count"]) for q in queues),
        "blocked_count": sum(int(q["blocked_count"]) for q in queues),
        "queues": queues,
    }


# --- stage 5: shared pools --------------------------------------------------------------


def _serialize_pools(pools: dict[str, _ResourcePool]) -> list[dict[str, Any]]:
    return [
        {
            "resource_type": role,
            "capacity_units": pool.capacity,
            "assigned_nodes": pool.nodes,
            "queued_objects": pool.queued,
            "blocked_objects": pool.blocked,
            "queued_work_hours": pool.work_hours,
            "estimated_drain_hours": (
                (pool.work_hours / pool.capacity).quantize(Decimal("0.01"))
                if pool.capacity > 0
                else None
            ),
        }
        for role, pool in sorted(pools.items())
    ]


def _inventory_pool(
    sales: list[ProcessObject],
    purchases: list[ProcessObject],
    stock: dict[str, _Stock],
    gate_nodes: set[str],
) -> list[dict[str, Any]]:
    """Per SKU: stock on hand vs. demand waiting at the gate vs. replenishment on the way."""

    demand: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for so in sales:
        if _at_gate(so, gate_nodes):
            demand[so.sku] += so.quantity
    incoming: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    linked: dict[str, list[str]] = defaultdict(list)
    for po in purchases:
        linked[po.sku].append(po.object_number)
        if po.status in {"open", "ordered"}:
            incoming[po.sku] += po.quantity

    rows = []
    for sku in sorted(set(stock) | set(demand)):
        s = stock.get(sku)
        on_hand = s.on_hand if s else Decimal("0")
        reorder_point = s.reorder_point if s else Decimal("0")
        net_after = on_hand - demand[sku]
        status = "shortage" if net_after < 0 else "low" if on_hand <= reorder_point else "healthy"
        rows.append(
            {
                "sku": sku,
                "item_name": s.item_name if s else sku,
                "warehouse": s.warehouse if s else "",
                "on_hand": on_hand,
                "reorder_point": reorder_point,
                "queued_o2c_demand": demand[sku],
                "net_after_queue": net_after,
                "incoming_p2p_qty": incoming[sku],
                "linked_pos": linked.get(sku, []),
                "status": status,
            }
        )
    return rows


@dataclass
class ActivityQueue:
    """Operational workstation and live object queue for one YAML activity node."""

    process_id: ProcessId
    node_id: str
    label: str
    step_index: int
    resource_type: str | None
    capacity_units: Decimal
    duration_kind: str
    duration_hours: Decimal | None
    duration_label: str
    passed_count: int
    completed_count: int
    backlog_count: int
    blocked_count: int
    queued_objects: list[dict[str, Any]]
    queued_quantity: Decimal
    queued_value_sgd: Decimal
    required_work_hours: Decimal
    estimated_drain_hours: Decimal | None
    workload_status: WorkloadStatus
    yaml_meta: dict[str, Any]

    @property
    def queue_depth(self) -> int:
        return len(self.queued_objects)

    @property
    def entered_count(self) -> int:
        return self.passed_count + self.queue_depth + self.completed_count

    def to_dict(self) -> dict[str, Any]:
        return {
            "process_id": self.process_id,
            "node_id": self.node_id,
            "label": self.label,
            "step_index": self.step_index,
            "resource_type": self.resource_type,
            "capacity_units": self.capacity_units,
            "duration_kind": self.duration_kind,
            "duration_hours": self.duration_hours,
            "duration_label": self.duration_label,
            "passed_count": self.passed_count,
            "entered_count": self.entered_count,
            "queue_depth": self.queue_depth,
            "completed_count": self.completed_count,
            "backlog_count": self.backlog_count,
            "blocked_count": self.blocked_count,
            "queued_quantity": self.queued_quantity,
            "queued_value_sgd": self.queued_value_sgd,
            "required_work_hours": self.required_work_hours,
            "estimated_drain_hours": self.estimated_drain_hours,
            "workload_status": self.workload_status,
            "queued_objects": self.queued_objects,
            **self.yaml_meta,
        }


class OperationModel:
    """Where every order sits in its process right now, and what that means for each node."""

    def __init__(
        self,
        *,
        snapshot: DataSnapshot,
        catalog: RuntimeProcessCatalog,
        objects: list[ProcessObject],
        lanes: list[dict[str, Any]],
        resource_pools: list[dict[str, Any]],
        inventory_pool: list[dict[str, Any]],
    ) -> None:
        self.snapshot = snapshot
        self.catalog = catalog
        self.objects = objects
        self.lanes = lanes
        self.resource_pools = resource_pools
        self.inventory_pool = inventory_pool

    @classmethod
    def from_snapshot(
        cls, snapshot: DataSnapshot, catalog: RuntimeProcessCatalog
    ) -> OperationModel:
        as_of = snapshot.manifest.as_of_time
        stock = _stock_by_sku(snapshot)
        pools = _resource_pools(snapshot)
        item_names = _names(snapshot, "item", "sku")

        purchases = [
            _process_object(
                d,
                is_sales=False,
                as_of=as_of,
                party_names=_names(snapshot, "supplier", "supplier_number"),
                item_names=item_names,
            )
            for d in records_of(snapshot, "purchase_order")
        ]
        pos_by_sku: dict[str, list[str]] = defaultdict(list)
        for po in purchases:
            pos_by_sku[po.sku].append(po.object_number)
        sales = [
            _process_object(
                d,
                is_sales=True,
                as_of=as_of,
                party_names=_names(snapshot, "customer", "customer_number"),
                item_names=item_names,
            )
            for d in records_of(snapshot, "sales_order")
        ]
        for so in sales:
            so.linked_replenishment_pos = list(pos_by_sku.get(so.sku, []))

        gate_nodes = _stock_gate_nodes(catalog)
        _apply_stock_gates(sales, stock, gate_nodes)
        objects = purchases + sales
        lanes = [
            _build_lane(
                catalog.definitions[process_id],
                [obj for obj in objects if obj.process_id == process_id],
                pools,
                as_of,
            )
            for process_id in sorted(catalog.definitions)
        ]
        return cls(
            snapshot=snapshot,
            catalog=catalog,
            objects=objects,
            lanes=lanes,
            resource_pools=_serialize_pools(pools),
            inventory_pool=_inventory_pool(sales, purchases, stock, gate_nodes),
        )

    def to_dict(self) -> dict[str, Any]:
        serialized_objects: list[dict[str, Any]] = []
        active_in_queues = 0
        blocked_objects = 0
        completed_objects = 0
        for obj in sorted(self.objects, key=lambda o: (o.process_id, o.object_number)):
            defn = self.catalog.definition(obj.process_id)
            done = obj.is_terminally_completed(defn)
            if done:
                completed_objects += 1
            else:
                active_in_queues += 1
            if obj.blocking_reason:
                blocked_objects += 1
            is_over, overdue_hrs = obj.is_overdue(self.snapshot.manifest.as_of_time)
            serialized_objects.append(
                {
                    "object_id": obj.object_id,
                    "object_number": obj.object_number,
                    "object_type": obj.object_type,
                    "process_id": obj.process_id,
                    "current_node_id": obj.current_node_id,
                    "status": obj.status,
                    "completed": done,
                    "party_id": obj.party_id,
                    "party_name": obj.party_name,
                    "sku": obj.sku,
                    "item_name": obj.item_name,
                    "quantity": obj.quantity,
                    "amount": obj.amount,
                    "priority": obj.priority,
                    "order_date": obj.order_date,
                    "due_date": obj.due_date,
                    "overdue": is_over,
                    "overdue_hours": overdue_hrs,
                    "blocking_reason": obj.blocking_reason,
                    "linked_pos": obj.linked_replenishment_pos,
                    "step_statuses": obj.step_statuses(defn),
                }
            )

        all_queues = [q for lane in self.lanes for q in lane["queues"]]
        total_work = sum((to_decimal(q["required_work_hours"]) for q in all_queues), Decimal("0"))
        total_val = sum((to_decimal(q["queued_value_sgd"]) for q in all_queues), Decimal("0"))
        bottleneck_q = max(
            all_queues,
            key=lambda q: (int(q["blocked_count"]), int(q["queue_depth"])),
            default=None,
        )

        return cast(
            dict[str, Any],
            canonical_data(
                {
                    "schema_version": "operation-model-v1",
                    "snapshot_id": self.snapshot.manifest.snapshot_id,
                    "snapshot_hash": self.snapshot.manifest.content_hash,
                    "as_of_time": self.snapshot.manifest.as_of_time,
                    "process_catalog_hash": self.catalog.content_hash,
                    "version_label": self.catalog.version_label,
                    "summary": {
                        "total_objects": len(self.objects),
                        "active_in_queues": active_in_queues,
                        "blocked_objects": blocked_objects,
                        "completed_objects": completed_objects,
                        "total_queued_work_hours": total_work,
                        "total_queued_value_sgd": total_val,
                        "top_bottleneck": (
                            f"{bottleneck_q['process_id']}.{bottleneck_q['node_id']}"
                            if bottleneck_q and bottleneck_q["queue_depth"] > 0
                            else None
                        ),
                    },
                    "lanes": self.lanes,
                    "resource_pools": self.resource_pools,
                    "inventory_pool": self.inventory_pool,
                    "objects": serialized_objects,
                }
            ),
        )
