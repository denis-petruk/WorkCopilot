"""S25-04: status-only highlights are dropped; the employment tag appears in the position title once."""

from __future__ import annotations

from typing import Any

from job_automation.candidate.domain.models import Candidate
from job_automation.tailoring.domain.documents import (
    FactBullet,
    PositionBullets,
    ResumeParts,
    render_resume,
    select_evidence,
)

_STATUS = "Co-op work term (Fall 2024)"
_ACHIEVEMENT = "Built a co-op scheduling dashboard in Power BI used by 40 staff"


def _candidate(
    title: str = "Data Analyst", employment_type: str | None = "Co-op", highlights: list[str] | None = None
) -> Candidate:
    position: dict[str, Any] = {
        "position_id": "p1",
        "title": title,
        "start_date": "2024-09",
        "end_date": "2024-12",
        "is_current": False,
        "highlights": highlights if highlights is not None else [_STATUS, _ACHIEVEMENT],
    }
    if employment_type is not None:
        position["employment_type"] = employment_type
    data: dict[str, Any] = {
        "candidate_id": "c1",
        "intake_status": "ready",
        "personal_info": {"first_name": "Mina", "last_name": "Example", "email": "m@example.test"},
        "employment": [{"employment_id": "e1", "company": "Acme", "positions": [position]}],
        "skills": [{"candidate_skill_id": "s1", "name": "Python"}],
        "education": [{"education_id": "ed1", "institution": "Uni"}],
    }
    return Candidate.model_validate(data)


def _parts(facts: Any, bullets: tuple[str, ...]) -> ResumeParts:
    return ResumeParts(
        summary="S",
        positions=tuple(
            PositionBullets(
                position_id=p.position_id,
                bullets=tuple(FactBullet(fact_id=f"F{i}", text=b) for i, b in enumerate(bullets)),
            )
            for p in facts.positions
        ),
    )


def test_coop_status_highlight_not_in_facts_or_render() -> None:
    """S25-04 happy: the status line leaves facts and render; the achievement remains."""
    facts = select_evidence(_candidate(), ("Power BI",))
    position = facts.positions[0]
    assert _STATUS not in position.highlights
    assert _ACHIEVEMENT in position.highlights
    text = render_resume(facts, _parts(facts, (_ACHIEVEMENT,)))
    assert "Co-op work term" not in text
    assert _ACHIEVEMENT in text


def test_coop_employment_type_in_title_once() -> None:
    """S25-04 happy/failure-edge: the tag is added once and an already-tagged title is not doubled."""
    facts = select_evidence(_candidate(title="Data Analyst"), ())
    assert "**Data Analyst (Co-op)**" in render_resume(facts, _parts(facts, ()))
    facts = select_evidence(_candidate(title="Data Analyst Co-op"), ())
    text = render_resume(facts, _parts(facts, ()))
    assert "**Data Analyst Co-op**" in text
    assert "(Co-op)" not in text


def test_title_already_saying_coop_or_intern_is_not_retagged() -> None:
    """F5: a title already carrying 'Coop' or 'Intern' must not get a second tag."""
    facts = select_evidence(_candidate(title="Data Analyst Coop"), ())
    text = render_resume(facts, _parts(facts, ()))
    assert "(Co-op)" not in text
    assert "**Data Analyst Coop**" in text
    facts = select_evidence(_candidate(title="Data Analyst Intern", employment_type="Internship"), ())
    text = render_resume(facts, _parts(facts, ()))
    assert "(Internship)" not in text
    assert "**Data Analyst Intern**" in text


def test_achievement_mentioning_coop_kept() -> None:
    """S25-04 failure: a real achievement that mentions co-op is not status-only."""
    facts = select_evidence(_candidate(), ("Power BI",))
    assert _ACHIEVEMENT in facts.positions[0].highlights
    assert _ACHIEVEMENT in render_resume(facts, _parts(facts, (_ACHIEVEMENT,)))


def test_writer_status_bullet_dropped() -> None:
    """S25-04 failure: a writer bullet that is a status line is not rendered."""
    facts = select_evidence(_candidate(highlights=["Built a Power BI report"]), ())
    text = render_resume(facts, _parts(facts, ("Internship term, Summer 2023", "Built a Power BI report")))
    assert "Internship term" not in text
    assert "Built a Power BI report" in text
