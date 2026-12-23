"""A job keeps every line the résumé gives it, whatever the model returned."""

from __future__ import annotations

from job_automation.candidate.domain.intake import ExtractedResume
from job_automation.infrastructure.llm.resume_parser import _ask_again, _combined, _with_every_line

_PART = """Experience
Example Audit · Developer (Internship) · Hamilton, ON · 2025 – Present
Integrated two external systems; built and deployed a Python integration with an external audit-data API, cutting
manual processing time by 40%.
Implemented data normalization for audit workflows.
Technologies: Python, Pandas,
SQL.
Example Mind · Researcher · 2024 – 2025
• Collected behavioral data for
modeling
• Trained two models"""


def _read(**first: object) -> ExtractedResume:
    return ExtractedResume.model_validate({"experience": [
        {"company": "Example Audit", "title": "Developer (Internship)", **first},
        {"company": "Example Mind", "title": "Researcher"},
    ]})  # fmt: skip


def test_missing_lines_are_put_back_as_written_and_nothing_is_asked_again() -> None:
    whole = _with_every_line(_PART, _read(highlights=["Integrated two external systems"]))
    audit, mind = whole.experience or []
    assert audit.highlights == [
        "Integrated two external systems; built and deployed a Python integration with an external audit-data API, "
        "cutting manual processing time by 40%.",
        "Implemented data normalization for audit workflows.",
    ]
    assert mind.highlights == ["Collected behavioral data for modeling", "Trained two models"]
    assert _ask_again(_PART, whole) == []


def test_a_reading_with_as_many_lines_is_left_alone() -> None:
    said = ["One.", "Two.", "Three."]
    assert (_with_every_line(_PART, _read(highlights=said)).experience or [])[0].highlights == said


def test_one_certificate_named_twice_is_one_entry() -> None:
    names = ("AWS Practitioner", "AWS Practitioner (AIF-C01)")
    rows: list[dict[str, object]] = [{"credentials": [{"name": name}]} for name in names]
    assert len(_combined(rows).credentials or []) == 1
