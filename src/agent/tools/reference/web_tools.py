"""Optional public web search (Tavily), for facts outside the company's data.

Registered only when ``TAVILY_API_KEY`` is set. Results are public, unverified web snippets:
the tool marks them ``state_type="external"`` so the UI and the model never mix them up with
the company's actual state, and every snippet keeps its source URL.

Privacy: the search query (only the query, never snapshot data) is sent to Tavily.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agent.tools.contracts import ToolExecutionContext, ToolSpec
from agent.tools.executor import ToolRejected

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
SNIPPET_CHARS = 600


class WebSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        min_length=2,
        max_length=300,
        description=(
            "A short public-web search query. Never include customer names, order numbers or "
            "other private company data."
        ),
    )
    topic: Literal["general", "news", "finance"] = Field(
        default="general", description="news = recent articles; finance = prices, markets."
    )
    recency: Literal["any", "day", "week", "month", "year"] = Field(
        default="any", description="Only results published within this period."
    )
    max_results: int = Field(default=5, ge=1, le=8)


def _source(item: Mapping[str, Any]) -> dict[str, Any] | None:
    url = str(item.get("url") or "")
    if not url.startswith(("https://", "http://")):
        return None
    snippet = " ".join(str(item.get("content") or "").split())
    return {
        "title": str(item.get("title") or url)[:200],
        "url": url,
        "snippet": snippet[:SNIPPET_CHARS] + ("…" if len(snippet) > SNIPPET_CHARS else ""),
        "published_date": item.get("published_date"),
    }


def make_web_search_tools(
    api_key: str | None, *, http_client: httpx.Client | None = None
) -> tuple[ToolSpec[Any], ...]:
    """Return the ``web_search`` tool, or nothing when no API key is configured."""

    if not api_key or not api_key.strip():
        return ()
    key = api_key.strip()
    client = http_client or httpx.Client(timeout=20.0, follow_redirects=False)

    def web_search(inp: WebSearchInput, ctx: ToolExecutionContext) -> dict[str, Any]:
        _ = ctx
        body: dict[str, Any] = {
            "query": inp.query,
            "topic": inp.topic,
            "max_results": inp.max_results,
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
        }
        if inp.recency != "any":
            body["time_range"] = inp.recency
        try:
            response = client.post(
                TAVILY_SEARCH_URL, json=body, headers={"Authorization": f"Bearer {key}"}
            )
        except httpx.HTTPError as exc:
            raise ToolRejected(
                "WEB_SEARCH_FAILED", "Web search is unreachable or timed out."
            ) from exc
        if response.status_code in {401, 403}:
            raise ToolRejected("WEB_SEARCH_FAILED", "Web search API key was rejected.")
        if response.status_code == 429:
            raise ToolRejected("WEB_SEARCH_FAILED", "Web search rate limit or quota reached.")
        if response.status_code >= 400:
            raise ToolRejected(
                "WEB_SEARCH_FAILED", f"Web search returned HTTP {response.status_code}."
            )
        try:
            results = response.json().get("results") or []
        except ValueError as exc:
            raise ToolRejected("WEB_SEARCH_FAILED", "Web search returned invalid JSON.") from exc
        sources = [s for s in (_source(item) for item in results) if s is not None]
        return {
            "query": inp.query,
            "sources": sources,
            "note": (
                "Public web snippets, not company data and not verified. Cite the source URL "
                "for any figure you use, and keep it separate from snapshot numbers."
            ),
        }

    spec = ToolSpec(
        name="web_search",
        description=(
            "Search the public web for facts outside the company snapshot: market prices, "
            "supplier or industry news, regulations, holidays, exchange rates. Returns titles, "
            "URLs and short snippets. Do not use it for anything the snapshot already holds, "
            "and never put private company data in the query."
        ),
        input_model=WebSearchInput,
        access="read",
        handler=web_search,
        skill_tags=("core",),
        state_type="external",
    )
    return (spec,)


def load_web_search_tools_from_env(
    environ: Mapping[str, str] | None = None,
) -> tuple[ToolSpec[Any], ...]:
    env = os.environ if environ is None else environ
    return make_web_search_tools(env.get("TAVILY_API_KEY"))
