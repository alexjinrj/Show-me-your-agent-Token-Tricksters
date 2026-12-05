from __future__ import annotations

from agent.runtime import SYSTEM_RULES
from agent.skills import build_system_prompt, list_skills, load_skill


def test_skills_loader_discovers_all_skills() -> None:
    skills = list_skills()
    slugs = {skill.slug for skill in skills}
    assert slugs == {
        "coordinator",
        "crm-service-recovery",
        "inventory-replenishment",
        "sales-backlog",
        "sales-exceptions",
        "sales-scenarios",
    }
    for skill in skills:
        assert skill.name
        assert skill.description
        assert skill.body


def test_system_rules_loaded_from_coordinator_skill() -> None:
    coordinator = load_skill("coordinator")
    assert coordinator.body in SYSTEM_RULES
    assert SYSTEM_RULES == build_system_prompt()
    assert "Available Specialist Skills" in SYSTEM_RULES
    assert "inventory-replenishment-analysis" in SYSTEM_RULES
