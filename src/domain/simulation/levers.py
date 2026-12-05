"""Every parameter of the operation model that a what-if scenario can change, with its value now.

``simulation_levers(snapshot, catalog)`` is the menu for both the AI (tool
``list_simulation_levers``) and the UI (``GET /api/v1/simulation/levers``). Each lever names the
scenario event that changes it:

=====================  ==============================  =========================================
Lever                  Event                           Changes
=====================  ==============================  =========================================
staff pool             resource_capacity_changed       headcount of a pool (± people)
step duration          activity_duration_changed       hours one unit of work takes at a step
process parameter      process_parameter_changed       e.g. customer payment delay, supplier
                                                       payment terms (hours)
supplier delivery      supplier_delivery_delayed       a purchase order arrives N days
                                                       earlier (-) or later (+)
stock                  inventory_replenishment         N units of a SKU arrive on day d
demand                 order_arrival                   a new sales order arrives on day d
=====================  ==============================  =========================================
"""

from __future__ import annotations

from typing import Any

from domain.analytics.operation_model import OperationModel
from domain.process.catalog import RuntimeProcessCatalog
from domain.snapshot.models import DataSnapshot

MAX_LISTED = 25


def simulation_levers(snapshot: DataSnapshot, catalog: RuntimeProcessCatalog) -> dict[str, Any]:
    model = OperationModel.from_snapshot(snapshot, catalog).to_dict()
    queues = {(q["process_id"], q["node_id"]): q for lane in model["lanes"] for q in lane["queues"]}

    steps = []
    parameters = []
    for process_id, definition in sorted(catalog.definitions.items()):
        for activity in definition.activities:
            duration = activity.duration
            if duration.kind == "until_field":
                continue  # waits for a date on the order: use supplier_delivery_delayed
            queue = queues.get((process_id, activity.id), {})
            steps.append(
                {
                    "process_id": process_id,
                    "step": activity.id,
                    "label": queue.get("label") or activity.id,
                    "resource_type": activity.resource,
                    "current_hours": (
                        duration.hours
                        if duration.kind == "fixed"
                        else definition.parameters.get(str(duration.parameter))
                    ),
                    "set_by_parameter": duration.parameter
                    if duration.kind == "parameter"
                    else None,
                    "queue_depth": queue.get("queue_depth", 0),
                }
            )
        for name, value in sorted(definition.parameters.items()):
            parameters.append(
                {
                    "process_id": process_id,
                    "parameter": name,
                    "current_value": value,
                    "unit": "hours",
                }
            )

    purchase_orders = [
        {
            "purchase_order": obj["object_number"],
            "supplier": obj.get("party_name") or obj.get("party_id"),
            "sku": obj.get("sku"),
            "quantity": obj.get("quantity"),
            "due_date": obj.get("due_date"),
            "current_step": obj.get("current_node_id"),
        }
        for obj in model["objects"]
        if obj.get("object_type") == "purchase_order" and not obj.get("completed")
    ]
    rank = {"shortage": 0, "low": 1, "healthy": 2}
    stock = sorted(model["inventory_pool"], key=lambda s: (rank.get(s["status"], 3), s["sku"]))

    return {
        "snapshot_id": snapshot.manifest.snapshot_id,
        "as_of_time": snapshot.manifest.as_of_time,
        "staff_pools": [
            {
                "resource_type": pool["resource_type"],
                "current_staff": pool["capacity_units"],
                "serves_steps": pool["assigned_nodes"],
                "queued_work_hours": pool["queued_work_hours"],
            }
            for pool in model["resource_pools"]
        ],
        "step_durations": steps,
        "process_parameters": parameters,
        "open_purchase_orders": purchase_orders[:MAX_LISTED],
        "open_purchase_order_count": len(purchase_orders),
        "stock": [
            {
                "sku": s["sku"],
                "item_name": s["item_name"],
                "on_hand": s["on_hand"],
                "queued_demand": s["queued_o2c_demand"],
                "status": s["status"],
            }
            for s in stock[:MAX_LISTED]
        ],
        "sku_count": len(stock),
        "horizon_days": {"default": 30, "min": 1, "max": 365},
        "change_types": {
            "staff": "resource_type, delta (± people, staff stays ≥ 1), day",
            "step_duration": "process_id, step, hours (new hours per unit of work), day",
            "process_parameter": "process_id, parameter, value (hours), day",
            "supplier_delivery": "days (negative = earlier), purchase_order (default: next due)",
            "stock_arrival": "sku, quantity, day",
            "new_order": "sku, quantity, unit_price (default list price), priority, day",
        },
        "note": "Changes apply only inside the simulation copy; actual data never changes.",
    }
