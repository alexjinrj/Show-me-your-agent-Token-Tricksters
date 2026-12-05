"""Gross margin, inventory turnover and trend buckets on hand-built tables."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from domain.analytics.metrics import business_performance

AS_OF = datetime(2026, 9, 10, 12, tzinfo=UTC)


def _order(number: str, sku: str, qty: int, amount: str, status: str, day: str) -> dict[str, Any]:
    return {
        "order_number": number,
        "sku": sku,
        "quantity": Decimal(qty),
        "amount": Decimal(amount),
        "status": status,
        "order_date": f"{day}T09:00:00+08:00",
    }


def _tables(sales: list[dict[str, Any]], purchases: list[dict[str, Any]] | None = None) -> Any:
    return {
        "items": [
            {"sku": "A", "name": "Alpha", "standard_cost": Decimal("6")},
            {"sku": "B", "name": "Beta", "standard_cost": Decimal("20")},
        ],
        "sales_orders": sales,
        "purchase_orders": purchases or [],
        "inventory": [
            {"stock_value": Decimal("100"), "stock_status": "healthy"},
            {"stock_value": Decimal("50"), "stock_status": "low_stock"},
        ],
    }


def test_margin_and_turnover_follow_the_definitions() -> None:
    sales = [
        _order("S1", "A", 10, "100", "paid", "2026-09-01"),  # cogs 60, fulfilled
        _order("S2", "B", 2, "50", "backlog", "2026-09-05"),  # cogs 40, open
        _order("S3", "A", 5, "999", "cancelled", "2026-09-06"),  # ignored
    ]
    perf = business_performance(_tables(sales), as_of=AS_OF)
    k = perf["kpis"]
    assert perf["period"] == {
        "start": "2026-09-01",
        "end": "2026-09-10",
        "days": 10,
        "granularity": "day",
    }
    assert k["revenue"] == Decimal("150.00")
    assert k["gross_profit"] == Decimal("50.00")
    assert k["gross_margin"] == Decimal("0.3333")
    # Fulfilled cost of goods 60 over 10 days = 6/day; stock 150 -> 25 days, 14.6x a year.
    assert k["days_inventory_on_hand"] == Decimal("25.0")
    assert k["inventory_turnover"] == Decimal("14.60")
    assert perf["stock_status"] == {"healthy": 1, "low_stock": 1}


def test_trend_has_an_empty_bucket_for_every_day_and_counts_each_order_once() -> None:
    sales = [
        _order("S1", "A", 1, "10", "shipped", "2026-09-01"),
        _order("S2", "A", 1, "10", "picking", "2026-09-03"),
        _order("S3", "B", 1, "30", "backlog", "2026-09-03"),
    ]
    purchases = [
        {"amount": Decimal("80"), "status": "open", "order_date": "2026-09-02T00:00:00+08:00"}
    ]
    trend = business_performance(_tables(sales, purchases), as_of=AS_OF)["trend"]
    assert [row["period_start"] for row in trend][:3] == ["2026-09-01", "2026-09-02", "2026-09-03"]
    assert len(trend) == 10
    assert trend[1] == {
        "period_start": "2026-09-02",
        "revenue": Decimal("0.00"),
        "gross_profit": Decimal("0.00"),
        "purchase_value": Decimal("80.00"),
        "fulfilled": 0,
        "in_progress": 0,
        "backlog": 0,
    }
    assert (trend[2]["in_progress"], trend[2]["backlog"]) == (1, 1)
    assert sum(r["fulfilled"] + r["in_progress"] + r["backlog"] for r in trend) == 3


def test_long_periods_bucket_by_week_and_no_stock_gives_no_turnover() -> None:
    sales = [
        _order("S1", "A", 1, "10", "paid", "2026-06-01"),
        _order("S2", "Z", 1, "10", "paid", "2026-08-01"),  # no standard cost
    ]
    tables = _tables(sales)
    tables["inventory"] = []
    perf = business_performance(tables, as_of=AS_OF)
    assert perf["period"]["granularity"] == "week"
    assert perf["trend"][0]["period_start"] == "2026-06-01"  # a Monday
    assert perf["kpis"]["inventory_turnover"] is None
    assert perf["kpis"]["orders_without_cost"] == 1
    assert perf["kpis"]["gross_margin"] == Decimal("0.4000")  # only the costed order
