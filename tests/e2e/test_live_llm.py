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
        (
            "请调用销售汇总和库存补货候选工具，给出当前风险并引用工具证据。",
            {"get_actual_state_summary", "list_inventory_reorder_candidates"},
        ),
        (
            "请调用库存策略比较工具，比较未来3天补货策略，种子42，说明结果是模拟而非实际采购。",
            {"compare_inventory_replenishment_strategies"},
        ),
        (
            "请调用 get_crm_summary、recommend_resolution 分析 CASE-SO74695，并调用 "
            "draft_customer_reply 起草回复。引用统一快照证据，标明订单服务异常是派生而非真实投诉；"
            "不要发送回复、创建审批、退款或发货。",
            {"get_crm_summary", "recommend_resolution", "draft_customer_reply"},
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
