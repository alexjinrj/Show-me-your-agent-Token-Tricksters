from __future__ import annotations

import ast
from pathlib import Path

SOURCE_ROOT = Path(__file__).parents[2] / "src"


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


def test_core_agent_framework_reaches_business_capabilities_only_through_reference_tools() -> None:
    forbidden = {"domain", "ingest", "db", "api", "cli"}
    ref_dir = (SOURCE_ROOT / "agent" / "tools" / "reference").resolve()
    core_roots: set[str] = set()
    for path in (SOURCE_ROOT / "agent").rglob("*.py"):
        if ref_dir in path.resolve().parents:
            continue
        core_roots.update(_imports_from_file(path))
    assert core_roots.isdisjoint(forbidden)


def test_api_context_and_views_do_not_import_agent() -> None:
    targets = [SOURCE_ROOT / "api" / "context.py", *(SOURCE_ROOT / "api" / "views").rglob("*.py")]
    for path in targets:
        assert "agent" not in _imports_from_file(path), f"{path} must not import agent"


def test_agent_modules_do_not_define_standalone_sqlalchemy_tables() -> None:
    for path in (SOURCE_ROOT / "agent").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"MetaData", "Table"}, (
                    f"{path} must not define standalone SQL tables; register ORM models in src/db/"
                )
