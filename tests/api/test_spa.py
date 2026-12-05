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
    assert "node_timeline" in app_js
    assert "include_trace: true" in app_js
    assert "actual_state_unchanged" in app_js
    assert "/fork" in app_js
    assert 'timeZone: "Asia/Singapore"' in app_js
    assert "toISOString" in app_js
    assert "/api/assistant/stream" in app_js
    assert "openWhatIfFromEvidence" in app_js


def test_index_has_unified_operations_flow_map() -> None:
    index = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    for control_id in ('id="play"', 'id="pause"', 'id="step"', 'id="scrub"'):
        assert control_id in index
    assert 'id="chat-form"' in index
    assert 'id="ops-flow-canvas"' in index
    assert 'id="ops-canvas-world"' in index
    assert 'id="ops-canvas-nodes"' in index
    assert 'id="ops-canvas-controls"' in index
    assert 'id="ops-canvas-legend"' in index
    assert 'id="whatif-view-toggle"' in index
    assert 'id="ops-resource-pools"' not in index
    assert 'id="ops-mode-actual"' in index
    assert 'id="ops-mode-whatif"' in index
    assert 'id="whatif-run-btn"' in index
    assert 'id="ops-inspector-drawer"' in index
    assert index.count("data-page-target=") == 3
    assert index.count("data-page=") == 3
    assert 'data-page="overview"' in index
    assert 'data-page="operations"' in index
    assert 'data-page="assistant"' in index
    assert 'data-page="simulation"' not in index
    assert 'data-page="crm"' not in index
    assert 'data-page="sales"' not in index
    assert 'data-page="inventory"' not in index
    assert 'data-page="accounting"' not in index
    for chart_id in ("overview-kpis", "trend-sales", "trend-orders", "top-skus"):
        assert f'id="{chart_id}"' in index
    assert 'id="sidebar-ai-status"' in index
    assert "HomeNest" not in index
    assert "sidebar-note" not in index
    assert "Operating Model" in index
    assert 'id="import-dataset-dialog"' in index
    for removed in ("custom-table-dialog", "replace-table-dialog", "row-editor-dialog"):
        assert f'id="{removed}"' not in index
