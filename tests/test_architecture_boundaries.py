"""Architecture, capability, and drift guards for the front-end feature."""

from __future__ import annotations

import ast
from pathlib import Path

from application.orchestrator import build_default_serde

SRC = Path(__file__).resolve().parents[1] / "src"
FORBIDDEN = {
    "domain": {"application", "infrastructure", "persistence", "presentation"},
    "application": {"infrastructure", "persistence", "presentation"},
    "infrastructure": {"persistence", "presentation"},
    "persistence": {"infrastructure", "presentation"},
}
WEB_PACKAGES = {"fastapi", "starlette", "uvicorn"}


def _imports(tree: ast.AST) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def test_inward_only_imports_and_web_package_confinement() -> None:
    violations: list[str] = []
    for py_file in sorted(SRC.rglob("*.py")):
        layer = py_file.relative_to(SRC).parts[0]
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for module in _imports(tree):
            root = module.split(".")[0]
            if layer in FORBIDDEN and root in FORBIDDEN[layer]:
                violations.append(f"{py_file}: imports {module}")
            if root in WEB_PACKAGES and layer != "presentation":
                violations.append(f"{py_file}: web package outside presentation ({module})")
            if root in {"frontend", "tests"}:
                violations.append(f"{py_file}: imports {module}")
    assert violations == []


def test_no_submit_capability_surface() -> None:
    offenders: list[str] = []
    for py_file in sorted(SRC.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in {
                "submit_application",
                "submit_job_application",
                "submit_final_form",
            }:
                offenders.append(f"{py_file}:{node.lineno}: {node.name}")
            decorators = getattr(node, "decorator_list", [])
            for decorator in decorators:
                if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Attribute):
                    continue
                first = decorator.args[0] if decorator.args else None
                path = first.value if isinstance(first, ast.Constant) else ""
                if decorator.func.attr in {"get", "post", "put", "delete"} and isinstance(path, str):
                    lowered = path.lower()
                    if any(word in lowered for word in ("submit", "click", "evaluate")):
                        offenders.append(f"{py_file}:{node.lineno}: route {path}")
    assert offenders == []


def test_msgpack_allowlist_is_pinned_and_deque_free() -> None:
    serializer = build_default_serde()
    allowed = serializer._allowed_msgpack_modules  # noqa: SLF001 - pinned capability guard
    assert len(allowed) == 38
    assert all(entry != "deque" for entry in allowed)


def test_test_lane_env_is_read_only_in_orchestrator_and_web_api() -> None:
    readers = {
        py_file.name
        for py_file in SRC.rglob("*.py")
        if "JOB_AGENT_TEST_LANE" in py_file.read_text(encoding="utf-8")
    }
    assert readers == {"orchestrator.py", "web_api.py"}


def test_terminal_cli_surface_is_retired() -> None:
    assert not (SRC / "presentation" / "cli.py").exists()
    terminal_modules = {"argparse", "getpass"}
    offenders: list[str] = []
    for py_file in sorted(SRC.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                offenders.extend(
                    f"{py_file}:{node.lineno}: import {alias.name}"
                    for alias in node.names
                    if alias.name.split(".")[0] in terminal_modules
                )
            elif isinstance(node, ast.ImportFrom):
                module = (node.module or "").split(".")[0]
                if module in terminal_modules:
                    offenders.append(f"{py_file}:{node.lineno}: from {node.module}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "input":
                offenders.append(f"{py_file}:{node.lineno}: input()")
    assert offenders == []


def test_single_zero_argument_entry_point() -> None:
    text = (SRC.parent / "pyproject.toml").read_text(encoding="utf-8")
    scripts = text.split("[project.scripts]", 1)[1].split("[", 1)[0]
    entries = [line.strip() for line in scripts.splitlines() if "=" in line]
    assert entries == ['job-agent = "presentation.web_api:web_main"']
