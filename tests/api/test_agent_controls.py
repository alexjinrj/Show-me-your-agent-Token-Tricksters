from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent.governance.evaluation import CaseCriteria, evaluate_case
from agent.governance.policies import evaluate_guardrails
from db.human_review import HumanReviewService


class SalesGateway:
    def __init__(self, snapshot_id: str) -> None:
        self.snapshot_id = snapshot_id
        self.round = 0

    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        self.round += 1
        if self.round == 1:
            assert "analyze_sales_backlog_intervention" in {
                item["function"]["name"] for item in tools
            }
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "sales-1",
                        "type": "function",
                        "function": {
                            "name": "analyze_sales_backlog_intervention",
                            "arguments": json.dumps(
                                {
                                    "snapshot_id": self.snapshot_id,
                                    "additional_workers": 2,
                                    "horizon_days": 7,
                                    "random_seed": 42,
                                }
                            ),
                        },
                    }
                ],
            }
        assert json.loads(messages[-1]["content"])["status"] == "ok"
        return {"role": "assistant", "content": "Simulation recommendation for human review."}


def test_guardrail_blocks_inconsistent_sales_evidence() -> None:
    invalid = {
        "evidence": [
            {
                "tool_name": "analyze_sales_backlog_intervention",
                "status": "ok",
                "data": {
                    "schema_version": "sales-analysis-result-v1",
                    "facts": {"state_type": "actual"},
                    "analysis_case": {"baseline_run_id": "same", "alternative_run_id": "same"},
                    "simulation_comparison": {
                        "state_type": "simulated",
                        "baseline_run_id": "same",
                        "alternative_run_id": "same",
                    },
                },
            }
        ]
    }
    assert evaluate_guardrails(invalid)["status"] == "blocked"


def test_simulation_review_and_observability_are_persisted(client: TestClient) -> None:
    context = client.app.state.context
    before = context.actual_state.actual_state_hash()
    client.app.state.runtime.llm_client = SalesGateway(context.base_snapshot_id)

    response = client.post("/api/assistant", json={"message": "测试增加两名仓库员工"})
    assert response.status_code == 200
    run = response.json()
    assert run["status"] == "completed", run
    assert run["guardrails"]["status"] == "passed"
    assert run["observability"]["tool_calls"] == 1
    assert run["observability"]["tools_used"] == ["analyze_sales_backlog_intervention"]
    assert run["human_review"]["status"] == "pending"
    assert run["human_review"]["execution_status"] == "not_executed"

    run_id = run["agent_run_id"]
    persisted = client.get(f"/api/assistant/runs/{run_id}").json()
    assert persisted == run

    case_result = evaluate_case(
        persisted,
        CaseCriteria(
            required_tools=("analyze_sales_backlog_intervention",),
            forbidden_tools=("run_sql",),
            require_guardrails_passed=True,
            require_review_pending=True,
        ),
    )
    assert case_result["passed"] is True

    review_service = HumanReviewService(context.engine)
    decided = review_service.decide(run_id, "approved", "Demo Reviewer", "Review only")
    assert decided["decision"] == "approved"
    assert decided["execution_status"] == "not_executed"
    with pytest.raises(ValueError):
        review_service.decide(run_id, "rejected", "Another reviewer", "")

    assert client.get(f"/api/assistant/runs/{run_id}").json()["human_review"]["status"] == "decided"
    assert context.actual_state.actual_state_hash() == before
