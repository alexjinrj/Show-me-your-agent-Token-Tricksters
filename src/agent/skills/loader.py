"""Load SKILL.md playbooks from src/agent/skills as the single source of truth."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

SKILLS_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class SkillDocument:
    slug: str
    name: str
    description: str
    body: str
    path: Path


def _parse_skill_file(path: Path) -> SkillDocument:
    text = path.read_text(encoding="utf-8").strip()
    name = path.parent.name
    description = ""
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            meta = yaml.safe_load(parts[1]) or {}
            if isinstance(meta, dict):
                name = str(meta.get("name") or name)
                description = str(meta.get("description") or "")
            body = parts[2].strip()
    return SkillDocument(
        slug=path.parent.name,
        name=name,
        description=description,
        body=body,
        path=path,
    )


def list_skills(skills_dir: Path | None = None) -> list[SkillDocument]:
    """Discover all valid SKILL.md documents sorted by directory name."""

    root = SKILLS_DIR if skills_dir is None else skills_dir
    skills: list[SkillDocument] = []
    for path in sorted(root.glob("*/SKILL.md")):
        skills.append(_parse_skill_file(path))
    return skills


def load_skill(slug: str, skills_dir: Path | None = None) -> SkillDocument:
    """Load one skill document by folder slug or frontmatter name."""

    for skill in list_skills(skills_dir):
        if skill.slug == slug or skill.name == slug:
            return skill
    raise FileNotFoundError(f"Skill not found: {slug}")


def build_system_prompt(skills_dir: Path | None = None) -> str:
    """Assemble the coordinator system prompt from SKILL.md files."""

    skills = list_skills(skills_dir)
    coordinator = next(
        (s for s in skills if s.slug == "coordinator"),
        None,
    )
    if coordinator is None:
        raise FileNotFoundError("Missing required coordinator/SKILL.md")

    specialist_lines = [
        f"- **{skill.name}**: {skill.description}"
        for skill in skills
        if skill.slug != "coordinator" and skill.description
    ]
    if not specialist_lines:
        return coordinator.body
    return (
        coordinator.body
        + "\n\n## Available Specialist Skills\n\n"
        + "\n".join(specialist_lines)
    )
