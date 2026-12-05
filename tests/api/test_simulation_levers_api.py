"""HTTP: the levers menu, and the two definition-override events, validated on arrival."""

from __future__ import annotations

from fastapi.testclient import TestClient


def _session(client: TestClient) -> str:
    return str(client.post("/api/sessions", json={"name": "s"}).json()["simulation_session_id"])


def test_levers_endpoint_lists_every_parameter(client: TestClient) -> None:
    body = client.get("/api/v1/simulation/levers").json()
    assert body["staff_pools"] and body["step_durations"] and body["process_parameters"]
    assert set(body["change_types"]) == {
        "staff",
        "step_duration",
        "process_parameter",
        "supplier_delivery",
        "stock_arrival",
        "new_order",
    }


def test_step_duration_and_parameter_events_run(client: TestClient) -> None:
    session = _session(client)
    for event in (
        {
            "event_type": "activity_duration_changed",
            "process_id": "order_to_cash",
            "activity_id": "pick_and_pack",
            "hours": "4",
        },
        {
            "event_type": "process_parameter_changed",
            "effective_day": "2",
            "process_id": "order_to_cash",
            "parameter": "customer_payment_delay_hours",
            "value": "72",
        },
    ):
        response = client.post(f"/api/sessions/{session}/events", json=event)
        assert response.status_code == 200, response.text
    run = client.post(f"/api/sessions/{session}/run", json={"horizon_days": 5})
    assert run.status_code == 200, run.text
    assert run.json()["actual_state_unchanged"] is True


def test_unknown_step_is_rejected_when_added(client: TestClient) -> None:
    response = client.post(
        f"/api/sessions/{_session(client)}/events",
        json={
            "event_type": "activity_duration_changed",
            "process_id": "order_to_cash",
            "activity_id": "teleport",
            "hours": "1",
        },
    )
    assert response.status_code == 422
    assert "allowed=" in response.json()["detail"]
