"""The same file is read again after the reading changed, and what was left out can be listed (synthetic)."""

from __future__ import annotations

from datetime import UTC, datetime

from job_automation.candidate.domain.contacts import unplaced_lines
from job_automation.candidate.domain.intake import RESUME_EXTRACTION_VERSION, ExtractedResume
from tests.support.intake_fakes import MemoryRepo, load_resume

_NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)
_SOURCE = """Pat Doe
pat.doe@example.test

Experience
Data Developer, Harbor Mills
2024 - 2025
Analyst, Tide Works
2020 - 2021
"""


def _payload(**role: str) -> ExtractedResume:
    return ExtractedResume.model_validate({"experience": [{
        "company": "Harbor Mills", "title": "Data Developer", "start_date": "2024", "end_date": "2025", **role,
    }]})  # fmt: skip


def test_a_new_extraction_version_reads_the_same_file_anew_and_the_same_one_does_not() -> None:
    repo = MemoryRepo()
    first = load_resume(repo, _SOURCE, _payload(), now=_NOW, revision=None)
    assert first.extraction_version == RESUME_EXTRACTION_VERSION
    first = first.model_copy(update={"master_artifact_id": next(iter(repo.shas))})  # the store promotes it
    repo.candidate = first
    again = load_resume(repo, _SOURCE, _payload(title="Analyst"), now=_NOW, revision=1)
    assert again == first  # no model reading: the stored profile is returned

    repo.candidate = first.model_copy(update={"extraction_version": None})
    reread = load_resume(repo, _SOURCE, _payload(), now=_NOW, revision=1)
    assert reread.revision == 2 and reread.extraction_version == RESUME_EXTRACTION_VERSION


def test_a_job_the_reading_left_out_is_listed_line_by_line() -> None:
    saved = load_resume(MemoryRepo(), _SOURCE, _payload(), now=_NOW, revision=None)
    assert unplaced_lines(_SOURCE, saved) == ("Analyst, Tide Works", "2020 - 2021")
