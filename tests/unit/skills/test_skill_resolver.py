"""Design-parity checks for qualification resolution (§4.7/§4.8)."""

from __future__ import annotations

from datetime import date

import pytest

from job_automation.candidate.domain.models import (
    Candidate,
    Education,
    Employment,
    PersonalInfo,
    Position,
    Project,
)
from job_automation.skills.domain.models import CandidateSkill, SkillCatalog, SkillRelation
from job_automation.skills.domain.resolver import (
    SkillQualification,
    resolve_skill_qualification,
    total_experience_months,
)
from job_automation.skills.domain.seed import build_seed_catalog

REFERENCE = date(2026, 12, 6)


_FASTAPI_EDGE = SkillRelation(  # the §4.8 LLM-validated FastAPI → Backend Web APIs
    source_skill_id="sk-fastapi", target_skill_id="sk-web-api", relation_type="implies", source="llm_validated"
)


def _catalog(edge: SkillRelation = _FASTAPI_EDGE) -> SkillCatalog:
    """Seed plus one added edge."""
    seed = build_seed_catalog()
    return SkillCatalog(skills=seed.skills, relations=(*seed.relations, edge))


def _position(position_id: str, start: str | None = None, end: str | None = None, *, current: bool = False) -> Position:
    return Position(position_id=position_id, title="Developer", start_date=start, end_date=end, is_current=current)


def _working(*positions: Position, **rest: object) -> Candidate:
    """A candidate with one employer."""
    employer = Employment(employment_id="emp-harbor", company="Harbor Tools", positions=list(positions))
    return Candidate.model_validate({"candidate_id": "cand-resolver", "employment": [employer], **rest})


def _skill(skill_id: str, name: str, **refs: list[str]) -> CandidateSkill:
    return CandidateSkill.model_validate({"candidate_skill_id": skill_id, "name": name, **refs})


def _candidate() -> Candidate:
    return _working(
        _position("pos-api", "2022-01", "2023-11"),
        personal_info=PersonalInfo(first_name="Mina", last_name="Example"),
        projects=[Project(project_id="proj-verifier", name="Intake Verifier", highlights=["Synthetic fixture."])],
        education=[Education(education_id="edu-harbor", institution="Harbor College", start_date="2023-09")],
        skills=[
            _skill("csk-sql", "SQL", position_ids=["pos-api"]),
            _skill("csk-ml", "Machine Learning", education_ids=["edu-harbor"]),
            _skill("csk-fastapi", "FastAPI", project_ids=["proj-verifier"]),
            _skill("csk-sqlite", "SQLite", education_ids=["edu-harbor"]),
        ],
    )


def _resolve(
    requested: str, candidate: Candidate | None = None, catalog: SkillCatalog | None = None
) -> SkillQualification:
    return resolve_skill_qualification(
        candidate or _candidate(), catalog or _catalog(), requested, reference_date=REFERENCE
    )


def _months(result: SkillQualification) -> tuple[int | None, int | None]:
    return result.experience.min_months, result.experience.max_months


@pytest.mark.parametrize(
    ("requested", "status", "months"),
    [
        ("SQL", "confirmed_direct", (22, 22)),
        ("ML", "confirmed_direct", (0, 0)),  # an alias, evidenced by education
        ("Backend Web APIs", "confirmed_inherited", (None, None)),  # from FastAPI
        ("PostgreSQL", "missing", (0, 0)),  # holding SQLite, a related skill, is not holding it
        ("Zorblang", "missing", (0, 0)),
        ("  ", "missing", (0, 0)),
    ],
)
def test_qualification_status_and_duration(requested: str, status: str, months: tuple[int | None, int | None]) -> None:
    result = _resolve(requested)
    assert (result.status, _months(result)) == (status, months)


def test_unmapped_candidate_skill_matches_only_by_normalized_name() -> None:
    candidate = _candidate().model_copy(update={"skills": [_skill("csk-rust", "Zorblang")]})
    assert _resolve("  ZORBLANG ", candidate).status == "confirmed_direct"


def test_project_and_education_evidence_alone_gives_zero_months() -> None:
    skill = _skill("csk-pg", "PostgreSQL", project_ids=["proj-verifier"], education_ids=["edu-harbor"])
    result = _resolve("PostgreSQL", _candidate().model_copy(update={"skills": [skill]}))
    assert (result.status, _months(result)) == ("confirmed_direct", (0, 0))


def test_overlapping_and_ongoing_positions_are_unioned_with_the_projects() -> None:
    candidate = _working(
        _position("pos-a", "2022-01", "2023-01"),
        _position("pos-b", "2023-01", "2023-11"),
        _position("pos-now", "2025-12", current=True),
        projects=[Project(project_id="proj-overlap", name="Query Bench")],
        skills=[_skill("csk-sql", "SQL", position_ids=["pos-a", "pos-b", "pos-now"], project_ids=["proj-overlap"])],
    )
    assert _months(_resolve("SQL", candidate)) == (34, 34)


@pytest.mark.parametrize(
    ("reference", "positions", "low", "high"),
    [
        # overlapping positions are merged, so the union is 29 months, not 35
        (date(2026, 12, 1), [("2020-01", "2021-01"), ("2020-07", "2021-07"), ("2026-01", "present")], 29, 29),
        (date(2026, 12, 1), [(None, None)], None, None),
        # year-only runs get a midpoint substitute
        (date(2026, 12, 15), [("2021", "2022"), ("2024", "2025"), ("2025", "present")], 38, 46),
        # an exact span of 6 months plus the year-only midpoint 24
        (date(2026, 12, 15), [("2021-03", "2021-09"), ("2022", "2024")], 30, 30),
        (date(2026, 12, 15), [("2021", None)], None, None),  # an unknown end gets no substitute
    ],
)
def test_total_experience(
    reference: date, positions: list[tuple[str | None, str | None]], low: int | None, high: int | None
) -> None:
    held = [
        _position(f"p{number}", start, None if end == "present" else end, current=end == "present")
        for number, (start, end) in enumerate(positions)
    ]
    months = total_experience_months(_working(*held), reference_date=reference)
    if low is None or high is None:
        assert months is None
    else:
        assert months is not None and low <= months <= high
