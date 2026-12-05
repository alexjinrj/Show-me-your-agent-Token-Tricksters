"""Business KPI definitions, computed once from canonical table rows.

The dashboard and the AI ``inspect_snapshot`` tool both call these functions, so a number
the assistant quotes is always the same number the user sees on the Data & BI page.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any

from domain.serialization import parse_datetime
from domain.snapshot_tables import Row

CLOSED_SALES_STATUSES = frozenset({"paid", "shipped", "cancelled"})
FULFILLED_SALES_STATUSES = ("paid", "shipped")
RISK_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def sales_summary(sales_rows: list[Row], *, as_of: datetime) -> dict[str, Any]:
    """Pipeline totals: order value, fulfilment rate, backlog, and overdue open orders."""

    statuses = Counter(row["status"] for row in sales_rows)
    backlog = [row for row in sales_rows if row["status"] == "backlog"]
    fulfilled = sum(statuses[status] for status in FULFILLED_SALES_STATUSES)
    overdue = 0
    for row in sales_rows:
        due_at = parse_datetime(row["due_date"])
        if row["status"] not in CLOSED_SALES_STATUSES and due_at is not None and due_at < as_of:
            overdue += 1
    return {
        "order_count": len(sales_rows),
        "current_order_value": sum((row["amount"] for row in sales_rows), Decimal()),
        "fulfilled_order_count": fulfilled,
        "fulfilment_rate": (
            (Decimal(fulfilled) / Decimal(len(sales_rows))).quantize(Decimal("0.0001"))
            if sales_rows
            else Decimal()
        ),
        "backlog_count": len(backlog),
        "backlog_value": sum((row["amount"] for row in backlog), Decimal()),
        "overdue_orders": overdue,
        "status_counts": dict(sorted(statuses.items())),
    }


def classify_stock_risk(
    *, on_hand: Decimal, reorder_point: Decimal, pending_demand: Decimal
) -> tuple[str, bool]:
    """Grade one SKU: returns ``(risk_level, needs_reorder)``."""

    needs_reorder = on_hand <= reorder_point or on_hand < pending_demand
    if on_hand <= 0 or on_hand < pending_demand:
        return "critical", True
    if on_hand <= reorder_point:
        return "high", needs_reorder
    if on_hand <= reorder_point * Decimal("1.5"):
        return "medium", needs_reorder
    return "low", needs_reorder


def inventory_risk(
    item_rows: list[Row], inventory_rows: list[Row], sales_rows: list[Row]
) -> list[Row]:
    """Per-SKU stock risk, most urgent first. A SKU "needs reorder" when stock is at or below
    its reorder point, or below the quantity still owed on open sales orders."""

    on_hand: dict[str, Decimal] = defaultdict(Decimal)
    for row in inventory_rows:
        on_hand[row["sku"]] += row["quantity"]
    pending: dict[str, Decimal] = defaultdict(Decimal)
    for row in sales_rows:
        if row["status"] not in CLOSED_SALES_STATUSES and row["sku"]:
            pending[row["sku"]] += row["quantity"]

    graded: list[Row] = []
    for item in item_rows:
        sku = item["sku"]
        risk_level, needs_reorder = classify_stock_risk(
            on_hand=on_hand[sku], reorder_point=item["reorder_point"], pending_demand=pending[sku]
        )
        graded.append(
            {
                "sku": sku,
                "name": item["name"],
                "on_hand": on_hand[sku],
                "reorder_point": item["reorder_point"],
                "pending_demand": pending[sku],
                "shortfall": max(Decimal(), pending[sku] - on_hand[sku]),
                "risk_level": risk_level,
                "needs_reorder": needs_reorder,
            }
        )
    graded.sort(key=lambda row: (RISK_ORDER[row["risk_level"]], row["sku"]))
    return graded


def balances_by_account(balance_rows: list[Row]) -> dict[str, Decimal]:
    return {row["account_code"]: row["amount"] for row in balance_rows}
