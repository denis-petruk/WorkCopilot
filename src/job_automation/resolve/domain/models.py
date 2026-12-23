"""Resolve value types: a parked posting and its open questions."""

from __future__ import annotations

from dataclasses import dataclass

from job_automation.jobs.domain.models import Job
from job_automation.tailoring.domain.documents import DocumentPair


@dataclass(frozen=True, slots=True)
class Parked:
    """A parked posting: its original job and approved documents and the open question labels."""

    job: Job
    pair: DocumentPair
    questions: tuple[str, ...]
