"""The layer boundaries (domain, application, ports, infrastructure, entrypoints) and the LangGraph boundary.

``_file_violations`` holds the per-file rules; they run on the real source and on a planted bad tree.
"""

from __future__ import annotations

import ast
import re
import tomllib
from importlib.util import resolve_name
from pathlib import Path

from tests.support.import_scan import SOURCE, absolute_modules, import_names, is_under, package_of

_CONTEXTS = ("candidate", "jobs", "skills", "tailoring", "forms", "resolve")
_STORAGE_AND_FRAMEWORKS = (
    "job_automation.infrastructure", "sqlite3", "langchain", "langchain_ollama", "langgraph", "patchright"
)
_DOMAIN_BLOCKED = (
    "job_automation.infrastructure", "job_automation.entrypoints", "sqlite3", "patchright",
    *(f"job_automation.{context}.{layer}" for context in _CONTEXTS for layer in ("application", "ports")),
)
# what a file may not import, by the leading parts of its path under src/job_automation
_BLOCKED: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("candidate",), (*_STORAGE_AND_FRAMEWORKS, "langchain_core", "pypdf", "docx")),
    (("skills",), (*_STORAGE_AND_FRAMEWORKS, "ollama")),
    (("jobs",), ("sqlite3", "pandas", "jobspy", "requests", "httpx", "ollama", "langchain_ollama",
                 "job_automation.infrastructure", "job_automation.candidate")),
    (("skills", "domain", "models.py"), ("job_automation.candidate",)),
    (("skills", "domain", "seed.py"), ("job_automation.candidate",)),
    (("skills", "ports.py"), ("job_automation.candidate",)),
    (("candidate", "domain", "models.py"), ("job_automation.candidate.ports",)),
    (("candidate", "domain", "privacy.py"), ("job_automation.candidate.domain.models",)),
    (("infrastructure", "llm"), ("job_automation.candidate.domain.models",
                                 "job_automation.candidate.domain.extraction")),
    *(((context, "domain"), _DOMAIN_BLOCKED) for context in _CONTEXTS),
)  # fmt: skip
_DEFERRED_OR_RETIRED = {
    "Evidence", "SourceFragment", "Outcome", "NestedAchievement", "SocialLink", "ProjectType", "Interests",
    "LegacyMigrationNotice",
}
_OLLAMA_ADAPTER = Path("infrastructure/llm/ollama.py")
_OLLAMA_BYPASSES = ("ollama.Client", "ollama.AsyncClient", "ollama.chat", "ollama.generate", "ollama run")
# the assembly, the node files that pause for a person, the form tool loop and the composition root
_INTERRUPT_NODES = {Path("orchestration") / f"{name}_nodes.py" for name in ("document", "form", "resolve")}
_LANGGRAPH_ALLOWED = _INTERRUPT_NODES | {
    Path("orchestration/run_graph.py"), Path("orchestration/form_graph.py"), Path("entrypoints/bootstrap.py"),
}  # fmt: skip
_EDGES = Path("orchestration/run_edges.py")


def _private_imports(tree: ast.AST, package: str, root: Path) -> list[str]:
    """``_private`` names taken from another module of ours; a private helper module may be imported by name."""
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module or ""
        if module.split(".")[0] != "job_automation":
            continue
        for alias in node.names:
            is_module = (root.parent / Path(*module.split("."), alias.name)).with_suffix(".py").is_file()
            if alias.name.startswith("_") and not alias.name.startswith("__") and not is_module:
                found.append(f"private {module}.{alias.name}")
    return found


def _framework_violations(relative: Path, imported: list[str], tree: ast.AST) -> list[str]:
    """Playwright is never used; LangGraph and the edge functions have their own allow and block lists."""
    found = [f"playwright {name}" for name in imported if is_under(name, "playwright")]
    if relative not in _LANGGRAPH_ALLOWED:
        found += [f"langgraph {name}" for name in imported if is_under(name, "langgraph")]
    if relative == _EDGES:
        blocked = ("langgraph", "langchain", "job_automation.infrastructure.llm")
        found += [f"edges {name}" for name in imported
                  if is_under(name, *blocked) or name.split(".")[0].startswith("langchain")]
    if relative in _INTERRUPT_NODES:
        used = [
            f"{node.module}.{alias.name}"
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module and is_under(node.module, "langgraph")
            for alias in node.names
        ]
        if used != ["langgraph.types.interrupt"]:
            found.append(f"more than interrupt {used}")
    return found


