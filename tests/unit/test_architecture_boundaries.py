from __future__ import annotations

import ast
from pathlib import Path

SOURCE_ROOT = Path(__file__).parents[2] / "src"

CORE_AGENT_MODULES = (
    "__init__.py",
    "runtime.py",
    "core/__init__.py",
    "core/graph.py",
    "core/llm.py",
    "governance/__init__.py",
    "governance/evaluation.py",
    "governance/observability.py",
    "governance/policies.py",
    "governance/prompt_security.py",
    "tools/__init__.py",
    "tools/contracts.py",
    "tools/executor.py",
    "tools/registry.py",
)


def _imports_from_file(path: Path) -> set[str]:
    roots: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", maxsplit=1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", maxsplit=1)[0])
    return roots


def imported_roots(package: str) -> set[str]:
    roots: set[str] = set()
    for path in (SOURCE_ROOT / package).rglob("*.py"):
        roots.update(_imports_from_file(path))
    return roots


def test_domain_does_not_depend_on_outer_layers() -> None:
    forbidden = {"ingest", "db", "agent", "api", "cli"}
    assert imported_roots("domain").isdisjoint(forbidden)


def test_core_agent_runtime_reaches_business_capabilities_through_tools() -> None:
    forbidden = {"domain", "ingest", "db", "api", "cli"}
    core_roots: set[str] = set()
    for module in CORE_AGENT_MODULES:
        core_roots.update(_imports_from_file(SOURCE_ROOT / "agent" / module))
    for skill_py in (SOURCE_ROOT / "agent" / "skills").glob("*.py"):
        core_roots.update(_imports_from_file(skill_py))
    assert core_roots.isdisjoint(forbidden)


def test_agent_tools_do_not_define_standalone_sqlalchemy_tables() -> None:
    for path in (SOURCE_ROOT / "agent" / "tools").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"MetaData", "Table"}, (
                    f"{path} must not define standalone SQL tables; register ORM models in src/db/"
                )
