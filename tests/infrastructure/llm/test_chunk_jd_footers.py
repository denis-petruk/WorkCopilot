"""Footer exclusion in JD chunking (S39-03)."""

from __future__ import annotations

from job_automation.infrastructure.llm.job_inference import (
    JobModelExtraction,
    _post_processed,
    chunk_jd,
    is_metadata_footer,
)
from job_automation.jobs.domain.models import SkillReq


def test_chunk_excludes_footers() -> None:  # S39-03
    jd_skills = (
        "Required Skills:\n"
        "- 5+ years of Python\n"
        "- SQL databases\n"
        "Job Family Group: Engineering\n"
        "Time Type: Full time\n"
        "Equal opportunity statement after footer.\n"
    )
    chunks = chunk_jd(jd_skills, ("Python", "SQL"))
    for bucket in (chunks.requirements, chunks.skills, chunks.unlabeled):
        assert "Job Family Group" not in bucket
        assert "Time Type" not in bucket
        assert "Equal opportunity statement" not in bucket
    assert "- 5+ years of Python" in chunks.skills
    assert "- SQL databases" in chunks.skills
    model, counts, _ = _post_processed(
        chunks,
        JobModelExtraction(required_skills=(SkillReq(name="Python"), SkillReq(name="SQL"))),
    )
    assert counts["footer_dropped"] == 2
    assert "- 5+ years of Python" in model.requirements
    assert not any("Job Family Group" in line or "Time Type" in line for line in model.requirements)

    jd_reqs = (
        "Requirements:\n"
        "- 5+ years of Python\n"
        "Job Family Group: Engineering\n"
        "Time Type: Full time\n"
        "Equal opportunity statement after footer.\n"
    )
    req_chunks = chunk_jd(jd_reqs, ("Python",))
    assert "- 5+ years of Python" in req_chunks.requirements
    assert "Job Family Group" not in req_chunks.requirements
    assert "Time Type" not in req_chunks.requirements
    assert "Equal opportunity statement" not in req_chunks.requirements


def test_headingless_footer_not_promoted() -> None:  # S39-03
    jd = (
        "Build backend systems in Python.\n"
        "5+ years of Python experience required.\n"
        "Job Family Group: Required Platform Engineering\n"
        "Time Type: Full time (5+ years preferred)\n"
    )
    chunks = chunk_jd(jd, ("Python",))
    assert "Job Family Group" not in chunks.requirements
    assert "Time Type" not in chunks.requirements
    assert "Job Family Group" not in chunks.unlabeled
    assert "Time Type" not in chunks.unlabeled
    assert "5+ years of Python experience required." in chunks.requirements
    assert is_metadata_footer("Job Family Group: Engineering") is True
    assert is_metadata_footer("Time Type: Full time") is True
    assert is_metadata_footer("Real-time type checking required") is False
