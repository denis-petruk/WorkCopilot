"""Protect the Stage 1/2 module boundaries from inward dependency regressions."""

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


def _imports_rooted_at(path: Path, root: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            found.append(node.module or "")
    return [name for name in found if name.split(".", maxsplit=1)[0] == root]


def test_import_scan_detects_playwright_import(tmp_path: Path) -> None:  # PR-06
    module = tmp_path / "synthetic.py"
    module.write_text(
        "import playwright\n\n\ndef load():\n    from playwright.async_api import Error\n", encoding="utf-8"
    )
    assert _imports_rooted_at(module, "playwright") == ["playwright", "playwright.async_api"]


def test_src_never_imports_playwright() -> None:  # PR-06
    offenders = sorted(
        str(path.relative_to(_SOURCE)) for path in _SOURCE.rglob("*.py") if _imports_rooted_at(path, "playwright")
    )
    assert not offenders, offenders


def test_source_respects_inward_layering_and_deferred_boundaries() -> None:
    violations: list[str] = []
    for path in sorted(_SOURCE.rglob("*.py")):
        relative = path.relative_to(_SOURCE)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
        blocked: set[str] = set()
        if relative.parts[0] == "candidate":
            blocked.update(
                {
                    "job_automation.infrastructure",
                    "sqlite3",
                    "langchain",
                    "langchain_core",
                    "langchain_ollama",
                    "langgraph",
                    "patchright",
                    "pypdf",
                    "docx",
                }
            )
        if relative.parts[0] == "skills":
            blocked.update(
                {
                    "job_automation.infrastructure",
                    "sqlite3",
                    "langchain",
                    "langchain_ollama",
                    "ollama",
                    "langgraph",
                    "patchright",
                }
            )
        if relative.parts in (("skills", "models.py"), ("skills", "seed.py"), ("skills", "contracts.py")):
            blocked.add("job_automation.candidate")
        if relative.parts == ("candidate", "models.py"):
            blocked.add("job_automation.candidate.intake_contracts")
        if relative.parts == ("candidate", "privacy.py") or relative.parts[:2] == ("infrastructure", "llm"):
            blocked.add("job_automation.candidate.models")
        if relative.parts[:2] == ("infrastructure", "llm"):
            blocked.add("job_automation.candidate.extraction")
        for imported in _imports(path, tree):
            if any(imported == name or imported.startswith(name + ".") for name in blocked):
                violations.append(f"{relative} imports {imported}")
            root = imported.split(".", maxsplit=1)[0]
            if root in {"ollama", "langchain_ollama"} and relative != Path("infrastructure/llm/ollama.py"):
                violations.append(f"{relative} imports {imported} outside the single LLM adapter")
        deferred = {"Evidence", "SourceFragment"}
        retired = {"Outcome", "NestedAchievement", "SocialLink", "ProjectType", "Interests", "LegacyMigrationNotice"}
        violations.extend(
            f"{relative} defines {node.name}"
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name in deferred | retired
        )
    for migration in (_SOURCE / "infrastructure" / "storage" / "migrations").glob("000[12]*.sql"):
        assert "job_preferences" not in migration.read_text(encoding="utf-8").casefold()
    adapter = (_SOURCE / "infrastructure" / "llm" / "ollama.py").read_text(encoding="utf-8")
    for forbidden in ("ollama.Client", "ollama.AsyncClient", "ollama.chat", "ollama.generate", "ollama run"):
        assert forbidden not in adapter
    assert not violations, sorted(violations)


def test_skill_catalog_tables_are_owned_by_the_second_migration() -> None:
    migrations = _SOURCE / "infrastructure" / "storage" / "migrations"
    first, second, third, *_ = sorted(migrations.glob("0*.sql"))
    assert "create table job_preferences" in third.read_text(encoding="utf-8").casefold()
    assert "skill" not in first.read_text(encoding="utf-8").casefold()
    stage_two = second.read_text(encoding="utf-8").casefold()
    assert "create table skills" in stage_two
    assert "create table skill_relations" in stage_two
    assert "normalized_name" in stage_two


def test_jobs_domain_does_not_import_io_or_concrete_adapters() -> None:
    blocked = {
        "sqlite3",
        "pandas",
        "jobspy",
        "requests",
        "httpx",
        "ollama",
        "langchain_ollama",
        "job_automation.infrastructure",
        "job_automation.candidate",
    }
    for path in (_SOURCE / "jobs").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for imported in _imports(path, tree):
            assert not any(imported == name or imported.startswith(name + ".") for name in blocked), imported
