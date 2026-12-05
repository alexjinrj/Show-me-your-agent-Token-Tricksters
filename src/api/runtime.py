"""Composition root wiring StateStore, DataSnapshot tools, Skills, and LLM client."""

from __future__ import annotations

import os

from agent.core.llm import load_llm_client_from_env
from agent.runtime import AgentRuntime
from agent.tools.catalog import (
    build_sales_tool_registry,
    register_crm_intervention_tools,
    register_crm_tools,
    register_external_tools,
    register_inventory_tools,
    register_retrieval_tools,
    register_workbench_tools,
)
from agent.tools.crm.intervention import CRMInterventionTools
from agent.tools.crm.tools import CRMAgentTools
from agent.tools.executor import ToolExecutor
from agent.tools.external.web import PublicEventTools, TavilySearch
from agent.tools.inventory.tools import InventoryAgentTools
from agent.tools.retrieval.tools import RetrievalTools
from agent.tools.sales.tools import SalesAgentTools
from agent.tools.workbench.service import Workbench
from api.context import DemoContext
from db.runtime_store import SQLRuntimeStore


def build_runtime(context: DemoContext, *, use_llm: bool = True) -> AgentRuntime:
    registry = build_sales_tool_registry(SalesAgentTools(context.engine))
    register_crm_tools(registry, CRMAgentTools(context.crm))
    register_inventory_tools(registry, InventoryAgentTools(context.engine))
    register_retrieval_tools(
        registry,
        RetrievalTools(context.crm, context.enterprise_state()),
    )
    register_crm_intervention_tools(
        registry,
        CRMInterventionTools(context.actual_state, context.simulations, context.crm),
        context.base_snapshot_id,
    )
    register_workbench_tools(
        registry,
        Workbench(context.engine, context.base_snapshot_id),
        context.base_snapshot_id,
    )

    tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
    search_client = (
        TavilySearch(tavily_key)
        if os.getenv("BC_ENABLE_WEB_SEARCH") == "1" and tavily_key
        else None
    )
    register_external_tools(registry, PublicEventTools(search_client))

    store = SQLRuntimeStore(context.engine)
    llm_client = load_llm_client_from_env() if use_llm else None
    manifest = context.base_manifest()
    return AgentRuntime(
        ToolExecutor(registry, store.check_scope, store.audit),
        store,
        context.base_snapshot_id,
        llm_client,
        snapshot_as_of_time=manifest.as_of_time.isoformat(),
        snapshot_created_at=manifest.created_at.isoformat(),
    )
