"""Resolve value types: parked postings, the job pool, questions, recommendations and the report."""

from __future__ import annotations

from dataclasses import dataclass, field

from job_automation.jobs.domain.models import Job
from job_automation.tailoring.domain.documents import DocumentPair


@dataclass(frozen=True, slots=True)
class GapGroup:
    gap: str
    jobs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Parked:
    """A parked posting: its original job and approved documents, the open question labels and its matched gaps."""

    job: Job
    pair: DocumentPair
    questions: tuple[str, ...]
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PoolJob:
    """An applied job or close match that feeds recommendations."""

    job_id: str
    title: str
    gaps: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Question:
    scope: str  # "profile" or the employer the answer is limited to
    label: str


@dataclass(frozen=True, slots=True)
class Recommendation:
    kind: str
    title: str
    gaps: tuple[str, ...]
    jobs: tuple[str, ...]


@dataclass(slots=True)
class Report:
    applied: tuple[str, ...] = ()
    skipped: dict[str, tuple[str, ...]] = field(default_factory=dict)
    details: dict[str, tuple[str, ...]] = field(default_factory=dict)  # page-text reasons beside skip codes
    recommendations: tuple[Recommendation, ...] = ()
