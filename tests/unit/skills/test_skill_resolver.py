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
from job_automation.skills.domain.models import CandidateSkill, CanonicalSkill, SkillCatalog, SkillRelation
from job_automation.skills.domain.resolver import (
    resolve_skill_qualification,
    resolve_skill_qualifications,
    total_experience_months,
)
from job_automation.skills.domain.seed import build_seed_catalog

REFERENCE = date(2026, 12, 6)


def _catalog() -> SkillCatalog:
    """The §4.8 catalog: seed plus the LLM-validated FastAPI → Backend Web APIs edge."""
    seed = build_seed_catalog()
    return SkillCatalog(
        skills=seed.skills,
        relations=(
            *seed.relations,
            SkillRelation(
                source_skill_id="sk-fastapi",
                target_skill_id="sk-web-api",
                relation_type="implies",
                source="llm_validated",
            ),
        ),
    )


def _candidate() -> Candidate:
    return Candidate(
        candidate_id="cand-design",
        personal_info=PersonalInfo(first_name="Mina", last_name="Example"),
        employment=[
            Employment(
                employment_id="emp-harbor",
                company="Harbor Tools",
                positions=[
                    Position(
                        position_id="pos-api",
                        title="Backend Developer",
                        start_date="2022-01",
                        end_date="2023-11",
                        is_current=False,
                        highlights=["Built the synthetic API."],
                    )
                ],
            )
        ],
        projects=[Project(project_id="proj-verifier", name="Intake Verifier", highlights=["Synthetic fixture."])],
        education=[Education(education_id="edu-harbor", institution="Harbor College", start_date="2023-09")],
        skills=[
            CandidateSkill(candidate_skill_id="csk-sql", name="SQL", position_ids=["pos-api"]),
            CandidateSkill(candidate_skill_id="csk-ml", name="Machine Learning", education_ids=["edu-harbor"]),
            CandidateSkill(candidate_skill_id="csk-fastapi", name="FastAPI", project_ids=["proj-verifier"]),
            CandidateSkill(candidate_skill_id="csk-sqlite", name="SQLite", education_ids=["edu-harbor"]),
        ],
    )


def test_sql_qualification_counts_exact_elapsed_months() -> None:
    result = resolve_skill_qualification(_candidate(), _catalog(), "SQL", reference_date=REFERENCE)
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name == "SQL"
    assert (result.experience.min_months, result.experience.max_months) == (22, 22)
    assert (result.experience.min_months, result.experience.max_months) == (22, 22)  # §4.8 parity target
    assert result.unknown_years is False
    assert result.supporting_position_ids == ("pos-api",)
    assert result.direct_skill_ids == ("csk-sql",)


def test_machine_learning_alias_resolves_through_education_evidence() -> None:
    result = resolve_skill_qualification(_candidate(), _catalog(), "ML", reference_date=REFERENCE)
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name == "Machine Learning"
    assert (result.experience.min_months, result.experience.max_months) == (0, 0)
    assert result.unknown_years is False
    assert result.supporting_education_ids == ("edu-harbor",)


def test_backend_web_apis_is_inherited_from_fastapi_with_unknown_years() -> None:
    result = resolve_skill_qualification(
        _candidate(), _catalog(), "Backend Web APIs", reference_date=REFERENCE
    )
    assert result.status == "confirmed_inherited"
    assert result.inherited_from == ("FastAPI",)
    assert result.direct_skill_ids == ()
    assert result.unknown_years is True
    assert result.experience.has_unknown is True
    assert result.experience.min_months is None


def test_postgresql_is_transferable_from_sqlite() -> None:
    result = resolve_skill_qualification(_candidate(), _catalog(), "PostgreSQL", reference_date=REFERENCE)
    assert result.status == "transferable_only"
    assert result.transferable_skills == ("SQLite",)
    assert (result.experience.min_months, result.experience.max_months) == (0, 0)
    assert result.direct_skill_ids == ()


def test_unknown_skill_is_missing() -> None:
    result = resolve_skill_qualification(_candidate(), _catalog(), "Rust", reference_date=REFERENCE)
    assert result.status == "missing"
    assert result.transferable_skills == ()
    assert result.canonical_skill_name is None


def test_unmapped_candidate_skill_matches_only_by_normalized_name() -> None:
    candidate = _candidate().model_copy(
        update={"skills": [CandidateSkill(candidate_skill_id="csk-rust", name="Rust")]},
    )
    catalog = _catalog()
    result = resolve_skill_qualification(candidate, catalog, "  RUST ", reference_date=REFERENCE)
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name is None
    assert result.unknown_years is True


