"""S31-01 / scope 1: LangGraph runtime dependencies are pinned with an upper major bound."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
PIN = re.compile(r"^(?P<name>[A-Za-z0-9_.-]+)>=(?P<low>\d+)\.(?P<minor>\d+),<(?P<high>\d+)$")


def _dependency_specs() -> dict[str, str]:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    specs: dict[str, str] = {}
    for entry in data["project"]["dependencies"]:
        name = re.split(r"[<>=!~\[ ;]", entry, maxsplit=1)[0]
        specs[name] = entry
    return specs


def test_langgraph_dependency_pinned() -> None:
    specs = _dependency_specs()
    for name in ("langgraph", "langgraph-checkpoint-sqlite"):
        assert name in specs, f"{name} missing from [project].dependencies"
        match = PIN.match(specs[name])
        assert match is not None, f"{specs[name]!r} is not '>=X.Y,<X+1'"
        assert int(match["high"]) == int(match["low"]) + 1, (
            f"{specs[name]!r} upper bound must be the next major"
        )
    assert "langgraph" in specs and specs["langgraph"].startswith("langgraph>=1.0,<2")


# --- S31-02: import boundary for the orchestration package (D1, R2) ---

SOURCE = Path(__file__).resolve().parents[2] / "src" / "job_automation"
# the assembly, the node files that pause for a person, the form tool loop and the composition root
INTERRUPT_NODES = {Path("orchestration") / f"{name}_nodes.py" for name in ("document", "form", "resolve")}
LANGGRAPH_ALLOWED = INTERRUPT_NODES | {
    Path("orchestration") / "run_graph.py",
    Path("orchestration") / "form_graph.py",
    Path("entrypoints") / "bootstrap.py",
}
EDGES_FILE = Path("orchestration") / "run_edges.py"
EDGES_FORBIDDEN = ("langgraph", "langchain", "job_automation.infrastructure.llm")


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append(node.module)
    return found


def _is_under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def _boundary_violations(root: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        for module in _imported_modules(path):
            if _is_under(module, "langgraph") and rel not in LANGGRAPH_ALLOWED:
                violations.append(f"{rel}: imports {module}")
            root_name = module.split(".")[0]
            forbidden = any(_is_under(module, p) for p in EDGES_FORBIDDEN)
            if rel == EDGES_FILE and (forbidden or root_name.startswith("langchain")):
                violations.append(f"{rel}: imports {module}")
    return violations


def test_langgraph_import_boundary() -> None:
    assert (SOURCE / EDGES_FILE).is_file(), "orchestration/run_edges.py must exist (S31-02)"
    assert (SOURCE / "orchestration" / "form_graph.py").is_file(), "orchestration/form_graph.py must exist (S36-04, D1)"
    assert _boundary_violations(SOURCE) == []


def test_node_files_import_only_interrupt_from_langgraph() -> None:
    for rel in INTERRUPT_NODES:
        tree = ast.parse((SOURCE / rel).read_text(encoding="utf-8"))
        imported = [
            f"{node.module}.{alias.name}"
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module and _is_under(node.module, "langgraph")
            for alias in node.names
        ]
        assert imported == ["langgraph.types.interrupt"], rel


def test_boundary_rule_reports_domain_langgraph_import(tmp_path: Path) -> None:
    domain = tmp_path / "jobs" / "domain"
    domain.mkdir(parents=True)
    (domain / "bad.py").write_text("import langgraph.graph\n", encoding="utf-8")
    assert _boundary_violations(tmp_path) == ["jobs/domain/bad.py: imports langgraph.graph"]


def test_boundary_rule_reports_edges_llm_import(tmp_path: Path) -> None:
    orch = tmp_path / "orchestration"
    orch.mkdir(parents=True)
    (orch / "run_edges.py").write_text(
        "from job_automation.infrastructure.llm import port\nimport langchain_core\n",
        encoding="utf-8",
    )
    violations = _boundary_violations(tmp_path)
    assert "orchestration/run_edges.py: imports job_automation.infrastructure.llm" in violations
    assert "orchestration/run_edges.py: imports langchain_core" in violations
