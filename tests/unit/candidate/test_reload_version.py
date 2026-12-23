"""The same file is read again after the reading changed (synthetic)."""

from __future__ import annotations

from datetime import UTC, datetime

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
    first = load_resume(repo, _SOURCE, _payload(), now=_NOW)
    assert first.extraction_version == RESUME_EXTRACTION_VERSION
    again = load_resume(repo, _SOURCE, _payload(title="Analyst"), now=_NOW)
    assert again == first  # no model reading: the stored profile is returned

    repo.candidate = first.model_copy(update={"extraction_version": None})
    reread = load_resume(repo, _SOURCE, _payload(), now=_NOW)
    assert reread.revision == 2 and reread.extraction_version == RESUME_EXTRACTION_VERSION
