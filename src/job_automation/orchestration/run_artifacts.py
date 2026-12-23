"""Reading stored artifacts back, and the refusal when one differs from its recorded sha256."""

from __future__ import annotations

import json
from typing import TypeVar

from pydantic import BaseModel

from job_automation.shared.errors import DomainError

_M = TypeVar("_M", bound=BaseModel)


class ArtifactMismatch(DomainError):
    """A document's sha256 differs from the ref recorded for it: nothing is uploaded (fail-closed)."""

    code = "artifact_mismatch"


def model_of(cls: type[_M], data: object) -> _M:
    """A domain model from its JSON dump (JSON mode turns lists back into the tuples the models declare)."""
    return cls.model_validate_json(json.dumps(data))
