from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

FRONTEND_DIR = Path(__file__).parents[2] / "frontend"


def test_index_served_at_root(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Business Coordinator" in response.text


def test_app_js_served(client: TestClient) -> None:
    response = client.get("/app.js")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]


def test_styles_served(client: TestClient) -> None:
    response = client.get("/styles.css")
    assert response.status_code == 200


def test_spa_references_endpoints_and_controls() -> None:
    app_js = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    assert "/api/overview" in app_js
    assert "/api/v1/operation-model" in app_js
    assert "/api/v1/data/tables" in app_js
    assert "/run" in app_js
    assert "/api/compare" in app_js
    assert "/api/sessions" in app_js
    for control in ("play", "pause", "step", "scrub"):
        assert control in app_js
    assert "resource_utilization" in app_js
    assert "event.node_id" in app_js
    assert 'chain.closest("details.process-flow")' in app_js
    assert "actual_state_unchanged" in app_js
    assert "/fork" in app_js
    assert 'timeZone: "Asia/Singapore"' in app_js
    assert "toISOString" in app_js
    assert "/api/assistant/stream" in app_js
    assert "quickComparePreset" in app_js


def test_index_has_four_core_pages_and_separated_scenario_lab() -> None:
    index = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    for control_id in ('id="play"', 'id="pause"', 'id="step"', 'id="scrub"'):
        assert control_id in index
    assert 'id="chat-form"' in index
    assert 'id="comparison-table"' in index
    assert 'id="quick-compare-warehouse"' in index
    assert 'id="playback-spotlight"' in index
    assert index.count("data-page-target=") == 4
    assert index.count("data-page=") == 4
    assert 'data-page="overview"' in index
    assert 'data-page="operations"' in index
    assert 'data-page="simulation"' in index
    assert 'data-page="assistant"' in index
    # Scenario panels live in the Scenario Lab (simulation) page, not inside operations.
    ops_section = index.split('data-page="operations"', 1)[1].split('data-page="simulation"', 1)[0]
    sim_section = index.split('data-page="simulation"', 1)[1].split('data-page="assistant"', 1)[0]
    assert 'id="scenario-panel"' not in ops_section
    assert 'id="scenario-panel"' in sim_section
    assert 'id="comparison-panel"' in sim_section
    assert 'id="playback-panel"' in sim_section
    assert 'data-page="crm"' not in index
    assert 'data-page="sales"' not in index
    assert 'data-page="inventory"' not in index
    assert 'data-page="accounting"' not in index
    assert 'id="overview-order-status"' in index
    assert 'id="overview-inventory-risk"' in index
    assert 'id="import-dataset-dialog"' in index
    for removed in ("custom-table-dialog", "replace-table-dialog", "row-editor-dialog"):
        assert f'id="{removed}"' not in index
