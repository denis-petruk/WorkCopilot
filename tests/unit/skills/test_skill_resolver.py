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


def test_sql_qualification_counts_exact_elapsed_months() -> None:
    result = _resolve("SQL")
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name == "SQL"
    assert _months(result) == (22, 22)  # §4.8 parity target
    assert result.unknown_years is False
    assert result.supporting_position_ids == ("pos-api",)
    assert result.direct_skill_ids == ("csk-sql",)


def test_machine_learning_alias_resolves_through_education_evidence() -> None:
    result = _resolve("ML")
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name == "Machine Learning"
    assert _months(result) == (0, 0)
    assert result.unknown_years is False
    assert result.supporting_education_ids == ("edu-harbor",)


def test_backend_web_apis_is_inherited_from_fastapi_with_unknown_years() -> None:
    result = _resolve("Backend Web APIs")
    assert result.status == "confirmed_inherited"
    assert result.inherited_from == ("FastAPI",)
    assert result.direct_skill_ids == ()
    assert result.unknown_years is True
    assert result.experience.has_unknown is True
    assert result.experience.min_months is None


def test_postgresql_is_transferable_from_sqlite() -> None:
    result = _resolve("PostgreSQL")
    assert result.status == "transferable_only"
    assert result.transferable_skills == ("SQLite",)
    assert _months(result) == (0, 0)
    assert result.direct_skill_ids == ()


def test_unknown_skill_is_missing() -> None:
    result = _resolve("Zorblang")
    assert result.status == "missing"
    assert result.transferable_skills == ()
    assert result.canonical_skill_name is None


def test_unmapped_candidate_skill_matches_only_by_normalized_name() -> None:
    candidate = _candidate().model_copy(update={"skills": [_skill("csk-rust", "Zorblang")]})
    result = _resolve("  ZORBLANG ", candidate)
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name is None
    assert result.unknown_years is True


def test_project_only_and_project_plus_education_evidence_return_zero_bounds() -> None:
    candidate = _candidate().model_copy(
        update={
            "skills": [
                _skill("csk-pg", "PostgreSQL", project_ids=["proj-verifier"]),
                _skill("csk-mix", "SQLite", project_ids=["proj-verifier"], education_ids=["edu-harbor"]),
            ],
        },
    )
    for requested in ("PostgreSQL", "SQLite"):
        result = _resolve(requested, candidate)
        assert result.status == "confirmed_direct"
        assert _months(result) == (0, 0)
        assert result.unknown_years is False
        assert result.experience.has_unknown is False


def test_ongoing_position_uses_reference_date() -> None:
    candidate = _working(
        _position("pos-api", "2025-12", current=True), skills=[_skill("csk-sql", "SQL", position_ids=["pos-api"])]
    )
    assert _months(_resolve("SQL", candidate)) == (12, 12)


def test_overlapping_position_and_project_intervals_are_unioned() -> None:
    candidate = _working(
        _position("pos-a", "2022-01", "2023-01"),
        _position("pos-b", "2023-01", "2023-11"),
        projects=[Project(project_id="proj-overlap", name="Query Bench")],
        skills=[_skill("csk-sql", "SQL", position_ids=["pos-a", "pos-b"], project_ids=["proj-overlap"])],
    )
    result = _resolve("SQL", candidate)
    assert _months(result) == (22, 22)
    assert result.unknown_years is False
    assert result.supporting_position_ids == ("pos-a", "pos-b")
    assert result.supporting_project_ids == ("proj-overlap",)


def test_blank_requested_skill_is_rejected() -> None:
    with pytest.raises(SkillCatalogInvariantError, match="blank_requested_skill"):
        _resolve("  ")


def test_multiple_requests_keep_input_order() -> None:
    results = resolve_skill_qualifications(
        _candidate(), _catalog(), ["Zorblang", "SQL", "ML"], reference_date=REFERENCE
    )
    assert [result.requested_skill for result in results] == ["Zorblang", "SQL", "ML"]
    assert [result.status for result in results] == ["missing", "confirmed_direct", "confirmed_direct"]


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
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name == "Docker"
    assert set(result.direct_skill_ids) == {"csk-docker", "csk-k8s"}
    assert _months(result) == (6, 6)
    assert result.unknown_years is False


@pytest.mark.parametrize(
    ("reference", "positions", "low", "high"),
    [
        # S28-02: overlapping positions are merged, so the union is 29 months, not 35.
        (
            date(2026, 12, 1),
            [("2020-01", "2021-01"), ("2020-07", "2021-07"), ("2026-01", "present")], 29, 29,
        ),
        # S28-02: no dated position gives None.
        (date(2026, 12, 1), [(None, None)], None, None),
        # S39-02: year-only runs get a midpoint substitute.
        (date(2026, 12, 15), [("2021", "2022"), ("2024", "2025"), ("2025", "present")], 38, 46),
        # S39-02: a month-exact span keeps its value.
        (date(2026, 12, 15), [("2021-03", "2023-08")], 29, 29),
        # S39-02: exact span 6 (2021-03..2021-09) plus the year-only 2022..2024 midpoint 24.
        (date(2026, 12, 15), [("2021-03", "2021-09"), ("2022", "2024")], 30, 30),
        # S39-02: an unknown end date gets no midpoint substitute.
        (date(2026, 12, 15), [("2021", None)], None, None),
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
