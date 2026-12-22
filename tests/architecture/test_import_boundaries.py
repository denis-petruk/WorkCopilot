"""Protect the hexagonal layer boundaries (domain, application, ports, infrastructure, entrypoints)."""

from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path

from tests.support.import_scan import SOURCE as _SOURCE
from tests.support.import_scan import absolute_modules, import_names, is_under, package_of


def _imports_rooted_at(path: Path, root: str) -> list[str]:
    return [name for name in absolute_modules(path) if name.split(".", maxsplit=1)[0] == root]


def _imports(path: Path) -> set[str]:
    return import_names(path.read_text(encoding="utf-8"), package_of(path))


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


_STORAGE_AND_FRAMEWORKS = (
    "job_automation.infrastructure", "sqlite3", "langchain", "langchain_ollama", "langgraph", "patchright"
)
# what a file may not import, by the leading parts of its path under src/job_automation
_BLOCKED: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("candidate",), (*_STORAGE_AND_FRAMEWORKS, "langchain_core", "pypdf", "docx")),
    (("skills",), (*_STORAGE_AND_FRAMEWORKS, "ollama")),
    (("skills", "domain", "models.py"), ("job_automation.candidate",)),
    (("skills", "domain", "seed.py"), ("job_automation.candidate",)),
    (("skills", "ports.py"), ("job_automation.candidate",)),
    (("candidate", "domain", "models.py"), ("job_automation.candidate.ports",)),
    (("candidate", "domain", "privacy.py"), ("job_automation.candidate.domain.models",)),
    (("infrastructure", "llm"), ("job_automation.candidate.domain.models",
                                 "job_automation.candidate.domain.extraction")),
)
_DEFERRED = {"Evidence", "SourceFragment"}
_RETIRED = {"Outcome", "NestedAchievement", "SocialLink", "ProjectType", "Interests", "LegacyMigrationNotice"}


def _layering_violations(path: Path) -> list[str]:
    relative = path.relative_to(_SOURCE)
    blocked = [name for parts, names in _BLOCKED if relative.parts[: len(parts)] == parts for name in names]
    found: list[str] = []
    for imported in _imports(path):
        if is_under(imported, *blocked):
            found.append(f"{relative} imports {imported}")
        single_adapter = relative == Path("infrastructure/llm/ollama.py")
        if imported.split(".", maxsplit=1)[0] in {"ollama", "langchain_ollama"} and not single_adapter:
            found.append(f"{relative} imports {imported} outside the single LLM adapter")
    found.extend(
        f"{relative} defines {node.name}"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(relative)))
        if isinstance(node, ast.ClassDef) and node.name in _DEFERRED | _RETIRED
    )
    return found


def test_source_respects_inward_layering_and_deferred_boundaries() -> None:
    violations = [found for path in sorted(_SOURCE.rglob("*.py")) for found in _layering_violations(path)]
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
    for path in (_SOURCE / "jobs").rglob("*.py"):
        for imported in _imports(path):
            assert not is_under(imported, *blocked), imported


_CONTEXTS = ("candidate", "jobs", "skills", "tailoring", "forms", "resolve")
_DOMAIN_BLOCKED_PREFIXES = (
    "job_automation.infrastructure",
    "job_automation.entrypoints",
    "job_automation.entrypoints.bootstrap",
    "sqlite3",
    "patchright",
    *(f"job_automation.{context}.application" for context in _CONTEXTS),
    *(f"job_automation.{context}.ports" for context in _CONTEXTS),
)


def _domain_violations(imported: set[str]) -> list[str]:
    found = [name for name in imported if is_under(name, *_DOMAIN_BLOCKED_PREFIXES)]
    found += [name for name in imported if name.split(".", maxsplit=1)[0].startswith("langchain")]
    return sorted(set(found))


def test_domain_purity_scan_detects_outward_imports() -> None:
    source = (
        "import sqlite3\n"
        "from langchain_core.messages import BaseMessage\n"
        "from job_automation.jobs.application import service\n"
        "from job_automation.infrastructure.storage import sqlite\n"
        "from job_automation.entrypoints import bootstrap\n"
        "import patchright\n"
        "from job_automation.entrypoints import app\n"
    )
    found = _domain_violations(import_names(source, "job_automation.jobs.domain"))
    assert "sqlite3" in found and "patchright" in found
    assert "langchain_core.messages" in found and "job_automation.entrypoints.bootstrap" in found
    assert "job_automation.jobs.application" in found and "job_automation.entrypoints.app" in found
    assert _domain_violations({"job_automation.jobs.ports", "job_automation.forms.ports.PagePort"}) == [
        "job_automation.forms.ports.PagePort",
        "job_automation.jobs.ports",
    ]
    assert any(name.startswith("job_automation.infrastructure") for name in found)
    assert _domain_violations(import_names("from job_automation.shared.ids import stable_id\n", "x")) == []