def _layer_violations(relative: Path, imports: set[str]) -> list[str]:
    parts, found = relative.parts, []
    blocked = [name for prefix, names in _BLOCKED if parts[: len(prefix)] == prefix for name in names]
    found += [f"layer {name}" for name in imports if is_under(name, *blocked)]
    if parts[0] in _CONTEXTS and parts[1] == "domain":
        found += [f"domain {name}" for name in imports if name.split(".")[0].startswith("langchain")]
    if relative != _OLLAMA_ADAPTER:
        found += [f"ollama {name}" for name in imports if name.split(".")[0] in {"ollama", "langchain_ollama"}]
    if parts[0] not in {"entrypoints", "__main__.py"}:
        found += [f"entrypoints {name}" for name in imports if is_under(name, "job_automation.entrypoints")]
    if parts[0] == "infrastructure":
        uses = tuple(f"job_automation.{context}.application" for context in _CONTEXTS)
        found += [f"use case {name}" for name in imports if name.startswith(uses)]
    return found


def _file_violations(root: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        relative, text = path.relative_to(root), path.read_text(encoding="utf-8")
        tree, package = ast.parse(text, filename=str(relative)), package_of(path, root)
        found = _layer_violations(relative, import_names(text, package))
        found += _framework_violations(relative, absolute_modules(path), tree)
        found += _private_imports(tree, package, root)
        classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
        found += [f"retired {node.name}" for node in classes if node.name in _DEFERRED_OR_RETIRED]
        # a domain's own structural types stay beside the policy that needs them
        if relative.parts[0] in _CONTEXTS and path.name != "ports.py" and relative.parts[1] != "domain":
            found += [f"protocol {node.name}" for node in classes
                      if any(ast.unparse(base).endswith("Protocol") for base in node.bases)]
        if relative == _OLLAMA_ADAPTER:
            found += [f"bypass {word}" for word in _OLLAMA_BYPASSES if word in text]
        violations += [f"{relative.as_posix()}: {violation}" for violation in found]
    return violations


def test_the_source_keeps_every_per_file_rule() -> None:
    assert _file_violations(SOURCE) == []


_PLANTED = {
    "forms/application/a.py": "import playwright\nclass Port(Protocol): ...\nclass Outcome: ...\n",
    "jobs/domain/b.py": "import langchain_core\nfrom job_automation.jobs.application import service\nimport httpx\n",
    "infrastructure/c.py": "from job_automation.forms.application.service import FormRequest\nimport ollama\n",
    "shared/d.py": "from job_automation.entrypoints import app\nimport langgraph.graph\n",
    "orchestration/run_edges.py": "import langchain_core\nfrom job_automation.infrastructure.llm import port\n",
    "orchestration/form_nodes.py": "from langgraph.types import Command\n",
    "skills/e.py": "from job_automation.infrastructure.llm.recommend import _tag, public\n",
    "infrastructure/llm/ollama.py": "ollama.chat\n",
}
_EXPECTED = (
    "a.py: playwright playwright", "a.py: protocol Port", "a.py: retired Outcome", "b.py: domain langchain_core",
    "b.py: layer job_automation.jobs.application", "b.py: layer httpx",
    "c.py: use case job_automation.forms.application.service", "c.py: ollama ollama",
    "d.py: entrypoints job_automation.entrypoints.app", "d.py: langgraph langgraph.graph",
    "run_edges.py: edges langchain_core", "run_edges.py: edges job_automation.infrastructure.llm",
    "form_nodes.py: more than interrupt", "e.py: private job_automation.infrastructure.llm.recommend._tag",
    "ollama.py: bypass ollama.chat",
)  # fmt: skip


def test_each_rule_reports_a_planted_violation(tmp_path: Path) -> None:
    for name, text in _PLANTED.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    found = "\n".join(_file_violations(tmp_path))
    assert not [expected for expected in _EXPECTED if expected not in found], found
    assert "private job_automation.infrastructure.llm.recommend.public" not in found


def test_every_context_has_its_layers_and_the_root_stays_empty() -> None:
    for context in _CONTEXTS:
        assert (SOURCE / context / "ports.py").is_file(), context
        assert (SOURCE / context / "domain" / "__init__.py").is_file(), context
    assert {path.name for path in SOURCE.glob("*.py")} == {"__init__.py", "__main__.py"}
    assert (SOURCE / _EDGES).is_file() and (SOURCE / "orchestration" / "form_graph.py").is_file()


def test_each_table_is_owned_by_its_migration() -> None:
    migrations = sorted((SOURCE / "infrastructure" / "storage" / "migrations").glob("0*.sql"))
    first, second, third = (path.read_text(encoding="utf-8").casefold() for path in migrations[:3])
    assert "create table job_preferences" in third and "job_preferences" not in first + second
    assert "skill" not in first
    assert all(word in second for word in ("create table skills", "create table skill_relations", "normalized_name"))


def test_langgraph_dependency_pinned() -> None:
    project = tomllib.loads((SOURCE.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    specs = {re.split(r"[<>=!~\[ ;]", entry, maxsplit=1)[0]: entry for entry in project["dependencies"]}
    for name in ("langgraph", "langgraph-checkpoint-sqlite"):
        match = re.match(r"^[\w.-]+>=(\d+)\.\d+,<(\d+)$", specs[name])
        assert match and int(match[2]) == int(match[1]) + 1, specs[name]
    assert specs["langgraph"].startswith("langgraph>=1.0,<2")
