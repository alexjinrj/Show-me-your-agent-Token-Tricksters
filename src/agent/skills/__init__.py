"""Skill discovery and prompt assembly for the Agent runtime."""

from agent.skills.loader import (
    SKILLS_DIR,
    SkillDocument,
    build_system_prompt,
    list_skills,
    load_skill,
)

__all__ = [
    "SKILLS_DIR",
    "SkillDocument",
    "build_system_prompt",
    "list_skills",
    "load_skill",
]
