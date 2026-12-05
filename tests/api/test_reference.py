from __future__ import annotations

from fastapi.testclient import TestClient


def test_processes_expose_node_sequences(client: TestClient) -> None:
    response = client.get("/api/processes")
    assert response.status_code == 200
    processes = {item["process_id"]: item for item in response.json()["processes"]}

    otc = processes["order_to_cash"]
    assert [activity["id"] for activity in otc["activities"]] == [
        "receive_order",
        "review_credit",
        "approve_order",
        "allocate_inventory",
        "pick_and_pack",
        "ship_goods",
        "record_customer_invoice",
        "collect_customer_payment",
    ]
    assert [(edge["source"], edge["target"]) for edge in otc["edges"]] == [
        ("receive_order", "review_credit"),
        ("review_credit", "approve_order"),
        ("approve_order", "allocate_inventory"),
        ("allocate_inventory", "pick_and_pack"),
        ("pick_and_pack", "ship_goods"),
        ("ship_goods", "record_customer_invoice"),
        ("record_customer_invoice", "collect_customer_payment"),
    ]
    assert otc["schema_version"] == 2
    assert otc["edges"][0]["conditions"] == []
    assert otc["activities"][3]["inputs"][1]["object_type"] == "inventory_position"
    assert otc["nodes"] == otc["activities"]  # compatibility alias for the existing UI
    assert "warehouse_staff" in otc["resources"]

    ptp = processes["procure_to_pay"]
    assert [activity["id"] for activity in ptp["activities"]] == [
        "evaluate_reorder",
        "place_purchase_order",
        "wait_for_supplier_delivery",
        "receive_goods",
        "record_supplier_invoice",
        "pay_supplier",
    ]
    assert len(response.json()["content_hash"]) == 64


def test_snapshot_manifest_and_openings(client: TestClient) -> None:
    response = client.get("/api/snapshot")
    assert response.status_code == 200
    body = response.json()
    assert body["manifest"]["company_id"] == "SG-SME-001"
    assert len(body["manifest"]["content_hash"]) == 64
    assert body["counts"]["business_objects"] == 550
    assert len(body["opening_balances"]) == 6
    assert len(body["opening_inventory"]) == 40
    # Decimal values serialized as strings, never floats.
    assert isinstance(body["opening_balances"][0]["amount"], str)
    assert body["source_manifest"]["dataset"].startswith("Microsoft AdventureWorks")
    assert body["source_manifest"]["embedded_exception"]["backlog_orders"] == 100


def test_overview_endpoint_returns_bi_charts_and_operations_summary(client: TestClient) -> None:
    response = client.get("/api/overview")
    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "overview-summary-v1"
    assert body["headline"]["backlog_count"] == 100
    assert body["headline"]["service_case_count"] == 100
    assert body["charts"]["order_status"]["total"] == 500
    assert body["charts"]["inventory_risk"]["total"] == 40
    assert body["charts"]["process_workload"]["order_to_cash"] == 500
    assert body["operations"]["summary"]["business_object_count"] == 550


def test_data_tables_endpoint_returns_all_eight_tables_and_process_overlays(
    client: TestClient,
) -> None:
    response = client.get("/api/v1/data/tables")
    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "data-tables-v1"
    table_ids = [item["id"] for item in body["tables"]]
    assert table_ids == [
        "sales_orders",
        "purchase_orders",
        "inventory",
        "items",
        "customers",
        "suppliers",
        "resources",
        "opening_balances",
    ]
    tables = {item["id"]: item for item in body["tables"]}
    assert tables["sales_orders"]["row_count"] == 500
    assert tables["purchase_orders"]["row_count"] == 50
    assert tables["inventory"]["row_count"] == 40
    assert tables["items"]["row_count"] == 40
    assert tables["customers"]["row_count"] == 486
    assert tables["suppliers"]["row_count"] == 8
    assert len(tables["sales_orders"]["kpis"]) == 4
    assert len(tables["sales_orders"]["rows"]) == 500
    assert isinstance(tables["sales_orders"]["rows"][0]["amount"], str)
    assert body["node_objects"]
    assert body["resource_capacities"]["warehouse_staff"] == "2.0000"
