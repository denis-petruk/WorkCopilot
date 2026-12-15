"""Prompt registry guard (S24-03, design D4/D6).

Every module-level ``*_VERSION = "<str>"`` under ``infrastructure/llm/`` plus
``SCORER_VERSION`` in ``benchmarks/facts.py`` must have a matching section in
``docs/prompts.md``. Source is read by AST only; no LLM module is imported.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LLM_DIR = ROOT / "src" / "job_automation" / "infrastructure" / "llm"
SCORER_FILE = ROOT / "src" / "job_automation" / "benchmarks" / "facts.py"
TAILORING_FILE = ROOT / "src" / "job_automation" / "tailoring" / "domain" / "documents.py"
PROMPTS_MD = ROOT / "docs" / "prompts.md"

Constants = dict[str, tuple[Path, str]]


def _version_assignments(path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[str, str]] = []
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        for target in targets:
            if (
                isinstance(target, ast.Name)
                and target.id.endswith("_VERSION")
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                found.append((target.id, value.value))
    return found


def collect_version_constants(
    llm_dir: Path, scorer_file: Path | None = None, tailoring_file: Path | None = None
) -> Constants:
    constants: Constants = {}
    for path in sorted(llm_dir.glob("*.py")):
        for name, value in _version_assignments(path):
            constants[name] = (path, value)
    if scorer_file is not None:
        for name, value in _version_assignments(scorer_file):
            if name == "SCORER_VERSION":
                constants[name] = (scorer_file, value)
    if tailoring_file is not None:
        for name, value in _version_assignments(tailoring_file):
            if name == "TAILORING_VERSION":
                constants[name] = (tailoring_file, value)
    return constants


def parse_prompt_registry(md: str) -> dict[str, str]:
    """Map constant name -> documented version, from ``## <id>`` sections."""
    registry: dict[str, str] = {}
    for section in re.split(r"^## ", md, flags=re.MULTILINE)[1:]:
        version: str | None = None
        constant: str | None = None
        for line in section.splitlines():
            if line.startswith("Version:"):
                version = line.split(":", 1)[1].strip()
            elif line.startswith("Constant:"):
                constant = re.split(r"[.:]", line.split(":", 1)[1].strip())[-1]
        if version is not None and constant is not None:
            registry[constant] = version
    return registry


def check_registry(constants: Constants, registry: dict[str, str]) -> list[str]:
    errors: list[str] = []
    for name, (path, value) in sorted(constants.items()):
        if name not in registry:
            errors.append(f"{name} ({path}) has no section in {PROMPTS_MD}")
        elif registry[name] != value:
            errors.append(
                f"{name} ({path}) is {value!r} but {PROMPTS_MD} documents {registry[name]!r}"
            )
    return errors


def test_registry_matches_current_code() -> None:
    constants = collect_version_constants(LLM_DIR, SCORER_FILE, TAILORING_FILE)
    registry = parse_prompt_registry(PROMPTS_MD.read_text(encoding="utf-8"))
    assert len(constants) == 8, sorted(constants)
    assert check_registry(constants, registry) == []


def test_registry_rejects_version_mismatch(tmp_path: Path) -> None:
    llm = tmp_path / "llm"
    llm.mkdir()
    (llm / "x.py").write_text('X_VERSION = "x-v2"\n', encoding="utf-8")
    md = "## x-v1\nVersion: x-v1\nConstant: x.X_VERSION\n"
    errors = check_registry(collect_version_constants(llm), parse_prompt_registry(md))
    assert len(errors) == 1
    assert "X_VERSION" in errors[0]
    assert "x.py" in errors[0]


def test_registry_rejects_missing_section(tmp_path: Path) -> None:
    llm = tmp_path / "llm"
    llm.mkdir()
    (llm / "y.py").write_text('Y_VERSION = "y-v1"\n', encoding="utf-8")
    errors = check_registry(collect_version_constants(llm), {})
    assert len(errors) == 1
    assert "Y_VERSION" in errors[0]
    assert "y.py" in errors[0]


def test_registry_scorer_mismatch(tmp_path: Path) -> None:
    llm = tmp_path / "llm"
    llm.mkdir()
    facts = tmp_path / "facts.py"
    facts.write_text('SCORER_VERSION = "factual-scorer-v2"\n', encoding="utf-8")
    md = "## Scorer versions\nVersion: factual-scorer-v1\nConstant: facts.py:SCORER_VERSION\n"
    constants = collect_version_constants(llm, facts)
    errors = check_registry(constants, parse_prompt_registry(md))
    assert len(errors) == 1
    assert "SCORER_VERSION" in errors[0]
    assert "facts.py" in errors[0]
