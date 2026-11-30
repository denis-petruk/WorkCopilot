"""Architecture guards for the target ``job_automation`` namespace."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET_ROOT = PROJECT_ROOT / "src" / "job_automation"
LEGACY_PACKAGES = {"domain", "application", "infrastructure", "persistence", "presentation"}

# Legacy module path -> phase that removes the bridge. Empty in phase 1.
LEGACY_TO_TARGET_BRIDGES: dict[str, str] = {}

REQUIRED_RUNTIME_DEPENDENCIES = {"fastapi", "langgraph", "pydantic", "langchain-ollama"}
FORBIDDEN_RUNTIME_DEPENDENCIES = {
    "alembic",
    "auth0",
    "firebase",
    "psycopg",
    "psycopg2",
    "sqlalchemy",
    "supabase",
}
SUBMIT_SURFACE_NAMES = {
    "click_final",
    "evaluate",
    "shell",
    "submit",
    "submit_application",
    "submit_final_form",
    "submit_job_application",
}
SUBMIT_ROUTE_TOKENS = ("submit", "click", "evaluate")
ROUTE_METHODS = {"get", "post", "put", "delete", "patch"}


def _target_modules() -> list[Path]:
    return sorted(TARGET_ROOT.rglob("*.py"))


def _imports(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append((node.lineno, node.module))
    return modules


def _runtime_dependency_names() -> set[str]:
    manifest = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    names: set[str] = set()
    for requirement in manifest["project"]["dependencies"]:
        match = re.match(r"[A-Za-z0-9_.-]+", requirement)
        assert match is not None, f"unparseable requirement: {requirement}"
        names.add(match.group(0).casefold())
    return names


def test_target_package_does_not_import_legacy_modules() -> None:
    violations = [
        f"{path.relative_to(PROJECT_ROOT)}:{lineno}: imports {module}"
        for path in _target_modules()
        for lineno, module in _imports(path)
        if module.split(".")[0] in LEGACY_PACKAGES
    ]
    assert violations == []


def test_legacy_bridge_allowlist_is_empty() -> None:
    for legacy_module, removal_phase in LEGACY_TO_TARGET_BRIDGES.items():
        bridge_path = PROJECT_ROOT / legacy_module
        assert bridge_path.is_file(), f"missing bridge module: {legacy_module}"
        assert removal_phase.strip(), f"missing removal phase for bridge: {legacy_module}"
        imported_roots = {module.split(".")[0] for _, module in _imports(bridge_path)}
        assert "job_automation" in imported_roots, (
            f"bridge module does not import the target package: {legacy_module}"
        )
    assert LEGACY_TO_TARGET_BRIDGES == {}


def test_declared_stack_matches_manifest() -> None:
    runtime = _runtime_dependency_names()
    assert REQUIRED_RUNTIME_DEPENDENCIES <= runtime, (
        f"declared stack missing: {sorted(REQUIRED_RUNTIME_DEPENDENCIES - runtime)}"
    )
    assert not FORBIDDEN_RUNTIME_DEPENDENCIES & runtime, (
        f"forbidden runtime dependencies: {sorted(FORBIDDEN_RUNTIME_DEPENDENCIES & runtime)}"
    )
    violations = [
        f"{path.relative_to(PROJECT_ROOT)}:{lineno}: imports {module}"
        for path in _target_modules()
        for lineno, module in _imports(path)
        if module.split(".")[0] in FORBIDDEN_RUNTIME_DEPENDENCIES
    ]
    assert violations == []


def test_no_submit_capability_surface() -> None:
    offenders: list[str] = []
    for path in _target_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = node.name.casefold()
                if name in SUBMIT_SURFACE_NAMES or "submit" in name:
                    offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}: {node.name}")
            for decorator in getattr(node, "decorator_list", []):
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                first = decorator.args[0] if decorator.args else None
                route = first.value if isinstance(first, ast.Constant) else ""
                if decorator.func.attr in ROUTE_METHODS and isinstance(route, str):
                    if any(token in route.casefold() for token in SUBMIT_ROUTE_TOKENS):
                        offenders.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}: route {route}")
    assert offenders == []
