"""SHA-256 keyed JSON file cache implementing application.ports.CacheStore."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_segment(label: str, value: str) -> str:
    if (
        not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
        or "\x00" in value
        or not _SAFE_SEGMENT_RE.fullmatch(value)
    ):
        raise ValueError(f"Invalid cache {label}: {value!r}")
    return value


class JsonFileCache:
    """Stores and loads Pydantic models as JSON files keyed by content SHA-256."""

    def __init__(self, root_dir: Path | str = ".cache") -> None:
        self.root_dir = Path(root_dir)

    def _entry_path(self, namespace: str, key: str) -> Path:
        safe_ns = _validate_segment("namespace", namespace)
        safe_key = _validate_segment("key", key)
        root_resolved = self.root_dir.resolve()
        target = self.root_dir / safe_ns / f"{safe_key}.json"
        if not target.resolve().is_relative_to(root_resolved):
            raise ValueError(f"Cache path escapes root directory: {namespace!r}/{key!r}")
        return target

    def load(self, namespace: str, key: str, schema: type[T]) -> T | None:
        target = self._entry_path(namespace, key)
        if not target.is_file():
            return None
        return schema.model_validate_json(target.read_text(encoding="utf-8"))

    def save(self, namespace: str, key: str, model: BaseModel) -> Path:
        target = self._entry_path(namespace, key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(model.model_dump_json(indent=2))
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        os.replace(tmp, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target