def test_project_only_and_project_plus_education_evidence_return_zero_bounds() -> None:
    candidate = _candidate().model_copy(
        update={
            "projects": [Project(project_id="proj-verifier", name="Intake Verifier")],
            "skills": [
                CandidateSkill(candidate_skill_id="csk-pg", name="PostgreSQL", project_ids=["proj-verifier"]),
                CandidateSkill(
                    candidate_skill_id="csk-mix",
                    name="SQLite",
                    project_ids=["proj-verifier"],
                    education_ids=["edu-harbor"],
                ),
            ],
        },
    )
    proj_only = resolve_skill_qualification(candidate, _catalog(), "PostgreSQL", reference_date=REFERENCE)
    assert proj_only.status == "confirmed_direct"
    assert (proj_only.experience.min_months, proj_only.experience.max_months) == (0, 0)
    assert proj_only.unknown_years is False
    assert proj_only.experience.has_unknown is False

    mixed = resolve_skill_qualification(candidate, _catalog(), "SQLite", reference_date=REFERENCE)
    assert mixed.status == "confirmed_direct"
    assert (mixed.experience.min_months, mixed.experience.max_months) == (0, 0)
    assert mixed.unknown_years is False


def test_ongoing_position_uses_reference_date() -> None:
    candidate = _candidate().model_copy(
        update={
            "employment": [
                Employment(
                    employment_id="emp-harbor",
                    company="Harbor Tools",
                    positions=[
                        Position(
                            position_id="pos-api",
                            title="Backend Developer",
                            start_date="2025-12",
                            is_current=True,
                        )
                    ],
                )
            ]
        },
    )
    result = resolve_skill_qualification(candidate, _catalog(), "SQL", reference_date=REFERENCE)
    assert (result.experience.min_months, result.experience.max_months) == (12, 12)


def test_overlapping_position_and_project_intervals_are_unioned() -> None:
    candidate = Candidate(
        candidate_id="cand-union",
        employment=[
            Employment(
                employment_id="emp-union",
                company="Harbor Tools",
                positions=[
                    Position(
                        position_id="pos-a",
                        title="Developer",
                        start_date="2022-01",
                        end_date="2023-01",
                        is_current=False,
                    ),
                    Position(
                        position_id="pos-b",
                        title="Senior Developer",
                        start_date="2023-01",
                        end_date="2023-11",
                        is_current=False,
                    ),
                ],
            )
        ],
        projects=[
            Project(
                project_id="proj-overlap",
                name="Query Bench",
            )
        ],
        skills=[
            CandidateSkill(
                candidate_skill_id="csk-sql",
                name="SQL",
                position_ids=["pos-a", "pos-b"],
                project_ids=["proj-overlap"],
            )
        ],
    )
    result = resolve_skill_qualification(candidate, _catalog(), "SQL", reference_date=REFERENCE)
    assert (result.experience.min_months, result.experience.max_months) == (22, 22)
    assert result.unknown_years is False
    assert result.supporting_position_ids == ("pos-a", "pos-b")
    assert result.supporting_project_ids == ("proj-overlap",)


def test_blank_requested_skill_is_rejected() -> None:
    with pytest.raises(SkillCatalogInvariantError, match="blank_requested_skill"):
        resolve_skill_qualification(_candidate(), _catalog(), "  ", reference_date=REFERENCE)


def test_multiple_requests_keep_input_order() -> None:
    results = resolve_skill_qualifications(
        _candidate(), _catalog(), ["Rust", "SQL", "ML"], reference_date=REFERENCE
    )
    assert [result.requested_skill for result in results] == ["Rust", "SQL", "ML"]
    assert [result.status for result in results] == ["missing", "confirmed_direct", "confirmed_direct"]


