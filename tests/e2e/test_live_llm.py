"""Live acceptance test hitting a running API configured with OPENAI_API_KEY."""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.request import Request, urlopen

import pytest


@pytest.mark.live
@pytest.mark.skipif(
    not os.getenv("BC_LIVE_API_URL"),
    reason="Set BC_LIVE_API_URL (e.g. http://127.0.0.1:8000) to run live OpenAI acceptance",
)
def test_live_openai_acceptance() -> None:
    """Verify live tool calling, persistence, and immutable snapshot against a running server."""

    api_url = os.environ["BC_LIVE_API_URL"].rstrip("/")

    def call(path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        request = Request(
            api_url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=310) as response:
            return dict(json.load(response))

    # Step 1: Ensure the live server actually has an LLM key configured and capture snapshot hash.
    if not call("/api/assistant/status")["enabled"]:
        pytest.skip("OPENAI_API_KEY is not configured on target server")
    before = call("/api/snapshot")["manifest"]["content_hash"]
    conversation_id = None

    # Step 2: Run multi-domain tool chains in one conversation and check persistence/immutability.
    prompts = (
        ("请查看当前经营快照，概括积压订单、逾期订单和补货风险。", {"inspect_snapshot"}),
        ("按客户统计状态为 backlog 的销售订单数量，列出前 5 名。", {"query_snapshot_records"}),
        ("哪些订单因为缺货被卡住了？按商品统计数量和金额。", {"query_snapshot_records"}),
        (
            "如果仓库多加 1 名工人，未来 30 天会怎样？随机种子 42，说明这是模拟结果。",
            {"activate_skill", "run_what_if_simulation"},
        ),
    )
    for prompt, expected in prompts:
        run = call("/api/assistant", {"message": prompt, "conversation_id": conversation_id})
        assert run["status"] == "completed", f"Live acceptance failed: {run['reply']}"
        assert run["evidence"], "Expected business tool evidence from live run"
        assert all(item["status"] == "ok" for item in run["evidence"])
        assert expected <= {item["tool_name"] for item in run["evidence"]}
        assert call(f"/api/assistant/runs/{run['agent_run_id']}") == run
        conversation_id = run["conversation_id"]

    # Step 3: Verify Actual State remained completely unchanged across all LLM runs.
    assert call("/api/snapshot")["manifest"]["content_hash"] == before
