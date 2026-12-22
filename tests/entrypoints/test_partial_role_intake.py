"""Deterministic role evidence is a partial import, never permission to run."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.candidate.domain.intake import (
    ROLE_EVIDENCE_REVIEW,
    ROLE_EVIDENCE_REVIEW_CODE,
    ConfirmReadyCommand,
    ReviewPatchCommand,
)
from job_automation.candidate.domain.role_evidence import anchored_role_evidence
from job_automation.entrypoints import app, bootstrap
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.shared.errors import CandidateNotReadyError
from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot

_SOURCE = """Alex Example
alex.example@example.test
Experience
Systems Developer — Pine Studio
Toronto, Canada | 2022-05 to Present
- Wrote validation tests.
Ocean Labs — Support Technician, Data Tools
2020 to 2021 | On-site
• Documented a support handoff.
Technical Leadership
Team Director — Research Engineer
2018 to 2019
Current study
Product Developer — Future Plans
2020 to 2023
Projects
Rain Gauge
Education
North Lake College
"""


class _RoleFailure:
    def __init__(self, *, fail_projects: bool = False) -> None:
        self.calls: list[str] = []
        self.fail_projects = fail_projects

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        fields = schema.model_json_schema()["properties"]
        if "experience" in fields:
            self.calls.append("roles")
            raise LLMSchemaError("no role response")
        if "projects" in fields:
            self.calls.append("projects")
            if self.fail_projects:
                raise LLMSchemaError("no project response")
            payload: dict[str, object] = {"complete": True, "projects": [{"name": "Rain Gauge"}]}
        else:
            self.calls.append("profile")
            payload = {
                "complete": True, "first_name": "Alex", "last_name": "Example", "location_country": "Canada",
                "education": [{"institution": "North Lake College"}],
            }
        return LLMResult(
            request_id=request.request_id, parsed=schema.model_validate(payload), model_name="synthetic",
            usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=40),
        )


def test_anchored_roles_keep_source_evidence_and_abstain_from_ambiguous_rows() -> None:
    roles = anchored_role_evidence(_SOURCE)
    assert [(r.title, r.company, r.start_date, r.end_date) for r in roles] == [
        ("Systems Developer", "Pine Studio", "2022-05", "Present"),
        ("Support Technician, Data Tools", "Ocean Labs", "2020", "2021"),
    ]
    assert [r.highlights for r in roles] == [["Wrote validation tests."], ["Documented a support handoff."]]
    assert not anchored_role_evidence("Responsibility\nSystems Developer — Pine Studio\n2022 to 2024")


def test_failure_returns_private_review_marker_without_spending_an_extra_model_call() -> None:
    port = _RoleFailure()
    out = asyncio.run(LLMResumeParser(port, max_retries=0).extract(_SOURCE))
    assert port.calls == ["profile", "roles", "projects"]
    assert out.role_evidence_only
    assert "role_evidence_only" not in out.model_dump()
    assert out.experience and len(out.experience) == 2
    assert out.projects and out.projects[0].name == "Rain Gauge"
    with pytest.raises(LLMSchemaError):
        asyncio.run(LLMResumeParser(_RoleFailure(fail_projects=True), max_retries=0).extract(_SOURCE))


def test_load_saves_the_partial_profile_but_run_requires_explicit_review(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "state", max_extract_retries=0)
    source = tmp_path / "resume.txt"
    source.write_text(_SOURCE, encoding="utf-8")
    port = _RoleFailure()
    with pytest.raises(CandidateNotReadyError, match=ROLE_EVIDENCE_REVIEW_CODE):
        app.load_resume(settings, source, llm_port=port, private_lines=())
    service = bootstrap.build_intake_container(settings, llm_port=port).service
    found = service.get_active_state()
    assert found is not None
    candidate, review = found
    assert candidate.intake_status == "in_review" and len(candidate.employment) == 2
    assert review is not None and review.role_evidence_requires_review and review.has_pending_items
    with pytest.raises(CandidateNotReadyError):
        service.confirm_candidate_ready(ConfirmReadyCommand(
            candidate_id=candidate.candidate_id, expected_revision=candidate.revision,
        ))
    ports = bootstrap.build_pipeline_ports(settings, title="Developer", location="CA")
    try:
        assert ports.ready() == ROLE_EVIDENCE_REVIEW_CODE
    finally:
        ports.close()


class _TimedRole(_RoleFailure):
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        if "experience" in schema.model_json_schema()["properties"]:
            self.calls.append("roles")
            await asyncio.sleep(1.0)
            raise AssertionError("hard deadline should have cancelled the role request")
        return await super().invoke(request, schema)


def test_timed_role_call_uses_grounded_recovery_without_retry() -> None:
    port = _TimedRole()
    result = asyncio.run(LLMResumeParser(port, timeout_s=0.05).extract(_SOURCE))
    # The parser's own timeout gets no generic retry; only the halved Experience retry fires.
    assert port.calls == ["profile", "roles", "roles", "projects"]
    assert result.role_evidence_only and result.experience and len(result.experience) == 2


class _InadequateRoleRetry(_RoleFailure):
    def __init__(self, returned_role: dict[str, str]) -> None:
        super().__init__()
        self.returned_role = returned_role

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        if "experience" not in schema.model_json_schema()["properties"]:
            return await super().invoke(request, schema)
        return LLMResult(
            request_id=request.request_id,
            parsed=schema.model_validate({"complete": True, "experience": [self.returned_role]}),
            model_name="synthetic",
            usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=40),
        )


@pytest.mark.parametrize("returned_role", [
    {"company": "Technical Leadership", "title": "Team Director"},
    {"company": "Pine Studio", "title": "Systems Developer", "start_date": "2022-05", "end_date": "Present"},
], ids=["structural-echo", "one-of-two"])
def test_role_reimport_cannot_clear_review_but_explicit_acknowledgment_can(
    tmp_path: Path, returned_role: dict[str, str],
) -> None:
    settings = AppSettings(app_data_root=tmp_path / "state", max_extract_retries=0)
    source = tmp_path / "resume.txt"
    source.write_text(_SOURCE, encoding="utf-8")
    with pytest.raises(CandidateNotReadyError, match=ROLE_EVIDENCE_REVIEW_CODE):
        app.load_resume(settings, source, llm_port=_RoleFailure(), private_lines=())
    retry = _InadequateRoleRetry(returned_role)
    with pytest.raises(CandidateNotReadyError, match=ROLE_EVIDENCE_REVIEW_CODE):
        app.load_resume(settings, source, llm_port=retry, private_lines=())

    service = bootstrap.build_intake_container(settings, llm_port=retry).service
    found = service.get_active_state()
    assert found is not None
    candidate, review = found
    assert review is not None and review.role_evidence_requires_review
    assert {"Pine Studio", "Ocean Labs"} <= {employer.company for employer in candidate.employment}
    ids = tuple(gap.gap_id for gap in review.gaps if gap.reason == ROLE_EVIDENCE_REVIEW)
    assert len(ids) == 1
    ports = bootstrap.build_pipeline_ports(settings, title="Developer", location="CA")
    try:
        assert ports.ready() == ROLE_EVIDENCE_REVIEW_CODE
        _, reviewed = service.apply_review_edits(ReviewPatchCommand(
            candidate_id=candidate.candidate_id, expected_revision=candidate.revision, acknowledge_gap_ids=ids,
        ))
        assert not reviewed.role_evidence_requires_review
        assert ports.ready() is None
    finally:
        ports.close()