def test_equivalent_to_partner_resolves_as_confirmed_direct_with_duration_union() -> None:
    seed = build_seed_catalog()
    catalog = SkillCatalog(
        skills=(*seed.skills, CanonicalSkill(skill_id="sk-k8s", canonical_name="Kubernetes")),
        relations=(
            *seed.relations,
            SkillRelation(
                source_skill_id="sk-k8s",
                target_skill_id="sk-docker",
                relation_type="equivalent_to",
                source="human",
            ),
        ),
    )
    candidate = Candidate(
        candidate_id="cand-eq",
        employment=[
            Employment(
                employment_id="emp-1",
                company="Harbor Tools",
                positions=[
                    Position(
                        position_id="pos-1",
                        title="Platform Dev",
                        start_date="2023-01",
                        end_date="2023-07",
                        is_current=False,
                    )
                ],
            )
        ],
        projects=[
            Project(
                project_id="proj-1",
                name="Cluster Sync",
            )
        ],
        skills=[
            CandidateSkill(candidate_skill_id="csk-k8s", name="Kubernetes", position_ids=["pos-1"]),
            CandidateSkill(candidate_skill_id="csk-docker", name="Docker", project_ids=["proj-1"]),
        ],
    )
    result = resolve_skill_qualification(candidate, catalog, "Docker", reference_date=REFERENCE)
    assert result.status == "confirmed_direct"
    assert result.canonical_skill_name == "Docker"
    assert set(result.direct_skill_ids) == {"csk-docker", "csk-k8s"}
    assert (result.experience.min_months, result.experience.max_months) == (6, 6)
    assert result.unknown_years is False


def test_total_experience_merges_overlaps() -> None:
    # S28-02 (happy): overlapping positions are merged, so the union is 29 months, not 35.
    candidate = Candidate(
        candidate_id="cand-total",
        employment=[
            Employment(
                employment_id="emp-total",
                company="Harbor Tools",
                positions=[
                    Position(
                        position_id="pos-t1",
                        title="Developer",
                        start_date="2020-01",
                        end_date="2021-01",
                        is_current=False,
                    ),
                    Position(
                        position_id="pos-t2",
                        title="Developer",
                        start_date="2020-07",
                        end_date="2021-07",
                        is_current=False,
                    ),
                    Position(position_id="pos-t3", title="Developer", start_date="2026-01", is_current=True),
                ],
            )
        ],
    )
    assert total_experience_months(candidate, reference_date=date(2026, 12, 1)) == 29


def test_total_experience_undated_is_none() -> None:
    # S28-02 (failure, supports test_undated_positions_fail_closed): no dated position gives None.
    candidate = Candidate(
        candidate_id="cand-undated",
        employment=[
            Employment(
                employment_id="emp-undated",
                company="Harbor Tools",
                positions=[Position(position_id="pos-u1", title="Developer", is_current=False)],
            )
        ],
    )
    assert total_experience_months(candidate, reference_date=date(2026, 12, 1)) is None


def _dated_candidate(*positions: Position) -> Candidate:
    return Candidate(
        candidate_id="cand-s39",
        employment=[Employment(employment_id="emp-s39", company="Harbor Tools", positions=list(positions))],
    )


_S39_REFERENCE = date(2026, 12, 15)


# S39-02 (happy): year-only runs get a midpoint substitute (design expectation ~42; HEAD gives 14)
def test_year_only_run3_case() -> None:
    candidate = _dated_candidate(
        Position(position_id="p1", title="Dev", start_date="2021", end_date="2022", is_current=False),
        Position(position_id="p2", title="Dev", start_date="2024", end_date="2025", is_current=False),
        Position(position_id="p3", title="Dev", start_date="2025", is_current=True),
    )
    months = total_experience_months(candidate, reference_date=_S39_REFERENCE)
    assert months is not None and 38 <= months <= 46


# S39-02 (happy): a month-exact span keeps its HEAD value
def test_month_exact_span_unchanged() -> None:
    candidate = _dated_candidate(
        Position(position_id="p1", title="Dev", start_date="2021-03", end_date="2023-08", is_current=False),
    )
    assert total_experience_months(candidate, reference_date=_S39_REFERENCE) == 29


# S39-02 (happy): exact span contributes 6 (2021-03..2021-09); year-only 2022..2024 gives midpoint 24
def test_mixed_exact_and_year_only() -> None:
    candidate = _dated_candidate(
        Position(position_id="p1", title="Dev", start_date="2021-03", end_date="2021-09", is_current=False),
        Position(position_id="p2", title="Dev", start_date="2022", end_date="2024", is_current=False),
    )
    assert total_experience_months(candidate, reference_date=_S39_REFERENCE) == 30


# S39-02 (failure): an unknown end date gets no midpoint substitute (HEAD behaviour: None)
def test_unknown_dates_no_midpoint() -> None:
    candidate = _dated_candidate(
        Position(position_id="p1", title="Dev", start_date="2021", is_current=False),
    )
    assert total_experience_months(candidate, reference_date=_S39_REFERENCE) is None
