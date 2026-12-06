"""Protect the Stage 1 module boundaries from inward dependency regressions."""

from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[1] / "src" / "job_automation"


def _imports(path: Path, tree: ast.AST) -> set[str]:
    package = ".".join(("job_automation", *path.parent.relative_to(_SOURCE).parts))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            imports.add(module)
            imports.update(f"{module}.{alias.name}" for alias in node.names)
    return imports


def test_stage_one_source_respects_inward_and_deferred_boundaries() -> None:
    violations: list[str] = []
    for path in sorted(_SOURCE.rglob("*.py")):
        relative = path.relative_to(_SOURCE)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
        blocked: set[str] = set()
        if relative.parts[0] == "candidate":
            blocked.update({
                "job_automation.infrastructure", "sqlite3", "langchain", "langchain_core",
                "langchain_ollama", "langgraph", "playwright", "pypdf", "docx",
            })
        if relative.parts == ("candidate", "models.py"):
            blocked.add("job_automation.candidate.intake_contracts")
        if relative.parts == ("candidate", "privacy.py") or relative.parts[:2] == ("infrastructure", "llm"):
            blocked.add("job_automation.candidate.models")
        if relative.parts[:2] == ("infrastructure", "llm"):
            blocked.add("job_automation.candidate.extraction")
        for imported in _imports(path, tree):
            if any(imported == name or imported.startswith(name + ".") for name in blocked):
                violations.append(f"{relative} imports {imported}")
        deferred = {"JobPreferences", "JobPreferencesRepository", "Evidence", "SourceFragment"}
        violations.extend(
            f"{relative} defines {node.name}"
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name in deferred
        )
    for migration in _SOURCE.rglob("*.sql"):
        assert "job_preferences" not in migration.read_text(encoding="utf-8").casefold()
    assert not violations, sorted(violations)
