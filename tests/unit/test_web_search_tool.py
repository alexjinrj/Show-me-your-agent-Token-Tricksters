"""web_search: only registered with a key, sends only the query, marks results external."""

from __future__ import annotations

import json
from typing import Any

import httpx

from agent.tools.contracts import ToolExecutionContext
from agent.tools.executor import ToolExecutor
from agent.tools.reference.web_tools import load_web_search_tools_from_env, make_web_search_tools
from agent.tools.registry import ToolRegistry

CTX = ToolExecutionContext(snapshot_id="snap-1", agent_run_id="run-1", conversation_id="conv-1")


def _executor(handler: Any) -> tuple[ToolExecutor, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    tools = make_web_search_tools("tvly-test", http_client=client)
    return ToolExecutor(ToolRegistry(tools), lambda _args, _snap: None), seen


def _call(executor: ToolExecutor, **args: Any) -> Any:
    result, _ = executor.execute_one(
        call_id="c1", tool_name="web_search", raw_arguments=json.dumps(args), ctx=CTX
    )
    return result


def test_not_registered_without_key() -> None:
    assert load_web_search_tools_from_env({}) == ()
    assert load_web_search_tools_from_env({"TAVILY_API_KEY": "  "}) == ()
    assert [t.name for t in load_web_search_tools_from_env({"TAVILY_API_KEY": "k"})] == [
        "web_search"
    ]


def test_returns_cited_external_sources() -> None:
    executor, seen = _executor(
        lambda _r: httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Gumbo price", "url": "https://example.com/a", "content": "x " * 500},
                    {"title": "bad", "url": "javascript:alert(1)", "content": "nope"},
                ]
            },
        )
    )
    result = _call(executor, query="gumbo mix wholesale price", recency="month")

    assert result.status == "ok"
    assert result.state_type == "external"
    assert [s["url"] for s in result.data["sources"]] == ["https://example.com/a"]
    assert len(result.data["sources"][0]["snippet"]) <= 601
    body = json.loads(seen[0].content)
    assert body["query"] == "gumbo mix wholesale price"
    assert body["time_range"] == "month"
    assert seen[0].headers["Authorization"] == "Bearer tvly-test"
    assert set(body) <= {
        "query",
        "topic",
        "max_results",
        "search_depth",
        "include_answer",
        "include_raw_content",
        "time_range",
    }


def test_errors_are_readable_for_the_model() -> None:
    executor, _ = _executor(lambda _r: httpx.Response(401, json={"detail": "bad key"}))
    result = _call(executor, query="exchange rate SGD CNY")
    assert result.status == "error"
    assert result.error_code == "WEB_SEARCH_FAILED"
    assert "key" in (result.error_message or "")

    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout")

    executor, _ = _executor(boom)
    assert _call(executor, query="exchange rate").error_code == "WEB_SEARCH_FAILED"


def test_query_is_bounded() -> None:
    executor, seen = _executor(lambda _r: httpx.Response(200, json={"results": []}))
    assert _call(executor, query="x" * 301).error_code == "INVALID_ARGUMENTS"
    assert seen == []
