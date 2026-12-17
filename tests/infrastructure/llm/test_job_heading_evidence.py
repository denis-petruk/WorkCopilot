"""A qualification heading must end the duty block before scoring or extracting skills."""

from __future__ import annotations

import asyncio

import pytest

from job_automation.infrastructure.llm.job_inference import LLMJobModelExtractor, chunk_jd
from job_automation.jobs.application.pipeline import PrescreenProfile, prescreen
from tests.support.sample_data import Recorded


@pytest.mark.parametrize("heading", ["What We Look For:", "What We Are Looking For", "What we’re looking for"])
def test_required_skills_after_duties_stay_required(heading: str) -> None:
    jd = f"""Key Responsibilities
- Build reporting tools.
{heading}
- 4+ years of experience in product teams.
- Experience with Python and SQL.
Nice to have
- Rust
CAN Pay Range
- Compensation includes a bonus.
"""
    chunks = chunk_jd(jd, ["Python", "SQL", "Rust"])
    assert "- Build reporting tools." in chunks.responsibilities
    assert "Python" not in chunks.responsibilities
    assert "- Experience with Python and SQL." in chunks.requirements
    assert "Compensation" not in chunks.requirements
    assert prescreen(chunks, PrescreenProfile(frozenset({"Python"}), False, False)) == "skills_below_60"
    assert prescreen(chunks, PrescreenProfile(frozenset({"Python", "SQL"}), False, False)) is None

    model = Recorded([{"required_skills": [{"name": "Python"}, {"name": "SQL"}], "min_years": 4}])
    result = asyncio.run(LLMJobModelExtractor(model).extract(chunks))
    assert {s.name for s in result.required_skills} == {"Python", "SQL"}
    assert "- 4+ years of experience in product teams." in result.requirements
    assert "- Experience with Python and SQL." in result.requirements
    assert result.duties == ("- Build reporting tools.",)
    assert model.used == 1


def test_look_for_inside_an_ordinary_duty_is_not_a_heading() -> None:
    jd = "What you’ll do\n- Explain what we look for in a clean interface.\n- Review pull requests."
    chunks = chunk_jd(jd, [])
    assert "Review pull requests" in chunks.responsibilities
    assert not chunks.requirements
