"""Why is a process step stuck? Root causes computed from the operation model.

``diagnose(model)`` takes ``OperationModel.to_dict()`` and, for each congested step, answers
the three questions an operator asks, with the numbers behind each answer:

* stock   which SKUs block the orders, how short we are, and whether open purchase orders
          will cover it (and whether those POs are themselves late or stuck)
* staff   how many hours of queued work the step's staff pool has and how long it takes to clear
* timing  how many of the waiting orders are already overdue

The causes are ranked so the agent can lead with the main one.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any

from domain.serialization import to_decimal

CONGESTED = {"blocked", "bottleneck"}
DRAIN_HOURS_THRESHOLD = Decimal("4")


def _d(value: Any) -> Decimal:
    return Decimal("0") if value in (None, "") else to_decimal(value)


def _fmt(value: Any) -> str:
    return format(_d(value).normalize(), "f")


def _step_key(queue: dict[str, Any]) -> str:
    return f"{queue['process_id']}.{queue['node_id']}"


def _purchase_orders(
    objects: list[dict[str, Any]], steps: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    pos = {}
    for obj in objects:
        if obj.get("object_type") != "purchase_order":
            continue
        step = steps.get(f"{obj['process_id']}.{obj['current_node_id']}", {})
        pos[obj["object_number"]] = {
            "purchase_order": obj["object_number"],
            "supplier": obj.get("party_name") or obj.get("party_id"),
            "sku": obj.get("sku"),
            "quantity": obj.get("quantity"),
            "due_date": obj.get("due_date"),
            "current_step": obj.get("current_node_id"),
            "current_step_status": step.get("workload_status"),
            "overdue": bool(obj.get("overdue")),
            "completed": bool(obj.get("completed")),
        }
    return pos


def _stock_cause(
    waiting: list[dict[str, Any]],
    stock: dict[str, dict[str, Any]],
    pos: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    blocked = [o for o in waiting if o.get("blocking_reason")]
    if not blocked:
        return None
    by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for order in blocked:
        by_sku[str(order.get("sku"))].append(order)
    skus: list[dict[str, Any]] = []
    for sku, orders in sorted(by_sku.items(), key=lambda kv: -len(kv[1])):
        position = stock.get(sku, {})
        on_hand = _d(position.get("on_hand"))
        demand = _d(position.get("queued_o2c_demand"))
        incoming = _d(position.get("incoming_p2p_qty"))
        shortfall = max(demand - on_hand, Decimal("0"))
        linked = [pos[n] for n in position.get("linked_pos") or [] if n in pos]
        open_linked = [p for p in linked if not p["completed"]]
        late_pos = [
            str(p["purchase_order"])
            for p in open_linked
            if p["overdue"] or p["current_step_status"] in CONGESTED
        ]
        skus.append(
            {
                "sku": sku,
                "item_name": position.get("item_name") or orders[0].get("item_name"),
                "blocked_orders": len(orders),
                "on_hand": on_hand,
                "queued_demand": demand,
                "shortfall": shortfall,
                "incoming_from_open_pos": incoming,
                "covered_by_incoming": incoming >= shortfall and shortfall > 0,
                "open_purchase_orders": open_linked[:5],
                "late_or_stuck_purchase_orders": late_pos,
                "no_purchase_order": not open_linked,
            }
        )
    uncovered = [s["sku"] for s in skus if not s["covered_by_incoming"]]
    no_po = [s["sku"] for s in skus if s["no_purchase_order"]]
    late = sorted({po for s in skus for po in s["late_or_stuck_purchase_orders"]})
    summary = f"{len(blocked)} orders wait for stock on {len(skus)} SKU(s)"
    if no_po:
        summary += f"; {len(no_po)} SKU(s) have no open purchase order"
    if uncovered:
        summary += f"; incoming POs do not cover the shortfall on {len(uncovered)} SKU(s)"
    if late:
        summary += f"; {len(late)} replenishment PO(s) are themselves late or stuck"
    return {
        "cause": "stock_shortage",
        "summary": summary,
        "blocked_orders": len(blocked),
        "skus": skus[:8],
        "skus_without_purchase_order": no_po,
        "skus_not_covered_by_incoming": uncovered,
        "late_or_stuck_purchase_orders": late,
    }


def _staff_cause(queue: dict[str, Any], pools: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    resource = queue.get("resource_type")
    drain = _d(queue.get("estimated_drain_hours"))
    if not resource or drain < DRAIN_HOURS_THRESHOLD:
        return None
    pool = pools.get(resource, {})
    return {
        "cause": "staff_capacity",
        "summary": (
            f"{_fmt(queue.get('required_work_hours'))} h of queued work for "
            f"{_fmt(pool.get('capacity_units'))} {resource} ≈ {_fmt(drain)} h to clear"
        ),
        "resource_type": resource,
        "staff": pool.get("capacity_units"),
        "step_work_hours": queue.get("required_work_hours"),
        "step_drain_hours": drain,
        "pool_queued_work_hours": pool.get("queued_work_hours"),
        "pool_drain_hours": pool.get("estimated_drain_hours"),
        "pool_serves_steps": pool.get("assigned_nodes"),
    }


def _diagnose_step(
    queue: dict[str, Any],
    objects: list[dict[str, Any]],
    pools: dict[str, dict[str, Any]],
    stock: dict[str, dict[str, Any]],
    pos: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    waiting = [
        o
        for o in objects
        if o["process_id"] == queue["process_id"]
        and o["current_node_id"] == queue["node_id"]
        and not o.get("completed")
    ]
    overdue = [o for o in waiting if o.get("overdue")]
    causes = [
        c for c in (_stock_cause(waiting, stock, pos), _staff_cause(queue, pools)) if c is not None
    ]
    if not causes:
        causes.append(
            {
                "cause": "unexplained_queue",
                "summary": (
                    "Orders are waiting here but neither stock nor staff capacity explains it; "
                    "they may simply be recorded at this status in the source system."
                ),
            }
        )
    causes.sort(key=lambda c: c["cause"] != "stock_shortage")  # a hard block outranks load
    return {
        "step": _step_key(queue),
        "label": queue.get("label"),
        "workload_status": queue.get("workload_status"),
        "waiting_orders": len(waiting),
        "blocked_orders": queue.get("blocked_count", 0),
        "overdue_orders": len(overdue),
        "max_overdue_hours": max(
            (_d(o.get("overdue_hours")) for o in overdue), default=Decimal("0")
        ),
        "queued_value_sgd": queue.get("queued_value_sgd"),
        "main_cause": causes[0]["cause"],
        "causes": causes,
        "example_orders": [
            {
                "order": o["object_number"],
                "party": o.get("party_name"),
                "sku": o.get("sku"),
                "quantity": o.get("quantity"),
                "overdue_hours": o.get("overdue_hours"),
                "blocking_reason": o.get("blocking_reason"),
            }
            for o in sorted(waiting, key=lambda o: -_d(o.get("overdue_hours")))[:5]
        ],
    }


def diagnose(model: dict[str, Any], step: str | None = None, *, limit: int = 3) -> dict[str, Any]:
    """Root causes for ``step`` ("process_id.node_id"), or for the most congested steps."""

    queues = [q for lane in model["lanes"] for q in lane["queues"]]
    steps = {_step_key(q): q for q in queues}
    if step is not None and step not in steps:
        raise ValueError(f"unknown step {step!r}; allowed={sorted(steps)}")
    objects = model["objects"]
    pools = {p["resource_type"]: p for p in model["resource_pools"]}
    stock = {s["sku"]: s for s in model["inventory_pool"]}
    pos = _purchase_orders(objects, steps)
    if step is not None:
        targets = [steps[step]]
    else:
        targets = sorted(
            (q for q in queues if q.get("workload_status") in CONGESTED),
            key=lambda q: (-int(q.get("blocked_count") or 0), -int(q.get("queue_depth") or 0)),
        )[:limit]
    return {
        "as_of_time": model.get("as_of_time"),
        "top_bottleneck": model.get("summary", {}).get("top_bottleneck"),
        "congested_steps": [_step_key(q) for q in queues if q.get("workload_status") in CONGESTED],
        "diagnoses": [_diagnose_step(q, objects, pools, stock, pos) for q in targets],
    }
