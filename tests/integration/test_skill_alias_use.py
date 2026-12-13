"""Alias and implication aware skill ownership in the pre-screen (S26-06)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from job_automation.candidate.domain.intake import ConfirmReadyCommand
from job_automation.entrypoints.config import AppSettings
from job_automation.jobs.application.pipeline import PipelinePorts, PrescreenProfile, prescreen
from job_automation.jobs.domain.models import JobModel, MatchResult, SkillReq
from job_automation.jobs.domain.policies import Qualification, match_job
from job_automation.jobs.ports import JobChunks
from job_automation.skills.domain.models import normalize_skill_name
from job_automation.skills.domain.resolver import expand_terms, owned_keys
from job_automation.skills.domain.seed import build_seed_catalog
from job_automation.tailoring.domain.documents import select_evidence


@dataclass(frozen=True)
class _Authorization:
    country_code: str
    authorized: bool
    requires_sponsorship: bool | None


_CA_AUTH = _Authorization(country_code="CA", authorized=True, requires_sponsorship=False)


def _profile(*owned: str) -> PrescreenProfile:
    return PrescreenProfile(owned_keys(build_seed_catalog(), owned), False, False)


def _chunks(*names: str) -> JobChunks:
    text = "Requirements\n" + "\n".join(f"- {name}" for name in names)
    return JobChunks(requirements=text, keywords=", ".join(names))


def test_prescreen_counts_alias_and_implied() -> None:
    chunks = _chunks("MS SQL", "unit tests", "C#")
    assert prescreen(chunks, _profile("SQL Server", "xUnit", "C#")) is None


def _supported(*owned: str) -> Callable[[Qualification], bool]:
    """Mirror of the bootstrap skill callback: owned closure keys, years path left to the resolver."""
    keys = owned_keys(build_seed_catalog(), owned)

    def supported(item: Qualification) -> bool:
        return item.minimum_years is None and normalize_skill_name(item.name) in keys

    return supported


def _job(*required: str) -> JobModel:
    return JobModel(
        countries=("CA",),
        sponsorship="offered",
        required_skills=tuple(SkillReq(name=name) for name in required),
    )


def test_match_job_alias_and_implied_supported() -> None:
    model = _job("MS SQL", "unit tests")
    result = match_job(model, (_supported("SQL Server", "xUnit", "C#"), (_CA_AUTH,)))
    assert isinstance(result, MatchResult)
    assert result.route == "proceed"
    assert result.coverage == 1.0


def test_related_only_skill_stays_missing() -> None:
    chunks = _chunks("SQL Server", "Kafka", "Docker")
    assert prescreen(chunks, _profile("Azure SQL")) == "skills_below_60"
    result = match_job(_job("SQL Server"), (_supported("Azure SQL"), (_CA_AUTH,)))
    assert result.route == "skip"
    assert result.reason == "skills_below_60"
    assert result.coverage == 0.0


def _q(name: str) -> Qualification:
    return Qualification(kind="skill", name=name, importance="required")


# Bootstrap seam: real SQLite, stored candidate, composed callbacks (S26-06).
def _stored_candidate_ports(tmp_path: Path, *skills: str) -> PipelinePorts:
    from job_automation.entrypoints.bootstrap import build_pipeline_ports

    return build_pipeline_ports(_ingest_candidate(tmp_path, *skills), title="Dev", location="CA")


def _ingest_candidate(tmp_path: Path, *skills: str) -> AppSettings:
    from job_automation.entrypoints.bootstrap import build_intake_container
    from tests.integration.test_intake_workflow import _extraction_payload, _ExtractionPort, _upfront

    settings = AppSettings(app_data_root=tmp_path)
    port = _ExtractionPort()
    payload = _extraction_payload()
    payload["skills"] = [{"name": name} for name in skills]
    experience = payload["experience"]
    assert isinstance(experience, list)
    experience[0]["skills"] = list(skills)
    port.payload = payload
    service = build_intake_container(settings, llm_port=port).service
    initial = service.submit_upfront_facts(_upfront())
    asyncio.run(
        service.ingest_and_extract_resume(
            raw_bytes=b"Mina Example\nSkills: " + ", ".join(skills).encode() + b"\n",
            filename="synthetic.txt",
            expected_revision=initial.revision,
        )
    )
    return settings


def test_select_evidence_selects_alias_skills(tmp_path: Path) -> None:
    from job_automation.entrypoints.bootstrap import build_intake_container
    from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository

    settings = _ingest_candidate(tmp_path, "SQL Server", "xUnit", "HTML5")
    database = build_intake_container(settings).db
    container = build_intake_container(settings)
    found = SQLiteCandidateRepository(database).get_active_candidate()
    assert found is not None
    stored = found[0]
    candidate = container.service.confirm_candidate_ready(
        ConfirmReadyCommand(candidate_id=stored.candidate_id, expected_revision=stored.revision)
    )
    terms = expand_terms(
        build_seed_catalog(), ("MS SQL", "unit tests", "HTML"), [s.name for s in candidate.skills]
    )
    evidence = select_evidence(candidate, terms).full_text()
    assert all(name in evidence for name in ("SQL Server", "xUnit", "HTML5"))


def test_bootstrap_prescreen_and_match_use_alias_and_implied(tmp_path: Path) -> None:
    ports = _stored_candidate_ports(tmp_path, "SQL Server", "xUnit", "C#")
    assert ports.profile is not None
    profile = ports.profile()
    assert {"ms sql", "unit testing", "sql"} <= {name.casefold() for name in profile.skills}
    supported, authorizations = ports.evidence()
    assert supported(_q("MS SQL"))
    assert supported(_q("unit tests"))
    assert not supported(_q("Kafka"))
    result = match_job(_job("MS SQL", "unit tests"), (supported, (_CA_AUTH, *authorizations)))
    assert (result.route, result.coverage) == ("proceed", 1.0)


def test_bootstrap_related_only_skill_stays_missing(tmp_path: Path) -> None:
    ports = _stored_candidate_ports(tmp_path, "Azure SQL")
    assert ports.profile is not None
    assert "sql server" not in {name.casefold() for name in ports.profile().skills}
    supported, _ = ports.evidence()
    assert not supported(_q("SQL Server"))


def test_tailoring_service_selects_evidence_for_raw_alias(tmp_path: Path) -> None:
    """Bootstrap-built TailoringService: posting names MSSQL, candidate owns SQL Server (S26-06)."""
    from job_automation.benchmarks.tailor import build_job
    from job_automation.entrypoints.bootstrap import build_intake_container, build_tailoring_container
    from job_automation.shared.llm_counting import CountingLLMPort
    from tests.support.tailoring_fakes import _CASE, _FACT, _payload, _Scripted

    settings = _ingest_candidate(tmp_path, *(f"Filler{i:02d}" for i in range(30)), "SQL Server", "xUnit")
    container = build_intake_container(settings)
    database = container.db
    found = container.repo.get_active_candidate()
    assert found is not None
    container.service.confirm_candidate_ready(
        ConfirmReadyCommand(candidate_id=found[0].candidate_id, expected_revision=found[0].revision)
    )
    llm = CountingLLMPort(_Scripted(_payload(_FACT)), record_requests=True)
    service = build_tailoring_container(settings, database, llm_port=llm).service
    spec = {**_CASE["job"], "description": "We use MSSQL daily.", "terms": ["MSSQL"]}
    asyncio.run(service.tailor(build_job("job-0", spec), "advance"))
    user = str(next(m.content for m in llm.recorded_requests[0].messages if m.role == "user"))
    assert "SQL Server" in user[user.index("<facts>") : user.index("</facts>")]


class _FormPage:
    """One required free-text question; records what the bootstrap-built FormService fills."""

    def __init__(self) -> None:
        self.filled: dict[str, str] = {}

    async def snapshot(self) -> object:
        from job_automation.forms.domain.page import FormField, PageSnapshot

        field = FormField(id="q1", label="Briefly describe your relevant database work", kind="textarea", required=True)
        return PageSnapshot(fields=(field,))

    async def fill(self, field_id: str, value: str) -> None:
        self.filled[field_id] = value


def test_form_answerer_receives_alias_evidence(tmp_path: Path) -> None:
    """Bootstrap FormService: posting names MSSQL, candidate owns SQL Server; answerer gets it (S26-06)."""
    from typing import cast

    from job_automation.benchmarks.tailor import build_job
    from job_automation.entrypoints.bootstrap import build_forms_container, build_intake_container
    from job_automation.forms.ports import PagePort
    from job_automation.shared.llm_counting import CountingLLMPort
    from tests.support.tailoring_fakes import _Scripted

    settings = _ingest_candidate(tmp_path, *(f"Filler{i:02d}" for i in range(30)), "SQL Server", "xUnit")
    container = build_intake_container(settings)
    found = container.repo.get_active_candidate()
    assert found is not None
    container.service.confirm_candidate_ready(
        ConfirmReadyCommand(candidate_id=found[0].candidate_id, expected_revision=found[0].revision)
    )

    async def pause(reason: str) -> bool:
        return False

    async def review(rows: tuple[tuple[str, str], ...]) -> str:
        return "submit"

    payload = {"answers": [{"id": "q1", "value": "Daily database work on SQL Server."}]}
    llm = CountingLLMPort(_Scripted(payload), record_requests=True)
    forms = build_forms_container(
        settings, container.db, pause=pause, review=review, llm_port=llm  # type: ignore[arg-type]
    )
    job = build_job(
        "job-0",
        {"title": "Developer", "company": "Example Corp", "description": "We use MSSQL daily.", "terms": ["MSSQL"]},
    )
    page = _FormPage()
    asyncio.run(forms.service.fill_page(job, cast(PagePort, page)))
    user = str(next(m.content for m in llm.recorded_requests[0].messages if m.role == "user"))
    assert "SQL Server" in user[user.index("<facts>") : user.index("</facts>")]


def test_skill_kin_alias_parent_child_not_related() -> None:
    """skill_kin: alias + implies parent/child kin per known term; related_to never included (S29-05, D5)."""
    from job_automation.skills.domain.resolver import skill_kin

    kin = skill_kin(build_seed_catalog(), ("sqlite", "sql", "html", "azure sql", "zz unknown skill"))
    assert "sql" in kin["sqlite"]
    assert {"sqlite", "t-sql"} <= kin["sql"]
    assert "html5" in kin["html"]
    assert "sql server" not in kin["azure sql"]
    assert "zz unknown skill" not in kin
