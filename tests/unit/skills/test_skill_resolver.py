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
from job_automation.shared.errors import SkillCatalogInvariantError
from job_automation.skills.domain.models import CandidateSkill, SkillCatalog, SkillRelation
from job_automation.skills.domain.resolver import (
    SkillQualificationResult,
    resolve_skill_qualification,
    resolve_skill_qualifications,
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
) -> SkillQualificationResult:
    return resolve_skill_qualification(
        candidate or _candidate(), catalog or _catalog(), requested, reference_date=REFERENCE
    )


def _months(result: SkillQualificationResult) -> tuple[int | None, int | None]:
    return result.experience.min_months, result.experience.max_months


@pytest.mark.parametrize(
    ("requested", "status", "canonical", "months"),
    [
        ("SQL", "confirmed_direct", "SQL", (22, 22)),  # §4.8 parity target
        ("ML", "confirmed_direct", "Machine Learning", (0, 0)),  # an alias, evidenced by education
        ("Backend Web APIs", "confirmed_inherited", "Backend Web APIs", (None, None)),  # from FastAPI
        ("PostgreSQL", "transferable_only", "PostgreSQL", (0, 0)),
        ("Zorblang", "missing", None, (0, 0)),
    ],
)
def test_qualification_status_and_duration(
    requested: str, status: str, canonical: str | None, months: tuple[int | None, int | None]
) -> None:
    result = _resolve(requested)
    assert (result.status, result.canonical_skill_name, _months(result)) == (status, canonical, months)


def test_qualification_evidence_is_named() -> None:
    sql, ml, web, postgres = resolve_skill_qualifications(
        _candidate(), _catalog(), ["SQL", "ML", "Backend Web APIs", "PostgreSQL"], reference_date=REFERENCE
    )
    assert (sql.supporting_position_ids, sql.direct_skill_ids, sql.unknown_years) == (
        ("pos-api",), ("csk-sql",), False,
    )  # fmt: skip
    assert ml.supporting_education_ids == ("edu-harbor",) and not ml.unknown_years
    assert (web.inherited_from, web.direct_skill_ids, web.unknown_years) == (("FastAPI",), (), True)
    assert (postgres.transferable_skills, postgres.direct_skill_ids) == (("SQLite",), ())
    assert _resolve("Zorblang").transferable_skills == ()
    with pytest.raises(SkillCatalogInvariantError, match="blank_requested_skill"):
        _resolve("  ")


def test_unmapped_candidate_skill_matches_only_by_normalized_name() -> None:
    candidate = _candidate().model_copy(update={"skills": [_skill("csk-rust", "Zorblang")]})
    result = _resolve("  ZORBLANG ", candidate)
    assert (result.status, result.canonical_skill_name, result.unknown_years) == ("confirmed_direct", None, True)


def test_project_and_education_evidence_alone_gives_zero_months() -> None:
    skill = _skill("csk-pg", "PostgreSQL", project_ids=["proj-verifier"], education_ids=["edu-harbor"])
    result = _resolve("PostgreSQL", _candidate().model_copy(update={"skills": [skill]}))
    assert (result.status, _months(result), result.unknown_years) == ("confirmed_direct", (0, 0), False)


def test_overlapping_and_ongoing_positions_are_unioned_with_the_projects() -> None:
    candidate = _working(
        _position("pos-a", "2022-01", "2023-01"),
        _position("pos-b", "2023-01", "2023-11"),
        _position("pos-now", "2025-12", current=True),
        projects=[Project(project_id="proj-overlap", name="Query Bench")],
        skills=[_skill("csk-sql", "SQL", position_ids=["pos-a", "pos-b", "pos-now"], project_ids=["proj-overlap"])],
    )
    result = _resolve("SQL", candidate)
    assert _months(result) == (34, 34) and not result.unknown_years
    assert result.supporting_position_ids == ("pos-a", "pos-b", "pos-now")
    assert result.supporting_project_ids == ("proj-overlap",)


def test_equivalent_to_partner_resolves_as_confirmed_direct_with_duration_union() -> None:
    candidate = _working(
        _position("pos-1", "2023-01", "2023-07"),
        projects=[Project(project_id="proj-1", name="Cluster Sync")],
        skills=[
            _skill("csk-k8s", "Kubernetes", position_ids=["pos-1"]),
            _skill("csk-docker", "Docker", project_ids=["proj-1"]),
        ],
    )
    same = SkillRelation(
        source_skill_id="sk-kubernetes", target_skill_id="sk-docker", relation_type="equivalent_to", source="human"
    )
    result = _resolve("Docker", candidate, _catalog(same))
    assert (result.status, result.canonical_skill_name, _months(result)) == ("confirmed_direct", "Docker", (6, 6))
    assert set(result.direct_skill_ids) == {"csk-docker", "csk-k8s"}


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
