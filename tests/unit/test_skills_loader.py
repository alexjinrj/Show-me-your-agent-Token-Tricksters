from __future__ import annotations

from agent.runtime import SYSTEM_RULES
from agent.skills import build_system_prompt, list_skills, load_skill, make_activate_skill_tool
from agent.tools.contracts import ToolExecutionContext


def test_skills_loader_discovers_only_coordinator_and_reference_specialist() -> None:
    skills = list_skills()
    slugs = {skill.slug for skill in skills}
    assert slugs == {"coordinator", "scenario-simulation"}
    for skill in skills:
        assert skill.name
        assert skill.description
        assert skill.body

    sim = load_skill("scenario-simulation")
    assert sim.tools == ("list_simulation_levers", "run_what_if_simulation")


def test_system_rules_progressive_disclosure_and_no_ghost_tools() -> None:
    coordinator = load_skill("coordinator")
    assert coordinator.body in SYSTEM_RULES
    assert SYSTEM_RULES == build_system_prompt()
    assert "activate_skill" in SYSTEM_RULES
    assert "scenario-simulation" in SYSTEM_RULES
    for ghost in (
        "get_business_context",
        "CASE-SO",
        "draft_business_action_plan",
        "search_public_events",
        "inventory-replenishment-analysis",
    ):
        assert ghost not in SYSTEM_RULES


def test_activate_skill_tool_returns_playbook_and_unlocked_tools() -> None:
    spec = make_activate_skill_tool()
    validated = spec.input_model.model_validate({"skill_name": "scenario-simulation"})
    ctx = ToolExecutionContext(snapshot_id="snap-1", agent_run_id="run-1", conversation_id="c-1")
    out = spec.handler(validated, ctx)
    assert out["activated_skill"] == "scenario-simulation"
    assert out["unlocked_tools"] == ["list_simulation_levers", "run_what_if_simulation"]
    assert "Scenario Simulation Playbook" in out["playbook"]
