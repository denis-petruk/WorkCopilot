"""S26-04: a project's tech stack line is stored on the project at intake; render is pinned in S5."""

from __future__ import annotations

from collections.abc import Callable
from itertools import count
from typing import Any

import pytest

from job_automation.candidate.domain.extraction import (
    map_extracted_resume_indexed,
    project_tech_stacks,
    validate_and_normalize_extraction,
)
from job_automation.candidate.domain.intake import ExtractedProject, ExtractedResume
from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.domain.documents import ResumeParts, render_resume, select_evidence

_PROJECT = "Fix Network — booking app"
_STACK = "C#, ASP.NET Core, SQL Server"


def _ids() -> Callable[[str], str]:
    counter = count(1)

    def make(prefix: str) -> str:
        return f"{prefix}-{next(counter)}"

    return make


def _ready_candidate(candidate: Candidate) -> Candidate:
    data = candidate.model_dump(mode="json")
    data["intake_status"] = "ready"
    data["personal_info"] = {"first_name": "Mina", "last_name": "Example", "email": "m@example.test"}
    data["projects"][0]["highlights"] = ["Built a booking flow"]
    return Candidate.model_validate(data)


def _project_lines(candidate: Candidate) -> list[str]:
    facts = select_evidence(candidate, ["booking"])
    return render_resume(facts, ResumeParts(summary="S", positions=())).splitlines()


def _stored_stack(text: str) -> str | None:
    payload = ExtractedResume(projects=[ExtractedProject(name=_PROJECT)])
    candidate, _, _ = map_extracted_resume_indexed(
        payload, id_factory=_ids(), tech_stacks=project_tech_stacks(text)
    )
    return candidate.projects[0].tech_stack


def test_stack_line_stored_and_rendered() -> None:
    """S26-04 happy: the plain line under the project heading becomes the project's stack.

    Driven through the real intake order (validate_and_normalize_extraction splits the name first)."""
    text = f"Projects\n{_PROJECT}\n{_STACK}\n"
    payload = ExtractedResume(projects=[ExtractedProject(name=_PROJECT)])
    normalized = validate_and_normalize_extraction(payload, source_text=text)
    candidate, _, _ = map_extracted_resume_indexed(
        normalized.payload, id_factory=_ids(), tech_stacks=project_tech_stacks(text)
    )
    assert candidate.projects[0].name == "Fix Network"
    assert candidate.projects[0].tech_stack == _STACK
    assert f"**{_PROJECT}** · {_STACK}" in _project_lines(_ready_candidate(candidate))


def test_candidate_without_field_loads_and_renders_unchanged() -> None:
    """S26-04 compat: a stored v3 payload without tech_stack loads with None."""
    data: dict[str, Any] = {
        "candidate_id": "c1",
        "intake_status": "ready",
        "personal_info": {"first_name": "Mina", "last_name": "Example", "email": "m@example.test"},
        "projects": [{"project_id": "p1", "name": _PROJECT}],
        "skills": [{"candidate_skill_id": "s1", "name": "Python"}],
        "education": [{"education_id": "ed1", "institution": "Uni"}],
    }
    candidate = Candidate.model_validate(data)
    assert candidate.projects[0].tech_stack is None
    assert f"**{_PROJECT}**" in _project_lines(_ready_candidate(candidate))
    assert not any("·" in line for line in _project_lines(_ready_candidate(candidate)))


@pytest.mark.parametrize(
    "stack_line",
    [
        "- Built a booking flow.",
        "Built a booking flow. Shipped in 2024.",
        "C#, ASP.NET Core, dev@example.test",
        "C#, ASP.NET Core, https://example.test/app",
        "C#, ASP.NET Core, 555-123-4567 555-987-6543",
    ],
)
def test_bullet_or_prose_line_not_taken_as_stack(stack_line: str) -> None:
    """S26-04 failure: bullets, prose, '@', URLs and phone-like runs never become a stack."""
    text = f"Projects\n{_PROJECT}\n{stack_line}\n"
    assert _stored_stack(text) is None