def test_each_context_domain_package_is_pure() -> None:
    domains = [_SOURCE / context / "domain" for context in _CONTEXTS if (_SOURCE / context / "domain").is_dir()]
    assert len(domains) >= 5
    violations: list[str] = []
    for domain in domains:
        for path in sorted(domain.rglob("*.py")):
            relative = path.relative_to(_SOURCE).as_posix()
            violations.extend(f"{relative} imports {name}" for name in _domain_violations(_imports(path)))
    assert not violations, violations


# The composition root, settings and CLI live in entrypoints; nothing else (benchmarks included) imports them.
_ENTRYPOINT_CLIENTS = {"entrypoints", "__main__.py"}


def test_only_entrypoints_import_entrypoints() -> None:
    offenders: list[str] = []
    for path in sorted(_SOURCE.rglob("*.py")):
        relative = path.relative_to(_SOURCE)
        if relative.parts[0] in _ENTRYPOINT_CLIENTS:
            continue
        offenders.extend(
            f"{relative} imports {name}"
            for name in _imports(path)
            if is_under(name, "job_automation.entrypoints")
        )
    assert not offenders, offenders


def _application_imports(imported: set[str]) -> list[str]:
    return sorted(
        name
        for name in imported
        if any(name.startswith(f"job_automation.{c}.application") for c in _CONTEXTS)
    )


def test_application_import_scan_detects_adapter_to_use_case_imports() -> None:
    source = "from job_automation.forms.application.service import FormRequest\n"
    found = _application_imports(import_names(source, "x"))
    assert found == ["job_automation.forms.application.service", "job_automation.forms.application.service.FormRequest"]
    assert _application_imports(import_names("from job_automation.forms.ports import FormRequest\n", "x")) == []


def test_infrastructure_adapters_never_import_application_use_cases() -> None:
    offenders = [
        f"{path.relative_to(_SOURCE)} imports {name}"
        for path in sorted((_SOURCE / "infrastructure").rglob("*.py"))
        for name in _application_imports(import_names(path.read_text(encoding="utf-8"), "job_automation.infra"))
    ]
    assert not offenders, offenders


def test_every_context_has_a_ports_module_and_defines_application_protocols_only_there() -> None:
    offenders: list[str] = []
    for context in _CONTEXTS:
        assert (_SOURCE / context / "ports.py").is_file(), context
        for path in sorted((_SOURCE / context).rglob("*.py")):
            if path.name == "ports.py" or path.relative_to(_SOURCE).parts[1] == "domain":
                continue  # a domain's own structural types stay beside the policy that needs them
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ClassDef) and any(ast.unparse(b).endswith("Protocol") for b in node.bases):
                    offenders.append(f"{path.relative_to(_SOURCE)} defines Protocol {node.name}")
    assert not offenders, offenders


def test_every_context_has_a_domain_package() -> None:
    missing = [context for context in _CONTEXTS if not (_SOURCE / context / "domain" / "__init__.py").is_file()]
    assert not missing, missing


def _root_module_names(package: Path) -> set[str]:
    """File names of the ``*.py`` modules sitting directly in ``package`` (no subpackages)."""
    return {path.name for path in package.glob("*.py")}


def test_package_root_holds_only_init_and_main() -> None:
    assert _root_module_names(_SOURCE) == {"__init__.py", "__main__.py"}


def test_root_module_scan_detects_extra_root_module(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    for name in ("__init__.py", "__main__.py", "foo.py"):
        (package / name).write_text("", encoding="utf-8")
    assert _root_module_names(package) - {"__init__.py", "__main__.py"} == {"foo.py"}


def _is_module(dotted: str) -> bool:
    """A private helper module (``entrypoints/_intake.py``) may be imported by name; private functions may not."""
    return (_SOURCE.parent / Path(*dotted.split("."))).with_suffix(".py").is_file()


def _private_imports(source: str, package: str) -> list[str]:
    """Names imported from another module whose last segment is ``_private`` (dunder names are fine)."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module or ""
            if module.split(".")[0] != "job_automation":
                continue  # third-party private names are not ours to rule on
            found.extend(
                f"{module}.{a.name}"
                for a in node.names
                if a.name.startswith("_") and not a.name.startswith("__") and not _is_module(f"{module}.{a.name}")
            )
    return found


def test_private_import_scan_detects_underscore_names() -> None:
    source = "from job_automation.infrastructure.llm.recommend import _tag, public\nfrom x import __version__\n"
    assert _private_imports(source, "job_automation.a") == ["job_automation.infrastructure.llm.recommend._tag"]


def test_no_module_imports_a_private_name_from_another_module() -> None:
    offenders = [
        f"{path.relative_to(_SOURCE).as_posix()} imports {name}"
        for path in sorted(_SOURCE.rglob("*.py"))
        for name in _private_imports(path.read_text(encoding="utf-8"), package_of(path))
    ]
    assert not offenders, offenders
