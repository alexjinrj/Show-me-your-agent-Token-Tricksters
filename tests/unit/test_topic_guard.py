"""Off-topic guardrail: regex fast path, semantic check, safe fallback, and graph wiring."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import httpx
import pytest

from agent import AgentRuntime, ToolExecutor, ToolRegistry
from agent.guardrails.topic_guard import (
    IN_SCOPE_EXAMPLES,
    OUT_OF_SCOPE_EXAMPLES,
    TopicGuard,
    load_topic_guard_from_env,
    openai_embedder,
)
from agent.skills import make_activate_skill_tool

AMBIGUOUS_OFF_TOPIC = "Explain how photosynthesis works in plants"
AMBIGUOUS_BUSINESS = "Are we going to run out of anything before next month?"


def _fake_embedder(calls: list[Sequence[str]]) -> Any:
    """In-scope examples point one way, off-topic examples the other."""

    def embed(texts: Sequence[str]) -> list[list[float]]:
        calls.append(list(texts))
        out = []
        for text in texts:
            if text in IN_SCOPE_EXAMPLES or text == AMBIGUOUS_BUSINESS:
                out.append([1.0, 0.1])
            elif text in OUT_OF_SCOPE_EXAMPLES or text == AMBIGUOUS_OFF_TOPIC:
                out.append([0.1, 1.0])
            else:
                out.append([0.7, 0.7])
        return out

    return embed


@pytest.mark.parametrize(
    "message",
    [
        "告诉我什么叫做 OOP？我最近在学 Python",
        "给我出几道练习题吧",
        "What is object-oriented programming?",
        "写一首关于秋天的诗",
    ],
)
def test_regex_blocks_obvious_off_topic(message: str) -> None:
    result = TopicGuard().check(message)
    assert result["verdict"] == "out_of_scope"
    assert result["method"] == "regex_off_topic"


@pytest.mark.parametrize(
    "message",
    [
        "先告诉我为什么有一个是阻塞状态？原因是什么",
        "Which orders are overdue?",
        "NW-10256 现在在哪一步",
        "为什么？",
        "你好",
        "OOP 模型里的 object tracer 是什么意思",
    ],
)
def test_business_questions_and_follow_ups_pass(message: str) -> None:
    assert TopicGuard().check(message)["verdict"] == "in_scope"


def test_semantic_check_decides_what_regex_cannot() -> None:
    calls: list[Sequence[str]] = []
    guard = TopicGuard(embedder=_fake_embedder(calls))
    off = guard.check(AMBIGUOUS_OFF_TOPIC)
    assert (off["verdict"], off["method"]) == ("out_of_scope", "semantic")
    assert off["off_topic_score"] > off["in_scope_score"]
    assert guard.check(AMBIGUOUS_BUSINESS)["verdict"] == "in_scope"
    # Example vectors are embedded once and reused.
    assert sum(1 for c in calls if len(c) > 1) == 1


def test_mixed_message_goes_to_semantic_check() -> None:
    calls: list[Sequence[str]] = []
    result = TopicGuard(embedder=_fake_embedder(calls)).check("写一段 Python 代码帮我算库存周转")
    assert result["method"] == "semantic"


def test_embedding_outage_falls_back_to_allowing() -> None:
    def broken(_texts: Sequence[str]) -> list[list[float]]:
        raise httpx.ConnectError("down")

    result = TopicGuard(embedder=broken).check(AMBIGUOUS_OFF_TOPIC)
    assert (result["verdict"], result["method"]) == ("in_scope", "embedding_unavailable")


def test_openai_embedder_and_env_loading() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        inputs = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            json={"data": [{"index": i, "embedding": [float(i), 1.0]} for i in range(len(inputs))]},
        )

    embed = openai_embedder(
        "k",
        "emb-1",
        "https://emb.example/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert embed(["a", "b"]) == [[0.0, 1.0], [1.0, 1.0]]
    assert str(seen[0].url) == "https://emb.example/v1/embeddings"
    assert json.loads(seen[0].content)["model"] == "emb-1"

    assert load_topic_guard_from_env({}).embedder is None
    guard = load_topic_guard_from_env(
        {"EMBEDDING_API_KEY": "k", "EMBEDDING_MODEL": "m", "TOPIC_GUARD_MARGIN": "0.1"}
    )
    assert guard.embedder is not None and guard.margin == 0.1


class _MemoryStore:
    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}

    def save(self, run: dict[str, Any]) -> None:
        self.runs[run["agent_run_id"]] = run

    def load(self, run_id: str) -> dict[str, Any] | None:
        return self.runs.get(run_id)

    def recent_turns(self, conversation_id: str, *, limit: int = 6) -> list[Any]:
        return []


class _NeverCalledLLM:
    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        raise AssertionError("off-topic turns must not reach the model")


def test_off_topic_turn_is_refused_without_calling_the_model() -> None:
    executor = ToolExecutor(ToolRegistry([make_activate_skill_tool()]), lambda a, s: None)
    runtime = AgentRuntime(executor, _MemoryStore(), _NeverCalledLLM(), topic_guard=TopicGuard())
    run = runtime.run("告诉我什么叫做 OOP？我最近在学 Python", snapshot_id="snap-1")
    assert run["status"] == "blocked"
    assert run["prompt_security"]["categories"] == ["off_topic"]
    assert "经营分析助手" in run["reply"]
    assert run["evidence"] == []
