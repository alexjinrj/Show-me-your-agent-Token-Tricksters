from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from fastapi.testclient import TestClient

from api.app import create_app
from api.settings import Settings


def test_schemas_and_template_download(client: TestClient) -> None:
    schemas = client.get("/api/v1/data/schemas")
    assert schemas.status_code == 200
    body = schemas.json()
    assert len(body["canonical_tables"]) == 8
    assert "credit_review" in body["sales_statuses"]

    tpl = client.get("/api/v1/data/tables/sales_orders/template")
    assert tpl.status_code == 200
    assert "order_number,customer_number,sku" in tpl.text


def test_operation_model_endpoint_exposes_queues_and_objects(client: TestClient) -> None:
    response = client.get("/api/v1/operation-model")
    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "operation-model-v1"
    assert len(body["lanes"]) == 2
    assert body["resource_pools"]
    assert body["inventory_pool"]
    assert len(body["objects"]) == 550


def test_custom_table_and_canonical_row_crud_updates_operation_model(
    settings: Settings,
) -> None:
    app = create_app(replace(settings, upload_token=None, host="127.0.0.1"))
    with TestClient(app) as client:
        # 1. Create custom table
        custom = client.post(
            "/api/v1/data/tables/custom",
            json={
                "table_id": "marketing_campaigns",
                "label": "Marketing Campaigns",
                "description": "Promo calendar",
                "csv_text": "campaign_id,channel,budget\nCMP-1,Social,5000\nCMP-2,Email,1200\n",
            },
        )
        assert custom.status_code == 200, custom.text
        tables = {t["id"]: t for t in client.get("/api/v1/data/tables").json()["tables"]}
        assert "marketing_campaigns" in tables
        assert tables["marketing_campaigns"]["is_custom"] is True
        assert tables["marketing_campaigns"]["row_count"] == 2

        # Delete custom table
        deleted = client.delete("/api/v1/data/tables/marketing_campaigns")
        assert deleted.status_code == 200
        assert "marketing_campaigns" not in {
            t["id"] for t in client.get("/api/v1/data/tables").json()["tables"]
        }

        # 2. Add a sales order onto pick_and_pack and verify OOP queue updates immediately
        before_model = client.get("/api/v1/operation-model").json()
        otc_before = next(
            lane for lane in before_model["lanes"] if lane["process_id"] == "order_to_cash"
        )
        pick_before = next(q for q in otc_before["queues"] if q["node_id"] == "pick_and_pack")

        first_customer = tables["customers"]["rows"][0]["customer_number"]
        created_order = client.post(
            "/api/v1/data/tables/sales_orders/rows",
            json={
                "row": {
                    "order_number": "SO-CUSTOM-900",
                    "customer_number": first_customer,
                    "sku": "WB-H098",
                    "quantity": "2",
                    "unit_price": "10.00",
                    "status": "picking",
                    "priority": "2",
                }
            },
        )
        assert created_order.status_code == 200, created_order.text
        after_model = client.get("/api/v1/operation-model").json()
        otc_after = next(
            lane for lane in after_model["lanes"] if lane["process_id"] == "order_to_cash"
        )
        pick_after = next(q for q in otc_after["queues"] if q["node_id"] == "pick_and_pack")
        assert pick_after["queue_depth"] == pick_before["queue_depth"] + 1
        assert any(
            obj["object_number"] == "SO-CUSTOM-900" for obj in pick_after["queued_objects"]
        )

        # Edit order to invoiced -> moves to record_customer_invoice queue
        updated = client.put(
            "/api/v1/data/tables/sales_orders/rows/SO-CUSTOM-900",
            json={
                "row": {
                    "order_number": "SO-CUSTOM-900",
                    "customer_number": first_customer,
                    "sku": "WB-H098",
                    "quantity": "2",
                    "unit_price": "10.00",
                    "status": "invoiced",
                    "priority": "2",
                }
            },
        )
        assert updated.status_code == 200, updated.text
        after_edit = client.get("/api/v1/operation-model").json()
        otc_edit = next(
            lane for lane in after_edit["lanes"] if lane["process_id"] == "order_to_cash"
        )
        inv_q = next(
            q for q in otc_edit["queues"] if q["node_id"] == "record_customer_invoice"
        )
        assert any(obj["object_number"] == "SO-CUSTOM-900" for obj in inv_q["queued_objects"])

        # Delete the order row
        del_row = client.delete("/api/v1/data/tables/sales_orders/rows/SO-CUSTOM-900")
        assert del_row.status_code == 200

        # 3. Replace resources table via CSV & clear it
        replaced = client.put(
            "/api/v1/data/tables/resources/csv",
            json={
                "csv_text": (
                    "resource_type,process_id,node_id,capacity_units,effective_at\n"
                    "warehouse_staff,order_to_cash,pick_and_pack,5,2026-09-12T23:59:00+08:00\n"
                ),
                "data_origin": "source",
            },
        )
        assert replaced.status_code == 200, replaced.text
        assert replaced.json()["result"]["replaced"] is True

        cleared = client.delete("/api/v1/data/tables/resources")
        assert cleared.status_code == 200
        tables_after = {t["id"]: t for t in client.get("/api/v1/data/tables").json()["tables"]}
        assert tables_after["resources"]["row_count"] == 0

        # 4. Reset back to synthetic_sme
        reset = client.post("/api/v1/data/reset", json={"dataset": "synthetic_sme"})
        assert reset.status_code == 200, reset.text
        reset_tables = {t["id"]: t for t in client.get("/api/v1/data/tables").json()["tables"]}
        assert reset_tables["sales_orders"]["row_count"] == 12
        assert reset_tables["customers"]["row_count"] == 6

        # 5. Live row creation advances snapshot as_of_time away from legacy 2026-09-12 date.
        created = client.post(
            "/api/v1/data/tables/customers/rows",
            json={"row": {"customer_number": "CUST-LIVE", "name": "Live User", "active": True}},
        )
        assert created.status_code == 200, created.text
        updated_as_of = created.json()["snapshot"]["as_of_time"]
        assert not updated_as_of.startswith("2026-09-12")
        assistant_status = client.get("/api/assistant/status").json()
        assert datetime.fromisoformat(
            assistant_status["snapshot_as_of_time"]
        ) == datetime.fromisoformat(updated_as_of)
