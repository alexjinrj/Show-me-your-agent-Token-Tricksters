"""Progressive-disclosure SKILL.md loader and on-demand `activate_skill` tool builder."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from agent.tools.contracts import ToolExecutionContext, ToolSpec

SKILLS_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class SkillDocument:
    slug: str
    name: str
    description: str
    tools: tuple[str, ...]
    body: str
    path: Path


def _parse_skill_file(path: Path) -> SkillDocument:
    text = path.read_text(encoding="utf-8").strip()
    name = path.parent.name
    description = ""
    tools: tuple[str, ...] = ()
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            meta = yaml.safe_load(parts[1]) or {}
            if isinstance(meta, dict):
                name = str(meta.get("name") or name)
                description = str(meta.get("description") or "")
                raw_tools = meta.get("tools")
                if isinstance(raw_tools, list):
                    tools = tuple(str(t).strip() for t in raw_tools if str(t).strip())
            body = parts[2].strip()
    return SkillDocument(
        slug=path.parent.name,
        name=name,
        description=description,
        tools=tools,
        body=body,
        path=path,
    )


def list_skills(skills_dir: Path | None = None) -> list[SkillDocument]:
    """Discover all valid SKILL.md documents sorted by directory name."""

    root = SKILLS_DIR if skills_dir is None else skills_dir
    return [_parse_skill_file(path) for path in sorted(root.glob("*/SKILL.md"))]


def load_skill(slug: str, skills_dir: Path | None = None) -> SkillDocument:
    """Load one skill document by folder slug or frontmatter name."""

    for skill in list_skills(skills_dir):
        if skill.slug == slug or skill.name == slug:
            return skill
    raise FileNotFoundError(f"Skill not found: {slug}")


def build_system_prompt(skills_dir: Path | None = None) -> str:
    """Assemble the coordinator system prompt plus progressive-disclosure skill index."""

    skills = list_skills(skills_dir)
    coordinator = next((s for s in skills if s.slug == "coordinator"), None)
    if coordinator is None:
        raise FileNotFoundError("Missing required coordinator/SKILL.md")

    specialist_lines = [
        (
            f"- **{skill.name}**: {skill.description} "
            f"(unlocked tools: {', '.join(skill.tools) or 'none'})"
        )
        for skill in skills
        if skill.slug != "coordinator" and skill.description
    ]
    if not specialist_lines:
        return coordinator.body
    return (
        coordinator.body
        + "\n\n## Available Specialist Skills (Call `activate_skill` on demand)\n\n"
        + "\n".join(specialist_lines)
    )


class ActivateSkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill_name: str = Field(
        min_length=1,
        max_length=80,
        description="Name of the specialist skill to activate (e.g. 'scenario-simulation').",
    )


def make_activate_skill_tool(skills_dir: Path | None = None) -> ToolSpec[ActivateSkillInput]:
    """Create the built-in progressive-disclosure `activate_skill` core tool."""

    def activate_skill(
        inp: ActivateSkillInput,
        ctx: ToolExecutionContext,
    ) -> dict[str, Any]:
        _ = ctx
        try:
            doc = load_skill(inp.skill_name.strip(), skills_dir=skills_dir)
        except FileNotFoundError as exc:
            available = [
                s.name for s in list_skills(skills_dir) if s.slug != "coordinator"
            ]
            raise ValueError(
                f"Unknown skill {inp.skill_name!r}; available specialist skills: {available}"
            ) from exc

        if doc.slug == "coordinator":
            raise ValueError("coordinator skill is already loaded in base context.")

        return {
            "activated_skill": doc.name,
            "unlocked_tools": list(doc.tools),
            "playbook": doc.body,
        }

    return ToolSpec(
        name="activate_skill",
        description=(
            "Load a specialist skill's playbook and unlock its specialized tools for the rest "
            "of this conversation turn."
        ),
        input_model=ActivateSkillInput,
        access="read",
        handler=activate_skill,
        skill_tags=("core",),
        state_type="control",
    )
