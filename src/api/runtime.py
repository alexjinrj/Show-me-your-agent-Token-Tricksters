"""Composition root registering reference tools + progressive skills onto AgentRuntime."""

from __future__ import annotations

from agent.core.llm import load_llm_client_from_env
from agent.runtime import AgentRuntime
from agent.skills import make_activate_skill_tool
from agent.tools import ToolExecutor, ToolRegistry
from agent.tools.reference import make_simulation_tools, make_snapshot_tools
from api.context import DemoContext
from db.runtime_store import SQLRuntimeStore


def build_runtime(context: DemoContext, *, use_llm: bool = True) -> AgentRuntime:
    """Assemble the stateless AgentRuntime with the 3 reference tools + activate_skill."""

    registry = ToolRegistry(
        [
            make_activate_skill_tool(),
            *make_snapshot_tools(context.load_snapshot, context.process_catalog),
            *make_simulation_tools(context.load_snapshot, context.simulations),
        ]
    )
    store = SQLRuntimeStore(context.engine)
    llm_client = load_llm_client_from_env() if use_llm else None
    return AgentRuntime(
        ToolExecutor(registry, store.check_scope, store.audit),
        store,
        llm_client,
    )
