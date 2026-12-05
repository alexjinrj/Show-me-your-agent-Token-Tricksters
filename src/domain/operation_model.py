"""Pure OOP Process Operation Model hydrated from an immutable DataSnapshot."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, cast

from domain.models import DataSnapshot, ProcessId
from domain.processes import ProcessDefinition, ProcessNodeDefinition
from domain.serialization import canonical_data
from domain.simulation.process_runtime import RuntimeProcessCatalog

StepStatus = Literal["completed", "queued", "blocked", "upcoming"]
WorkloadStatus = Literal["blocked", "bottleneck", "active", "flowing", "idle"]


def _dec(value: Any) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


def _dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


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
class CustomerObject:
    customer_number: str
    name: str
    active: bool


@dataclass(frozen=True)
class SupplierObject:
    supplier_number: str
    name: str
    active: bool


@dataclass(frozen=True)
class ItemObject:
    id: str
    sku: str
    name: str
    standard_cost: Decimal
    list_price: Decimal
    reorder_point: Decimal
    active: bool


@dataclass(frozen=True)
class InventoryObject:
    sku: str
    item_name: str
    warehouse: str
    quantity_on_hand: Decimal
    reorder_point: Decimal
    standard_cost: Decimal


@dataclass(frozen=True)
class ResourcePoolObject:
    resource_type: str
    capacity_units: Decimal
    assigned_nodes: tuple[str, ...]


@dataclass
class ProcessObject:
    """Base OOP business object flowing through a YAML process definition."""

    object_id: str
    object_number: str
    object_type: Literal["sales_order", "purchase_order"]
    process_id: ProcessId
    current_node_id: str
    status: str
    sku: str
    quantity: Decimal
    amount: Decimal
    priority: int
    entered_node_at: datetime
    order_date: str
    due_date: str
    party_id: str
    party_name: str
    data_origin: str
    item: ItemObject | None = None
    inventory: InventoryObject | None = None
    linked_replenishment_pos: list[str] = field(default_factory=list)
    blocking_reason: str | None = None

    def is_terminally_completed(self, definition: ProcessDefinition) -> bool:
        return self.current_node_id in definition.terminal_activity_ids and self.status == "paid"

    def is_overdue(self, as_of: datetime) -> tuple[bool, Decimal]:
        due = _dt(self.due_date)
        if due is None or self.status in {"paid", "shipped", "received"}:
            return False, Decimal("0")
        diff_hours = Decimal(str((as_of - due).total_seconds() / 3600))
        if diff_hours <= 0:
            return False, Decimal("0")
        return True, diff_hours.quantize(Decimal("0.1"))

    def step_statuses(
        self,
        definition: ProcessDefinition,
    ) -> dict[str, StepStatus]:
        activity_ids = [activity.id for activity in definition.activities]
        try:
            current_idx = activity_ids.index(self.current_node_id)
        except ValueError:
            current_idx = 0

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


@dataclass
class SalesOrderObject(ProcessObject):
    """Order-to-Cash OOP entity linked to Customer, Item, Inventory, and replenishment POs."""


@dataclass
class PurchaseOrderObject(ProcessObject):
    """Procure-to-Pay OOP entity linked to Supplier, Item, and Inventory."""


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
    """Hydrated OOP process model connecting uploaded tables, YAML flows, and node queues."""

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
        cls,
        snapshot: DataSnapshot,
        catalog: RuntimeProcessCatalog,
    ) -> OperationModel:
        customers: dict[str, CustomerObject] = {}
        suppliers: dict[str, SupplierObject] = {}
        items_by_id: dict[str, ItemObject] = {}
        items_by_sku: dict[str, ItemObject] = {}
        inventories_by_sku: dict[str, InventoryObject] = {}
        resource_capacities: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        resource_nodes: dict[str, list[str]] = defaultdict(list)

        sales_records: list[dict[str, Any]] = []
        po_records: list[dict[str, Any]] = []

        for rec in snapshot.records:
            d = rec.data
            if rec.record_type == "customer":
                cnum = str(d["customer_number"])
                customers[cnum] = CustomerObject(
                    customer_number=cnum,
                    name=str(d["name"]),
                    active=bool(d.get("active", True)),
                )
            elif rec.record_type == "supplier":
                snum = str(d["supplier_number"])
                suppliers[snum] = SupplierObject(
                    supplier_number=snum,
                    name=str(d["name"]),
                    active=bool(d.get("active", True)),
                )
            elif rec.record_type == "item":
                item = ItemObject(
                    id=str(d["id"]),
                    sku=str(d["sku"]),
                    name=str(d["name"]),
                    standard_cost=_dec(d.get("standard_cost")),
                    list_price=_dec(d.get("list_price")),
                    reorder_point=_dec(d.get("reorder_point")),
                    active=bool(d.get("active", True)),
                )
                items_by_id[item.id] = item
                items_by_sku[item.sku] = item
            elif rec.record_type == "resource":
                rtype = str(d.get("resource_type", ""))
                units = _dec(d.get("capacity_units"))
                if units > resource_capacities[rtype]:
                    resource_capacities[rtype] = units
                node_ref = f"{d.get('process_id', '')}.{d.get('node_id', '')}"
                if node_ref not in resource_nodes[rtype]:
                    resource_nodes[rtype].append(node_ref)
            elif rec.record_type == "business_object":
                if d.get("object_type") == "sales_order":
                    sales_records.append(d)
                elif d.get("object_type") == "purchase_order":
                    po_records.append(d)

        # Second pass for inventory so items_by_id is complete
        for rec in snapshot.records:
            if rec.record_type != "inventory":
                continue
            d = rec.data
            inv_item = items_by_id.get(str(d.get("item_id", "")))
            sku = inv_item.sku if inv_item else str(d.get("item_id", ""))
            existing = inventories_by_sku.get(sku)
            prior = existing.quantity_on_hand if existing else Decimal("0")
            qty = _dec(d.get("quantity")) + prior
            inventories_by_sku[sku] = InventoryObject(
                sku=sku,
                item_name=inv_item.name if inv_item else sku,
                warehouse=str(d.get("warehouse", "")),
                quantity_on_hand=qty,
                reorder_point=inv_item.reorder_point if inv_item else Decimal("0"),
                standard_cost=inv_item.standard_cost if inv_item else Decimal("0"),
            )

        # Hydrate PurchaseOrderObjects first so SalesOrderObjects can link incoming replenishment
        objects: list[ProcessObject] = []
        pos_by_sku: dict[str, list[PurchaseOrderObject]] = defaultdict(list)

        for d in po_records:
            raw_details = d.get("details")
            details: dict[str, Any] = raw_details if isinstance(raw_details, dict) else {}
            sku = str(details.get("sku", ""))
            supp_num = str(details.get("supplier_number", ""))
            supplier = suppliers.get(supp_num)
            entered = _dt(d.get("entered_node_at")) or snapshot.manifest.as_of_time
            po = PurchaseOrderObject(
                object_id=str(d["id"]),
                object_number=str(d["object_number"]),
                object_type="purchase_order",
                process_id="procure_to_pay",
                current_node_id=str(d.get("current_node_id", "place_purchase_order")),
                status=str(d.get("status", "open")),
                sku=sku,
                quantity=_dec(d.get("quantity")),
                amount=_dec(d.get("amount")),
                priority=int(d.get("priority", 0)),
                entered_node_at=entered,
                order_date=str(details.get("order_date", "")),
                due_date=str(details.get("due_date", "")),
                party_id=supp_num,
                party_name=supplier.name if supplier else supp_num,
                data_origin=str(d.get("data_origin", "unknown")),
                item=items_by_sku.get(sku),
                inventory=inventories_by_sku.get(sku),
            )
            objects.append(po)
            pos_by_sku[sku].append(po)

        # Hydrate SalesOrderObjects and compute stock-gate blocking reasons
        stock_gate_nodes: dict[ProcessId, set[str]] = defaultdict(set)
        for proc_id, defn in catalog.definitions.items():
            for act in defn.activities:
                if any(op.wait_if_insufficient for op in act.operations):
                    stock_gate_nodes[proc_id].add(act.id)

        # Track cumulative queued demand at stock gates per SKU (in priority order)
        sales_objects: list[SalesOrderObject] = []
        for d in sales_records:
            raw_details = d.get("details")
            details = raw_details if isinstance(raw_details, dict) else {}
            sku = str(details.get("sku", ""))
            cust_num = str(details.get("customer_number", ""))
            customer = customers.get(cust_num)
            entered = _dt(d.get("entered_node_at")) or snapshot.manifest.as_of_time
            linked_pos = [po.object_number for po in pos_by_sku.get(sku, [])]
            so = SalesOrderObject(
                object_id=str(d["id"]),
                object_number=str(d["object_number"]),
                object_type="sales_order",
                process_id="order_to_cash",
                current_node_id=str(d.get("current_node_id", "receive_order")),
                status=str(d.get("status", "open")),
                sku=sku,
                quantity=_dec(d.get("quantity")),
                amount=_dec(d.get("amount")),
                priority=int(d.get("priority", 0)),
                entered_node_at=entered,
                order_date=str(details.get("order_date", "")),
                due_date=str(details.get("due_date", "")),
                party_id=cust_num,
                party_name=customer.name if customer else cust_num,
                data_origin=str(d.get("data_origin", "unknown")),
                item=items_by_sku.get(sku),
                inventory=inventories_by_sku.get(sku),
                linked_replenishment_pos=linked_pos,
            )
            sales_objects.append(so)

        # Evaluate stock gate constraints (highest priority / earliest order first)
        remaining_stock: dict[str, Decimal] = {
            sku: inv.quantity_on_hand for sku, inv in inventories_by_sku.items()
        }
        gate_candidates = sorted(
            [
                so
                for so in sales_objects
                if so.current_node_id in stock_gate_nodes["order_to_cash"]
                and so.status != "paid"
            ],
            key=lambda o: (-o.priority, o.entered_node_at, o.object_number),
        )
        for so in gate_candidates:
            avail = remaining_stock.get(so.sku, Decimal("0"))
            if avail < so.quantity:
                shortfall = so.quantity - avail
                so.blocking_reason = (
                    f"Stock gate shortfall on {so.sku}: need {so.quantity.normalize()}, "
                    f"available {avail.normalize()} (short {shortfall.normalize()})"
                )
            else:
                remaining_stock[so.sku] = avail - so.quantity

        objects.extend(sales_objects)

        # Build per-node ActivityQueues across every YAML process
        as_of = snapshot.manifest.as_of_time
        lanes: list[dict[str, Any]] = []
        pool_work_hours: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        pool_queued_count: dict[str, int] = defaultdict(int)
        pool_blocked_count: dict[str, int] = defaultdict(int)

        for process_id in sorted(catalog.definitions):
            defn = catalog.definitions[process_id]
            proc_objects = [obj for obj in objects if obj.process_id == process_id]
            activity_ids = [act.id for act in defn.activities]
            index_by_id = {act_id: idx for idx, act_id in enumerate(activity_ids)}

            queues: list[dict[str, Any]] = []
            for step_idx, node in enumerate(defn.activities):
                passed_count = 0
                completed_count = 0
                backlog_count = 0
                blocked_count = 0
                queued_objs: list[dict[str, Any]] = []
                queued_qty = Decimal("0")
                queued_val = Decimal("0")

                for obj in proc_objects:
                    obj_idx = index_by_id.get(obj.current_node_id, 0)
                    if obj_idx > step_idx:
                        passed_count += 1
                    elif obj_idx == step_idx:
                        if obj.is_terminally_completed(defn):
                            completed_count += 1
                            continue
                        is_over, overdue_hrs = obj.is_overdue(as_of)
                        if obj.status == "backlog":
                            backlog_count += 1
                        if obj.blocking_reason:
                            blocked_count += 1
                        queued_qty += obj.quantity
                        queued_val += obj.amount
                        queued_objs.append(
                            {
                                "object_number": obj.object_number,
                                "object_type": obj.object_type,
                                "party_id": obj.party_id,
                                "party_name": obj.party_name,
                                "sku": obj.sku,
                                "item_name": obj.item.name if obj.item else obj.sku,
                                "quantity": obj.quantity,
                                "amount": obj.amount,
                                "status": obj.status,
                                "priority": obj.priority,
                                "overdue": is_over,
                                "overdue_hours": overdue_hrs,
                                "blocking_reason": obj.blocking_reason,
                                "linked_pos": obj.linked_replenishment_pos,
                            }
                        )

                queued_objs.sort(
                    key=lambda row: (-int(row["priority"]), str(row["object_number"]))
                )
                cap = resource_capacities.get(node.resource or "", Decimal("0"))
                dur_hours = (
                    node.duration.hours
                    if node.duration.kind == "fixed" and node.duration.hours is not None
                    else None
                )
                req_hours = (
                    (Decimal(len(queued_objs)) * dur_hours).quantize(Decimal("0.01"))
                    if dur_hours is not None
                    else Decimal("0")
                )
                drain_hours = (
                    (req_hours / cap).quantize(Decimal("0.01"))
                    if cap > 0 and dur_hours is not None
                    else None
                )

                if node.resource:
                    pool_work_hours[node.resource] += req_hours
                    pool_queued_count[node.resource] += len(queued_objs)
                    pool_blocked_count[node.resource] += blocked_count

                if blocked_count > 0:
                    workload_status: WorkloadStatus = "blocked"
                elif backlog_count > 0 or (drain_hours is not None and drain_hours >= Decimal("4")):
                    workload_status = "bottleneck"
                elif len(queued_objs) > 0:
                    workload_status = "active"
                elif passed_count > 0 or completed_count > 0:
                    workload_status = "flowing"
                else:
                    workload_status = "idle"

                yaml_meta = {
                    "inputs": [item.model_dump(mode="python") for item in node.inputs],
                    "operations": [item.model_dump(mode="python") for item in node.operations],
                    "financial_effects": [
                        item.model_dump(mode="python") for item in node.financial_effects
                    ],
                    "on_start": node.on_start.model_dump(mode="python") if node.on_start else None,
                    "on_complete": node.on_complete.model_dump(mode="python"),
                    "next": [item.model_dump(mode="python") for item in node.next],
                    "operational_metrics": list(node.operational_metrics),
                    "touches_inventory": any(
                        op.target.startswith("inventory.") for op in node.operations
                    ),
                    "has_stock_gate": any(op.wait_if_insufficient for op in node.operations),
                }

                queue = ActivityQueue(
                    process_id=process_id,
                    node_id=node.id,
                    label=node.label,
                    step_index=step_idx,
                    resource_type=node.resource,
                    capacity_units=cap,
                    duration_kind=node.duration.kind,
                    duration_hours=dur_hours,
                    duration_label=_duration_label(node),
                    passed_count=passed_count,
                    completed_count=completed_count,
                    backlog_count=backlog_count,
                    blocked_count=blocked_count,
                    queued_objects=queued_objs,
                    queued_quantity=queued_qty,
                    queued_value_sgd=queued_val,
                    required_work_hours=req_hours,
                    estimated_drain_hours=drain_hours,
                    workload_status=workload_status,
                    yaml_meta=yaml_meta,
                )
                queues.append(queue.to_dict())

            lanes.append(
                {
                    "process_id": process_id,
                    "label": defn.label,
                    "version": defn.version,
                    "primary_object_type": defn.primary_object_type,
                    "object_count": len(proc_objects),
                    "active_in_queues": sum(int(q["queue_depth"]) for q in queues),
                    "completed_count": sum(int(q["completed_count"]) for q in queues),
                    "blocked_count": sum(int(q["blocked_count"]) for q in queues),
                    "queues": queues,
                }
            )

        # Shared resource pools across processes
        all_roles = sorted(set(resource_capacities) | set(resource_nodes))
        resource_pools = []
        for role in all_roles:
            cap = resource_capacities.get(role, Decimal("0"))
            work = pool_work_hours.get(role, Decimal("0"))
            drain = (work / cap).quantize(Decimal("0.01")) if cap > 0 else None
            resource_pools.append(
                {
                    "resource_type": role,
                    "capacity_units": cap,
                    "assigned_nodes": resource_nodes.get(role, []),
                    "queued_objects": pool_queued_count.get(role, 0),
                    "blocked_objects": pool_blocked_count.get(role, 0),
                    "queued_work_hours": work,
                    "estimated_drain_hours": drain,
                }
            )

        # Shared inventory pool coupling O2C demand vs P2P replenishment
        queued_o2c_by_sku: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        for so in sales_objects:
            if so.current_node_id in stock_gate_nodes["order_to_cash"] and so.status != "paid":
                queued_o2c_by_sku[so.sku] += so.quantity

        incoming_p2p_by_sku: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        for po_list in pos_by_sku.values():
            for po in po_list:
                if po.status in {"open", "ordered"}:
                    incoming_p2p_by_sku[po.sku] += po.quantity

        inventory_pool = []
        for sku in sorted(set(inventories_by_sku) | set(queued_o2c_by_sku)):
            inv = inventories_by_sku.get(sku)
            on_hand = inv.quantity_on_hand if inv else Decimal("0")
            reorder_pt = inv.reorder_point if inv else Decimal("0")
            queued_dem = queued_o2c_by_sku.get(sku, Decimal("0"))
            net_after = on_hand - queued_dem
            incoming = incoming_p2p_by_sku.get(sku, Decimal("0"))
            if net_after < 0:
                inv_status = "shortage"
            elif on_hand <= reorder_pt:
                inv_status = "low"
            else:
                inv_status = "healthy"
            inventory_pool.append(
                {
                    "sku": sku,
                    "item_name": inv.item_name if inv else sku,
                    "warehouse": inv.warehouse if inv else "",
                    "on_hand": on_hand,
                    "reorder_point": reorder_pt,
                    "queued_o2c_demand": queued_dem,
                    "net_after_queue": net_after,
                    "incoming_p2p_qty": incoming,
                    "linked_pos": [po.object_number for po in pos_by_sku.get(sku, [])],
                    "status": inv_status,
                }
            )

        return cls(
            snapshot=snapshot,
            catalog=catalog,
            objects=objects,
            lanes=lanes,
            resource_pools=resource_pools,
            inventory_pool=inventory_pool,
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
                    "party_id": obj.party_id,
                    "party_name": obj.party_name,
                    "sku": obj.sku,
                    "item_name": obj.item.name if obj.item else obj.sku,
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
        total_work = sum((_dec(q["required_work_hours"]) for q in all_queues), Decimal("0"))
        total_val = sum((_dec(q["queued_value_sgd"]) for q in all_queues), Decimal("0"))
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
