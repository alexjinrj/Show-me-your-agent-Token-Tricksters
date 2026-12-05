"""Skill discovery, prompt building, and progressive-disclosure loader."""

from agent.skills.loader import (
    SkillDocument,
    build_system_prompt,
    list_skills,
    load_skill,
    make_activate_skill_tool,
)

__all__ = [
    "SkillDocument",
    "build_system_prompt",
    "list_skills",
    "load_skill",
    "make_activate_skill_tool",
]
