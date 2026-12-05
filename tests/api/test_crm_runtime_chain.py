from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.core.llm import OpenAIClient
from api.app import create_app
from db.models import ToolCallAuditRow


def test_http_gateway_three_domains_and_restart_persistence(client: TestClient) -> None:
    context = client.app.state.context
    before = context.actual_state.counts()
    snapshot_hash = context.base_manifest().content_hash
    requests: list[dict[str, Any]] = []
    calls = [
        ("get_actual_state_summary", {"snapshot_id": context.base_snapshot_id}),
        (
            "list_inventory_reorder_candidates",
            {"snapshot_id": context.base_snapshot_id, "top_n": 2},
        ),
        ("get_crm_summary", {}),
        ("recommend_resolution", {"complaint_id": "CASE-SO74695"}),
        ("draft_customer_reply", {"complaint_id": "CASE-SO74695", "tone": "empathetic"}),
    ]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            assert self.path == "/v1/chat/completions"
            assert self.headers["Authorization"] == "Bearer test-crm-secret"
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            assert {
                "get_data_catalog",
                "query_snapshot_records",
                "compare_snapshot_periods",
                "query_enterprise_history",
            } <= {t["function"]["name"] for t in payload["tools"]}
            assert "SAME canonical snapshot" in payload["messages"][0]["content"]
            if len(requests) == 1:
                reply = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call-{index}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                        for index, (name, arguments) in enumerate(calls)
                    ],
                }
            else:
                tool_messages = [item for item in payload["messages"] if item["role"] == "tool"]
                assert len(tool_messages) == 5
                results = [json.loads(item["content"]) for item in tool_messages]
                assert all(item["status"] == "ok" for item in results)
                assert results[2]["data"]["summary"]["customerCount"] == 486
                assert results[3]["reference_id"] == context.base_snapshot_id
                assert results[3]["data"]["data_scope"]["canonical_snapshot_mapped"] is True
                assert results[4]["data"]["result"]["status"] == "Unsent draft"
                reply = {
                    "role": "assistant",
                    "content": "已生成多域分析与未发送草稿，Actual State 未改变。",
                }
            encoded = json.dumps({"choices": [{"message": reply}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client.app.state.runtime.llm_client = OpenAIClient(
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        api_key="test-crm-secret",
    )
    try:
        response = client.post("/api/assistant", json={"message": "分析销售库存和 CASE-SO74695"})
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert response.status_code == 200
    run = response.json()
    assert run["status"] == "completed"
    assert len(run["evidence"]) == 5
    assert context.crm_proposals.list() == []  # The LLM never submits/approves a proposal.

    with Session(context.engine) as db:
        audits = db.scalars(
            select(ToolCallAuditRow).where(ToolCallAuditRow.agent_case_id == run["agent_run_id"])
        ).all()
        assert {row.id for row in audits} == {item["tool_call_id"] for item in run["evidence"]}
    with TestClient(create_app(client.app.state.settings)) as restarted:
        assert restarted.get(f"/api/assistant/runs/{run['agent_run_id']}").json() == run
    assert context.actual_state.counts() == before
    assert context.base_manifest().content_hash == snapshot_hash


def test_disabled_gateway_keeps_crm_tools_and_snapshot_intact(client: TestClient) -> None:
    client.app.state.runtime.llm_client = None
    disabled = client.post("/api/assistant", json={"message": "Investigate CASE-SO74695"}).json()
    assert disabled["status"] == "disabled"
    assert disabled["evidence"] == []
    assert client.app.state.context.crm.summary()["serviceCaseCount"] == 100
