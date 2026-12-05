"""Data changes only by importing a whole dataset; everything else is read-only."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from api.app import create_app
from api.settings import Settings

DATASETS = Path(__file__).parents[2] / "datasets"


def _files(dataset: str) -> dict[str, str]:
    return {
        path.stem: path.read_text(encoding="utf-8") for path in (DATASETS / dataset).glob("*.csv")
    }


def _order_count(client: TestClient) -> int:
    return int(client.get("/api/snapshot").json()["counts"]["business_objects"])


def test_schemas_and_template_download(client: TestClient) -> None:
    body = client.get("/api/v1/data/schemas").json()
    assert len(body["canonical_tables"]) == 8
    assert body["dataset_files"][0] == "customers"
    assert "credit_review" in body["sales_statuses"]
    template = client.get("/api/v1/data/tables/sales_orders/template")
    assert template.status_code == 200
    assert template.text.startswith("order_number,customer_number,sku")


def test_operation_model_endpoint_exposes_queues_and_objects(client: TestClient) -> None:
    body = client.get("/api/v1/operation-model").json()
    assert body["schema_version"] == "operation-model-v1"
    assert len(body["lanes"]) == 2
    assert body["resource_pools"] and body["inventory_pool"]
    assert len(body["objects"]) == 550


def test_switching_demo_datasets_back_and_forth(client: TestClient) -> None:
    """Re-importing a dataset that was imported before used to fail with 400."""

    for dataset, orders in [
        ("synthetic_sme", 18),
        ("adventureworks_demo", 550),
        ("synthetic_sme", 18),
    ]:
        response = client.post("/api/v1/data/import/demo", json={"dataset": dataset})
        assert response.status_code == 200, response.text
        assert response.json()["result"]["imported"] is True
        assert _order_count(client) == orders
    assert client.get("/api/snapshot").json()["source_manifest"]["dataset"].startswith("SME")


def test_upload_all_eight_files_replaces_the_dataset(client: TestClient) -> None:
    response = client.post("/api/v1/data/import", json={"files": _files("northwind_mini")})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"]["imported"] is True
    assert (
        body["snapshot"]["snapshot_id"]
        == client.get("/api/snapshot").json()["manifest"]["snapshot_id"]
    )
    assert _order_count(client) == 14
    assert client.get("/api/snapshot").json()["source_manifest"]["dataset"] == "Uploaded dataset"


def test_one_invalid_file_imports_nothing(client: TestClient) -> None:
    files = _files("synthetic_sme")
    header, first, *rest = files["items"].splitlines()
    cells = first.split(",")
    cells[header.split(",").index("standard_cost")] = "not-a-number"
    files["items"] = "\n".join([header, ",".join(cells), *rest]) + "\n"

    body = client.post("/api/v1/data/import", json={"files": files}).json()
    assert body["result"]["imported"] is False
    assert body["snapshot"] is None
    assert [name for name, report in body["result"]["files"].items() if not report["valid"]] == [
        "items"
    ]
    assert _order_count(client) == 550  # the AdventureWorks data is untouched


def test_cross_file_error_rolls_back_the_whole_import(client: TestClient) -> None:
    files = _files("synthetic_sme")
    header, first, *rest = files["sales_orders"].splitlines()
    cells = first.split(",")
    cells[header.split(",").index("sku")] = "SKU-DOES-NOT-EXIST"
    files["sales_orders"] = "\n".join([header, ",".join(cells), *rest]) + "\n"

    response = client.post("/api/v1/data/import", json={"files": files})
    assert response.status_code == 422
    assert _order_count(client) == 550
    tables = {t["id"]: t for t in client.get("/api/v1/data/tables").json()["tables"]}
    assert tables["customers"]["row_count"] == 486  # nothing was cleared either


def test_incomplete_dataset_is_rejected(client: TestClient) -> None:
    files = _files("synthetic_sme")
    del files["items"]
    response = client.post("/api/v1/data/import", json={"files": files})
    assert response.status_code == 422
    assert "missing=['items']" in response.json()["detail"]


def test_row_editing_and_custom_tables_are_gone(client: TestClient) -> None:
    for method, path in [
        ("post", "/api/v1/data/tables/sales_orders/rows"),
        ("delete", "/api/v1/data/tables/sales_orders/rows/SO1"),
        ("put", "/api/v1/data/tables/items/csv"),
        ("delete", "/api/v1/data/tables/items"),
        ("post", "/api/v1/data/tables/custom"),
        ("post", "/api/v1/data/reset"),
    ]:
        assert getattr(client, method)(path).status_code in {404, 405}, path
    tables = client.get("/api/v1/data/tables").json()["tables"]
    assert all("editable" not in table and "is_custom" not in table for table in tables)


def test_imported_dataset_survives_a_restart(settings: Settings) -> None:
    """The database, not the demo folder, says which dataset is loaded."""

    with TestClient(create_app(settings)) as client:
        response = client.post("/api/v1/data/import", json={"files": _files("northwind_mini")})
        assert response.json()["result"]["imported"] is True
        before = client.get("/api/snapshot").json()

    with TestClient(create_app(settings)) as client:  # restart on the same database file
        after = client.get("/api/snapshot").json()
        tables = client.get("/api/v1/data/tables").json()

    assert after["source_manifest"]["dataset"] == "Uploaded dataset"
    assert after["source_manifest"]["batch_id"] == before["source_manifest"]["batch_id"]
    assert after["counts"]["business_objects"] == 14
    assert after["manifest"]["content_hash"] == before["manifest"]["content_hash"]
    assert tables["dataset_name"] == "Uploaded dataset"
