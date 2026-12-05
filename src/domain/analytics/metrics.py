"""Business KPI definitions, computed once from canonical table rows.

The dashboard and the AI ``inspect_snapshot`` tool both call these functions, so a number
the assistant quotes is always the same number the user sees on the Data & BI page.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from domain.serialization import parse_datetime
from domain.snapshot.tables import Row, TableName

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


# ---------------------------------------------------------------------------
# Performance: margin, turnover and trends over the imported order period
# ---------------------------------------------------------------------------

DAY_BUCKET_MAX_DAYS = 45
WEEK_BUCKET_MAX_DAYS = 366
TOP_SKU_LIMIT = 8


def _bucket_start(day: date, granularity: str) -> date:
    if granularity == "week":
        return day - timedelta(days=day.weekday())
    if granularity == "month":
        return day.replace(day=1)
    return day


def _next_bucket(start: date, granularity: str) -> date:
    if granularity == "week":
        return start + timedelta(days=7)
    if granularity == "month":
        return (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start + timedelta(days=1)


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))


def _ratio(numerator: Decimal, denominator: Decimal, places: str = "0.0001") -> Decimal | None:
    return (numerator / denominator).quantize(Decimal(places)) if denominator else None


def business_performance(  # noqa: PLR0914 - one pass that keeps every KPI on the same rows
    tables: dict[TableName, list[Row]], *, as_of: datetime
) -> dict[str, Any]:
    """Margin, inventory turnover and per-period trends from the imported orders.

    Definitions (all at standard cost, over the period from the first order date to ``as_of``):

    * **revenue**: order value of every non-cancelled sales order placed in the period.
    * **gross margin**: (revenue - quantity x standard cost) / revenue, over orders whose SKU
      has a standard cost.
    * **inventory turnover** (annualised): cost of goods of fulfilled (shipped or paid) orders
      per day x 365 / stock value now. **Days on hand** is stock value / daily cost of goods.
    """

    cost_by_sku = {row["sku"]: row["standard_cost"] for row in tables["items"]}
    names = {row["sku"]: row["name"] for row in tables["items"]}
    sales = [row for row in tables["sales_orders"] if row["status"] != "cancelled"]
    dated = [(parse_datetime(row["order_date"]), row) for row in sales]
    order_days = [moment.date() for moment, _ in dated if moment is not None]
    tz = next((moment.tzinfo for moment, _ in dated if moment is not None), None)
    end = as_of.astimezone(tz).date() if tz else as_of.date()
    start = min(order_days, default=end)
    end = max(end, max(order_days, default=end))
    period_days = (end - start).days + 1
    granularity = (
        "day"
        if period_days <= DAY_BUCKET_MAX_DAYS
        else "week"
        if period_days <= WEEK_BUCKET_MAX_DAYS
        else "month"
    )

    def empty_bucket() -> dict[str, Any]:
        return {
            "revenue": Decimal(),
            "gross_profit": Decimal(),
            "purchase_value": Decimal(),
            "orders": {"fulfilled": 0, "in_progress": 0, "backlog": 0},
        }

    buckets: dict[date, dict[str, Any]] = {}
    cursor = _bucket_start(start, granularity)
    while cursor <= end:
        buckets[cursor] = empty_bucket()
        cursor = _next_bucket(cursor, granularity)

    revenue = costed_revenue = cogs = cogs_fulfilled = Decimal()
    uncosted = 0
    per_sku: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {"revenue": Decimal(), "gross_profit": Decimal(), "units": Decimal()}
    )
    for moment, row in dated:
        cost = cost_by_sku.get(row["sku"])
        line_cogs = row["quantity"] * cost if cost is not None else None
        revenue += row["amount"]
        sku = per_sku[row["sku"] or "Unknown"]
        sku["revenue"] += row["amount"]
        sku["units"] += row["quantity"]
        if line_cogs is None:
            uncosted += 1
        else:
            costed_revenue += row["amount"]
            cogs += line_cogs
            sku["gross_profit"] += row["amount"] - line_cogs
            if row["status"] in FULFILLED_SALES_STATUSES:
                cogs_fulfilled += line_cogs
        if moment is None:
            continue
        bucket = buckets[_bucket_start(moment.date(), granularity)]
        bucket["revenue"] += row["amount"]
        if line_cogs is not None:
            bucket["gross_profit"] += row["amount"] - line_cogs
        state = (
            "fulfilled"
            if row["status"] in FULFILLED_SALES_STATUSES
            else "backlog"
            if row["status"] == "backlog"
            else "in_progress"
        )
        bucket["orders"][state] += 1

    for row in tables["purchase_orders"]:
        moment = parse_datetime(row["order_date"])
        if row["status"] == "cancelled" or moment is None:
            continue
        key = _bucket_start(moment.date(), granularity)
        if key in buckets:
            buckets[key]["purchase_value"] += row["amount"]

    stock_value = sum((row["stock_value"] for row in tables["inventory"]), Decimal())
    daily_cogs = cogs_fulfilled / Decimal(period_days)
    gross_profit = costed_revenue - cogs
    stock_status = Counter(row["stock_status"] for row in tables["inventory"])

    top_skus = sorted(per_sku.items(), key=lambda kv: (-kv[1]["revenue"], kv[0]))[:TOP_SKU_LIMIT]
    return {
        "period": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": period_days,
            "granularity": granularity,
        },
        "kpis": {
            "revenue": _money(revenue),
            "gross_profit": _money(gross_profit),
            "gross_margin": _ratio(gross_profit, costed_revenue),
            "cost_of_goods_fulfilled": _money(cogs_fulfilled),
            "inventory_value": _money(stock_value),
            "inventory_turnover": _ratio(daily_cogs * 365, stock_value, "0.01"),
            "days_inventory_on_hand": _ratio(stock_value, daily_cogs, "0.1"),
            "orders_without_cost": uncosted,
        },
        "trend": [
            {
                "period_start": key.isoformat(),
                "revenue": _money(value["revenue"]),
                "gross_profit": _money(value["gross_profit"]),
                "purchase_value": _money(value["purchase_value"]),
                **value["orders"],
            }
            for key, value in sorted(buckets.items())
        ],
        "top_skus": [
            {
                "sku": sku,
                "name": names.get(sku, sku),
                "revenue": _money(totals["revenue"]),
                "gross_profit": _money(totals["gross_profit"]),
                "gross_margin": _ratio(totals["gross_profit"], totals["revenue"]),
                "units": totals["units"],
            }
            for sku, totals in top_skus
        ],
        "stock_status": dict(sorted(stock_status.items())),
        "definitions": {
            "revenue": "Order value of non-cancelled sales orders placed in the period.",
            "gross_margin": "(Revenue - quantity x standard cost) / revenue.",
            "inventory_turnover": (
                "Annualised: cost of goods of shipped or paid orders per day x 365 / "
                "current stock value at standard cost."
            ),
            "days_inventory_on_hand": "Current stock value / daily cost of goods fulfilled.",
        },
    }
