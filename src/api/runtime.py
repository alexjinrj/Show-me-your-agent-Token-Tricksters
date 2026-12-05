"""Composition root registering reference tools + progressive skills onto AgentRuntime."""

from __future__ import annotations

from agent.core.llm import load_llm_client_from_env
from agent.guardrails.topic_guard import load_topic_guard_from_env
from agent.runtime import AgentRuntime
from agent.skills import make_activate_skill_tool
from agent.tools import ToolExecutor, ToolRegistry
from agent.tools.reference import (
    load_web_search_tools_from_env,
    make_simulation_tools,
    make_snapshot_tools,
)
from api.context import DemoContext
from db.agent_store import AgentStore


def build_runtime(context: DemoContext, *, use_llm: bool = True) -> AgentRuntime:
    """Assemble the AgentRuntime: activate_skill, snapshot and simulation tools, and
    ``web_search`` when ``TAVILY_API_KEY`` is set."""

    registry = ToolRegistry(
        [
            make_activate_skill_tool(),
            *make_snapshot_tools(context.load_snapshot, context.process_catalog),
            *make_simulation_tools(
                context.load_snapshot, context.simulations, context.process_catalog
            ),
            *load_web_search_tools_from_env(),
        ]
    )
    store = AgentStore(context.engine)
    llm_client = load_llm_client_from_env() if use_llm else None
    return AgentRuntime(
        ToolExecutor(registry, store.check_scope, store.audit),
        store,
        llm_client,
        topic_guard=load_topic_guard_from_env(),
    )
