from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

from domain.models import DataSnapshot, SnapshotRecord
from domain.serialization import canonical_data


def _parse_iso_datetime(value: Any) -> datetime | None:
    """Parse ISO-8601 timestamp strings into UTC-aware datetimes when present."""

    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _classify_inventory_risk(
    *, on_hand: Decimal, reorder_point: Decimal, pending_demand: Decimal
) -> tuple[str, bool]:
    """Deterministically grade SKU stock risk from on-hand, reorder point, and demand."""

    needs_reorder = on_hand <= reorder_point or on_hand < pending_demand
    if on_hand <= Decimal() or on_hand < pending_demand:
        return "critical", True
    if on_hand <= reorder_point:
        return "high", needs_reorder
    if on_hand <= reorder_point * Decimal("1.5"):
        return "medium", needs_reorder
    return "low", needs_reorder


class BusinessDashboardService:
    """Build read-only business BI views purely from one immutable DataSnapshot."""

    def __init__(self, snapshot: DataSnapshot) -> None:
        self.snapshot = snapshot

    def _records(self, record_type: str) -> list[SnapshotRecord]:
        return [record for record in self.snapshot.records if record.record_type == record_type]

    def _orders(self, object_type: str) -> list[SnapshotRecord]:
        return [
            record
            for record in self._records("business_object")
            if record.data.get("object_type") == object_type
        ]

    def sales(self) -> dict[str, Any]:
        """Aggregate sales-order pipeline totals, top SKUs, backlog list, and overdue count."""

        orders = self._orders("sales_order")
        as_of = _parse_iso_datetime(self.snapshot.manifest.as_of_time) or datetime.now(UTC)
        statuses = Counter(str(record.data["status"]) for record in orders)
        total_value = sum((Decimal(str(record.data["amount"])) for record in orders), Decimal())
        backlog = [record for record in orders if record.data["status"] == "backlog"]
        backlog_value = sum((Decimal(str(record.data["amount"])) for record in backlog), Decimal())
        fulfilled = sum(statuses[status] for status in ("paid", "shipped"))

        overdue_count = 0
        sku_totals: dict[str, dict[str, Decimal | int]] = defaultdict(
            lambda: {"orders": 0, "value": Decimal()}
        )
        for record in orders:
            details = record.data.get("details")
            sku = str(details.get("sku", "Unknown")) if isinstance(details, dict) else "Unknown"
            sku_totals[sku]["orders"] += 1
            sku_totals[sku]["value"] += Decimal(str(record.data["amount"]))
            if str(record.data["status"]) not in {"paid", "shipped", "cancelled"}:
                due_at = _parse_iso_datetime(record.data.get("due_date"))
                if due_at is not None and due_at < as_of:
                    overdue_count += 1

        top_skus = sorted(
            (
                {"sku": sku, "order_count": values["orders"], "order_value": values["value"]}
                for sku, values in sku_totals.items()
            ),
            key=lambda row: (-Decimal(str(row["order_value"])), str(row["sku"])),
        )[:8]
        backlog_rows = sorted(
            (
                {
                    "order_number": record.data["object_number"],
                    "sku": (
                        record.data["details"].get("sku", "Unknown")
                        if isinstance(record.data.get("details"), dict)
                        else "Unknown"
                    ),
                    "amount": record.data["amount"],
                    "quantity": record.data["quantity"],
                    "current_step": record.data["current_node_id"],
                    "priority": record.data["priority"],
                }
                for record in backlog
            ),
            key=lambda row: (-int(row["priority"]), -Decimal(str(row["amount"]))),
        )[:12]

        return cast(
            dict[str, Any],
            canonical_data(
                {
                    "summary": {
                        "order_count": len(orders),
                        "current_order_value": total_value,
                        "fulfilled_order_count": fulfilled,
                        "fulfilment_rate": (
                            Decimal(fulfilled) / Decimal(len(orders)) if orders else Decimal()
                        ),
                        "backlog_count": len(backlog),
                        "backlog_value": backlog_value,
                        "overdue_orders": overdue_count,
                    },
                    "status_counts": dict(sorted(statuses.items())),
                    "top_skus": top_skus,
                    "backlog_orders": backlog_rows,
                    "measurement_note": (
                        "Order value is the imported current order amount. It is not recognised "
                        "revenue and is not a financial forecast."
                    ),
                }
            ),
        )

    def inventory(self) -> dict[str, Any]:
        """Compute deterministic stock levels and reorder alerts purely from DataSnapshot."""

        items = self._records("item")
        inventory = self._records("inventory")
        item_by_id = {str(record.data["id"]): record.data for record in items}

        # Step 1: Aggregate on-hand units by SKU and compute total standard-cost inventory value.
        on_hand_by_sku: dict[str, Decimal] = defaultdict(Decimal)
        on_hand = Decimal()
        inventory_value = Decimal()
        for record in inventory:
            qty = Decimal(str(record.data["quantity"]))
            item_data = item_by_id.get(str(record.data["item_id"]))
            on_hand += qty
            if item_data is not None:
                sku = str(item_data["sku"])
                on_hand_by_sku[sku] += qty
                inventory_value += qty * Decimal(str(item_data["standard_cost"]))

        # Step 2: Sum open/backlog sales-order quantity by SKU for stock-cover grading.
        pending_demand_by_sku: dict[str, Decimal] = defaultdict(Decimal)
        for order in self._orders("sales_order"):
            if str(order.data.get("status")) in {"paid", "shipped", "cancelled"}:
                continue
            details = order.data.get("details")
            sku = str(details.get("sku", "")) if isinstance(details, dict) else ""
            if sku:
                pending_demand_by_sku[sku] += Decimal(str(order.data.get("quantity", 0)))

        # Step 3: Grade each item's stock risk deterministically without calling agent tools.
        candidates: list[dict[str, Any]] = []
        risk_counts: Counter[str] = Counter()
        for item_rec in items:
            data = item_rec.data
            sku = str(data["sku"])
            sku_on_hand = on_hand_by_sku.get(sku, Decimal())
            reorder_point = Decimal(str(data.get("reorder_point", 0)))
            pending_demand = pending_demand_by_sku.get(sku, Decimal())
            risk_level, needs_reorder = _classify_inventory_risk(
                on_hand=sku_on_hand,
                reorder_point=reorder_point,
                pending_demand=pending_demand,
            )
            risk_counts[risk_level] += 1
            if needs_reorder:
                candidates.append(
                    {
                        "sku": sku,
                        "name": str(data.get("name", sku)),
                        "on_hand": sku_on_hand,
                        "reorder_point": reorder_point,
                        "pending_demand": pending_demand,
                        "shortfall": max(Decimal(), pending_demand - sku_on_hand),
                        "risk_level": risk_level,
                        "needs_reorder": True,
                    }
                )

        risk_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
        candidates.sort(
            key=lambda row: (risk_order.get(str(row["risk_level"]), 99), str(row["sku"]))
        )

        return cast(
            dict[str, Any],
            canonical_data(
                {
                    "summary": {
                        "sku_count": len(items),
                        "warehouse_count": len(
                            {str(record.data["warehouse"]) for record in inventory}
                        ),
                        "on_hand_units": on_hand,
                        "inventory_value_at_standard_cost": inventory_value,
                        "reorder_candidate_count": len(candidates),
                        "critical_candidate_count": risk_counts["critical"],
                    },
                    "risk_counts": dict(sorted(risk_counts.items())),
                    "reorder_candidates": candidates,
                    "measurement_note": (
                        "Inventory value is quantity multiplied by source standard cost. Reorder "
                        "alerts compare snapshot stock against reorder points and pending demand."
                    ),
                }
            ),
        )

    def accounting(self) -> dict[str, Any]:
        balance_records = self._records("balance")
        balances = {
            str(record.data["account_code"]): Decimal(str(record.data["amount"]))
            for record in balance_records
        }
        revenue = balances.get("REVENUE", Decimal())
        cost_of_goods_sold = balances.get("COST_OF_GOODS_SOLD", Decimal())
        gross_profit = revenue - cost_of_goods_sold
        rows = sorted(
            (
                {
                    "account_code": record.data["account_code"],
                    "amount": record.data["amount"],
                    "currency": record.data["currency"],
                    "data_origin": record.data["data_origin"],
                }
                for record in balance_records
            ),
            key=lambda row: str(row["account_code"]),
        )

        return cast(
            dict[str, Any],
            canonical_data(
                {
                    "summary": {
                        "cash": balances.get("CASH", Decimal()),
                        "accounts_receivable": balances.get("ACCOUNTS_RECEIVABLE", Decimal()),
                        "accounts_payable": balances.get("ACCOUNTS_PAYABLE", Decimal()),
                        "gross_profit": gross_profit,
                        "gross_margin": gross_profit / revenue if revenue else Decimal(),
                        "working_capital": (
                            balances.get("CASH", Decimal())
                            + balances.get("ACCOUNTS_RECEIVABLE", Decimal())
                            + balances.get("INVENTORY", Decimal())
                            - balances.get("ACCOUNTS_PAYABLE", Decimal())
                        ),
                    },
                    "balances": rows,
                    "measurement_note": (
                        "These are synthetic opening balances for the demo. Gross profit and "
                        "working capital are deterministic derived indicators, not audited "
                        "statements."
                    ),
                }
            ),
        )

    def operations(self) -> dict[str, Any]:
        objects = self._records("business_object")
        resources = self._records("resource")
        process_counts = Counter(str(record.data["process_id"]) for record in objects)
        node_counts = Counter(str(record.data["current_node_id"]) for record in objects)
        resource_rows = sorted(
            (
                {
                    "process_id": record.data["process_id"],
                    "node_id": record.data["node_id"],
                    "resource_type": record.data["resource_type"],
                    "capacity_units": record.data["capacity_units"],
                    "data_origin": record.data["data_origin"],
                }
                for record in resources
            ),
            key=lambda row: (str(row["process_id"]), str(row["node_id"])),
        )
        return cast(
            dict[str, Any],
            canonical_data(
                {
                    "summary": {
                        "business_object_count": len(objects),
                        "process_count": len(process_counts),
                        "active_node_count": len(node_counts),
                        "resource_count": len(resources),
                        "order_to_cash_objects": process_counts["order_to_cash"],
                        "procure_to_pay_objects": process_counts["procure_to_pay"],
                    },
                    "process_counts": dict(sorted(process_counts.items())),
                    "objects_by_current_node": [
                        {"node_id": node, "object_count": count}
                        for node, count in sorted(
                            node_counts.items(), key=lambda item: (-item[1], item[0])
                        )
                    ],
                    "resources": resource_rows,
                    "measurement_note": (
                        "Counts describe the current imported state. Historical cycle time "
                        "requires event history and is therefore not inferred here."
                    ),
                }
            ),
        )

    def overview(self) -> dict[str, Any]:
        """Compose top-level BI headline KPIs and module summaries purely from DataSnapshot."""

        sales = self.sales()["summary"]
        inventory = self.inventory()["summary"]
        accounting = self.accounting()["summary"]
        operations = self.operations()["summary"]
        return {
            "headline": {
                "current_order_value": sales["current_order_value"],
                "backlog_count": sales["backlog_count"],
                "reorder_candidate_count": inventory["reorder_candidate_count"],
                "cash": accounting["cash"],
                "fulfilment_rate": sales["fulfilment_rate"],
                "overdue_orders": sales["overdue_orders"],
            },
            "modules": [
                {
                    "id": "sales",
                    "label": "Sales",
                    "signal": f"{sales['backlog_count']} backlog orders",
                },
                {
                    "id": "inventory",
                    "label": "Inventory",
                    "signal": f"{inventory['reorder_candidate_count']} reorder candidates",
                },
                {
                    "id": "accounting",
                    "label": "Accounting",
                    "signal": f"SGD {accounting['cash']} cash balance",
                },
                {
                    "id": "operations",
                    "label": "Operations",
                    "signal": f"{operations['business_object_count']} active business objects",
                },
            ],
        }
