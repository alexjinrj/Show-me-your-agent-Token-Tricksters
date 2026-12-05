"""Skill-aware ToolRegistry managing typed ToolSpec entries and OpenAI schemas."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from agent.guardrails.input_guard import ALLOWED_AGENT_ACCESS
from agent.tools.contracts import ToolSpec


class ToolRegistry:
    """Central registry filtering visible tools by active skills and exporting schemas."""

    def __init__(self, specs: Iterable[ToolSpec[Any]] = ()) -> None:
        self._specs: dict[str, ToolSpec[Any]] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: ToolSpec[Any]) -> None:
        if not spec.name or spec.name in self._specs:
            raise ValueError(f"Tool name must be non-empty and unique: {spec.name!r}")
        if spec.access not in ALLOWED_AGENT_ACCESS:
            raise ValueError(f"Disallowed tool access mode: {spec.access!r}")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec[Any] | None:
        return self._specs.get(name)

    def specs(self) -> tuple[ToolSpec[Any], ...]:
        return tuple(self._specs.values())

    def active_specs(self, active_skills: Sequence[str] | None = None) -> tuple[ToolSpec[Any], ...]:
        """Return specs unlocked by core tags plus any currently activated skills."""

        allowed_tags = {"core"}
        if active_skills:
            allowed_tags.update(skill for skill in active_skills if skill)
        return tuple(
            spec
            for spec in self._specs.values()
            if spec.access in ALLOWED_AGENT_ACCESS
            and any(tag in allowed_tags for tag in spec.skill_tags)
        )

    def catalog(self, active_skills: Sequence[str] | None = None) -> list[dict[str, Any]]:
        """Serialize registered tool metadata (all tools if active_skills is None)."""

        selected = self.specs() if active_skills is None else self.active_specs(active_skills)
        return [spec.public_definition() for spec in selected]

    def openai_tool_schemas(
        self, active_skills: Sequence[str] | None = None
    ) -> list[dict[str, Any]]:
        """Export OpenAI Function Calling tool definitions for active skills."""

        return [spec.openai_schema() for spec in self.active_specs(active_skills)]
