"""Overview dashboard (GET /api/overview): headline KPIs and four module summaries."""

from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal
from typing import Any, cast

from domain.analytics.metrics import (
    balances_by_account,
    business_performance,
    inventory_risk,
    sales_summary,
)
from domain.serialization import canonical_data
from domain.snapshot.models import DataSnapshot
from domain.snapshot.tables import build_tables, records_of


def _serialize(payload: dict[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], canonical_data(payload))


class BusinessDashboardService:
    """Build read-only business BI views purely from one immutable DataSnapshot."""

    def __init__(self, snapshot: DataSnapshot) -> None:
        self.snapshot = snapshot
        self.tables = build_tables(snapshot)

    def sales(self) -> dict[str, Any]:
        rows = self.tables["sales_orders"]
        summary = sales_summary(rows, as_of=self.snapshot.manifest.as_of_time)
        status_counts = summary.pop("status_counts")

        sku_totals: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"order_count": 0, "order_value": Decimal()}
        )
        for row in rows:
            sku_totals[row["sku"] or "Unknown"]["order_count"] += 1
            sku_totals[row["sku"] or "Unknown"]["order_value"] += row["amount"]
        top_skus = sorted(
            ({"sku": sku, **totals} for sku, totals in sku_totals.items()),
            key=lambda row: (-row["order_value"], row["sku"]),
        )[:8]
        backlog_orders = sorted(
            (
                {
                    "order_number": row["order_number"],
                    "sku": row["sku"] or "Unknown",
                    "amount": row["amount"],
                    "quantity": row["quantity"],
                    "current_step": row["current_node_id"],
                    "priority": row["priority"],
                }
                for row in rows
                if row["status"] == "backlog"
            ),
            key=lambda row: (-row["priority"], -row["amount"]),
        )[:12]
        return _serialize(
            {
                "summary": summary,
                "status_counts": status_counts,
                "top_skus": top_skus,
                "backlog_orders": backlog_orders,
                "measurement_note": (
                    "Order value is the imported current order amount. It is not recognised "
                    "revenue and is not a financial forecast."
                ),
            }
        )

    def inventory(self) -> dict[str, Any]:
        inventory_rows = self.tables["inventory"]
        graded = inventory_risk(self.tables["items"], inventory_rows, self.tables["sales_orders"])
        candidates = [row for row in graded if row["needs_reorder"]]
        risk_counts = Counter(row["risk_level"] for row in graded)
        return _serialize(
            {
                "summary": {
                    "sku_count": len(graded),
                    "warehouse_count": len({row["warehouse"] for row in inventory_rows}),
                    "on_hand_units": sum((row["quantity"] for row in inventory_rows), Decimal()),
                    "inventory_value_at_standard_cost": sum(
                        (row["quantity"] * row["standard_cost"] for row in inventory_rows),
                        Decimal(),
                    ),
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
        )

    def accounting(self) -> dict[str, Any]:
        rows = self.tables["opening_balances"]
        balances = balances_by_account(rows)
        revenue = balances.get("REVENUE", Decimal())
        gross_profit = revenue - balances.get("COST_OF_GOODS_SOLD", Decimal())
        return _serialize(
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
                "balances": [
                    {key: row[key] for key in ("account_code", "amount", "currency", "data_origin")}
                    for row in rows
                ],
                "measurement_note": (
                    "These are synthetic opening balances for the demo. Gross profit and "
                    "working capital are deterministic derived indicators, not audited "
                    "statements."
                ),
            }
        )

    def operations(self) -> dict[str, Any]:
        objects = records_of(self.snapshot, "business_object")
        resources = self.tables["resources"]
        process_counts = Counter(str(obj["process_id"]) for obj in objects)
        node_counts = Counter(str(obj["current_node_id"]) for obj in objects)
        return _serialize(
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
                    for node, count in sorted(node_counts.items(), key=lambda kv: (-kv[1], kv[0]))
                ],
                "resources": [
                    {
                        key: row[key]
                        for key in (
                            "process_id",
                            "node_id",
                            "resource_type",
                            "capacity_units",
                            "data_origin",
                        )
                    }
                    for row in resources
                ],
                "measurement_note": (
                    "Counts describe the current imported state. Historical cycle time "
                    "requires event history and is therefore not inferred here."
                ),
            }
        )

    def performance(self) -> dict[str, Any]:
        """Gross margin, inventory turnover, trend buckets and top SKUs (Data & BI page)."""

        return _serialize(
            business_performance(self.tables, as_of=self.snapshot.manifest.as_of_time)
        )

    def overview(self) -> dict[str, Any]:
        """Compose top-level BI headline KPIs and module summaries."""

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
