"""Stored JSON artifacts, read back by sha256 and refused when they differ."""

from __future__ import annotations

import hashlib
import json
from typing import Any, TypeVar

from pydantic import BaseModel

from job_automation.jobs.application.pipeline import (
    PipelinePorts,
)
from job_automation.orchestration.run_edges import (
    ArtifactRef,
)
from job_automation.shared.errors import DomainError

_T = TypeVar("_T")
_M = TypeVar("_M", bound=BaseModel)


class ArtifactMismatch(DomainError):
    """A document's sha256 differs from the ref recorded for it: nothing is uploaded (fail-closed)."""

    code = "artifact_mismatch"


def _digest(data: object) -> str:
    """sha256 of the canonical JSON of an artifact: the same on write and on read, whatever the file layout."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def json_ref(name: str, data: object) -> ArtifactRef:
    return {"relpath": name, "sha256": _digest(data)}


def model_of(cls: type[_M], data: object) -> _M:
    """A domain model from its JSON dump (JSON mode turns lists back into the tuples the models declare)."""
    return cls.model_validate_json(json.dumps(data))


def load_json(ports: PipelinePorts, key: str, ref: ArtifactRef) -> Any:
    """Read a JSON artifact back by ref; a missing or changed file is refused (fail-closed)."""
    raw = ports.read(key, ref["relpath"]) if ports.read is not None else None
    if raw is None:
        raise ArtifactMismatch(f"artifact missing: {ref['relpath']}")
    data = json.loads(raw)
    if _digest(data) != ref["sha256"]:
        raise ArtifactMismatch(f"artifact sha256 differs from its recorded ref: {ref['relpath']}")
    return data
