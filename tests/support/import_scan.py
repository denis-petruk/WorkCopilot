"""Read a module's imports for the architecture tests."""

from __future__ import annotations

import ast
from importlib.util import resolve_name
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "job_automation"


def package_of(path: Path, root: Path = SOURCE) -> str:
    return ".".join(("job_automation", *path.parent.relative_to(root).parts))


def import_names(source: str, package: str) -> set[str]:
    """Every imported module and ``module.name``, relative imports resolved against ``package``."""
    imports: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module or ""
            imports.add(module)
            imports.update(f"{module}.{alias.name}" for alias in node.names)
    return imports


def absolute_modules(path: Path) -> list[str]:
    """The modules a file imports by absolute name."""
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.append(node.module)
    return found


def is_under(name: str, *prefixes: str) -> bool:
    return any(name == prefix or name.startswith(prefix + ".") for prefix in prefixes)
