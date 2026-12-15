"""Offline CLI surfaces and the composition root."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from job_automation.candidate.domain.intake import IntakeReviewState, UpfrontPersonalFactsCommand
from job_automation.candidate.domain.models import Candidate, IntakeGap, Location, PersonalInfo
from job_automation.entrypoints import _intake, app
from job_automation.entrypoints.bootstrap import IntakeContainer, build_extraction_pipeline, build_intake_container
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.resume_parser import (
    DEFAULT_LLM_NUM_CTX,
    DEFAULT_OLLAMA_NUM_PREDICT,
    LLMResumeParser,
)
from job_automation.shared.llm import LLMRequest, LLMResult
from job_automation.skills.application.service import SkillCatalogService
from job_automation.skills.domain.models import CanonicalSkill, SkillCatalog, SkillRelation
from job_automation.skills.ports import ProposedSkillRelation, SkillRelationProposalBatch


class _NullPort:
    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        raise AssertionError("offline test must not invoke the model")


class _MemorySkillRepository:
    def __init__(self) -> None:
        self.skills: dict[str, CanonicalSkill] = {}
        self.relations: list[SkillRelation] = []

    def load_catalog(self) -> SkillCatalog:
        return SkillCatalog(skills=tuple(self.skills.values()), relations=tuple(self.relations))

    def upsert_skill(self, skill: CanonicalSkill) -> None:
        self.skills[skill.skill_id] = skill

    def upsert_relations(self, relations: Sequence[SkillRelation]) -> None:
        self.relations.extend(relations)


class _Proposer:
    async def propose(self, skill_names: Sequence[str]) -> SkillRelationProposalBatch:
        return SkillRelationProposalBatch(
            relations=(
                ProposedSkillRelation(source_skill="Docker", target_skill="SQLite", relation_type="related_to"),
            )
        )


def _upfront() -> UpfrontPersonalFactsCommand:
    return UpfrontPersonalFactsCommand(
        personal_info=PersonalInfo(
            first_name="Mina", last_name="Example", location=Location(country="Canada"),
        ),
    )


def test_bootstrap_seeds_the_catalog_once_and_reports_the_container(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "application")
    container = build_intake_container(settings, llm_port=_NullPort())
    assert isinstance(container, IntakeContainer)
    first = container.skill_service.catalog()
    skill_ids = {skill.skill_id for skill in first.skills}
    assert {"sk-ml", "sk-py", "sk-sql", "sk-web-api", "sk-docker"} <= skill_ids
    assert {"sk-fastapi", "sk-sqlite", "sk-pg"} <= {relation.source_skill_id for relation in first.relations}

    restarted = build_intake_container(settings, llm_port=_NullPort())
    assert restarted.skill_service.catalog() == first
    assert restarted.service.get_active_state() is None


def test_extraction_pipeline_honours_settings_bounds(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "application")
    parser = build_extraction_pipeline(settings, llm_port=_NullPort())
    assert parser.max_chars == settings.max_extract_chars
    assert parser.max_tokens == settings.ollama_num_predict
    assert parser.context_limit == settings.llm_num_ctx
    assert parser.max_retries == settings.max_extract_retries
    assert parser.model_name == (settings.model_extract.strip() or "local-extract")


def test_cli_rejects_sensitive_flags_without_echo(capsys: pytest.CaptureFixture[str]) -> None:
    canary = "SYNTHETIC-CLI-PII"
    for flag in ("--dob", "--ssn", "--email", "--phone"):
        with pytest.raises(SystemExit) as error:
            app.main(["upfront", flag, canary])
        assert error.value.code == 2
        capture = capsys.readouterr()
        assert canary not in capture.out + capture.err


def test_cli_status_and_catalog_list_are_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    offline = lambda settings: build_intake_container(settings, llm_port=_NullPort())  # noqa: E731
    monkeypatch.setattr(_intake, "build_intake_container", offline)

    assert app.main(["status"]) == 0
    assert json.loads(capsys.readouterr().out) == {"candidate": None, "review": None}

    assert app.main(["catalog-list"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert any(skill["skill_id"] == "sk-py" for skill in catalog["skills"])
    assert any(relation["relation_type"] == "implies" for relation in catalog["relations"])

    assert app.main(["resolve-skill", "Python"]) == 1
    assert "CandidateNotFoundError" in capsys.readouterr().err


def test_cli_upfront_revision_conflict_is_rejected_without_echoing_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    offline = lambda settings: build_intake_container(settings, llm_port=_NullPort())  # noqa: E731
    monkeypatch.setattr(_intake, "build_intake_container", offline)
    canary = "SYNTHETIC-CONFLICT-CANARY"
    path = tmp_path / "command.json"
    path.touch(mode=0o600)
    path.write_text(
        json.dumps({"personal_info": {"first_name": "Mina", canary: "value"}, "expected_revision": 4}),
        encoding="utf-8",
    )
    assert app.main(["upfront", "--input-file", str(path), "--expected-revision", "2"]) == 1
    capture = capsys.readouterr()
    assert capture.out == "" and capture.err == "intake: invalid_input\n"
    assert canary not in capture.out + capture.err


def test_cli_upfront_persists_only_public_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    offline = lambda settings: build_intake_container(settings, llm_port=_NullPort())  # noqa: E731
    monkeypatch.setattr(_intake, "build_intake_container", offline)
    path = tmp_path / "command.json"
    path.touch(mode=0o600)
    path.write_text(_upfront().model_dump_json(), encoding="utf-8")
    assert app.main(["upfront", "--input-file", str(path)]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["candidate"]["revision"] == 1
    location = state["candidate"]["personal_info"]["location"]
    assert location["country"] == "Canada"
    assert "street" not in location and "postal_code" not in location
    assert state["review"]["upfront_facts_reviewed"] is True


def test_cli_enrich_skills_prints_the_validated_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    service = SkillCatalogService(_MemorySkillRepository(), proposer=_Proposer())
    service.ensure_seeded()

    class _FakeContainer:
        def __init__(self) -> None:
            self.skill_service = service
            self.service = None

    monkeypatch.setattr(_intake, "build_intake_container", lambda settings: _FakeContainer())
    assert app.main(["enrich-skills", "Docker", "SQLite"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert any(
        relation["source_skill_id"] == "sk-docker"
        and relation["target_skill_id"] == "sk-sqlite"
        and relation["source"] == "llm_validated"
        for relation in catalog["relations"]
    )


def test_cli_hides_private_gap_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    settings = AppSettings(app_data_root=tmp_path / "application")
    container = build_intake_container(settings, llm_port=_NullPort())
    candidate = Candidate(
        candidate_id="candidate-fixture",
        personal_info=PersonalInfo(
            first_name="Mina",
            last_name="Example",
            location=Location(street="42 Harbor Street", country="Canada"),
        ),
    )
    gap = IntakeGap(
        gap_id="gap-street",
        field_key="personal_info.location.street",
        reason="legacy_field_retired:location.address",
        blocking=True,
        detail="42 Harbor Street, Toronto M5V 1A1",
    )
    container.repo.upsert_upfront_candidate(
        candidate, IntakeReviewState(base_revision=0, gaps=(gap,)), expected_revision=None,
    )
    monkeypatch.setattr(
        _intake, "build_intake_container", lambda settings: build_intake_container(settings, llm_port=_NullPort())
    )
    assert app.main(["status"]) == 0
    output = capsys.readouterr().out
    assert "42 Harbor Street" not in output
    review = json.loads(output)["review"]
    assert review["gaps"][0]["field_key"] == "personal_info.location.street"
    assert "detail" not in review["gaps"][0]


def test_cli_review_requires_an_existing_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "application"))
    offline = lambda settings: build_intake_container(settings, llm_port=_NullPort())  # noqa: E731
    monkeypatch.setattr(_intake, "build_intake_container", offline)
    path = tmp_path / "command.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps({"candidate_id": "cand-missing", "expected_revision": 0}), encoding="utf-8")
    assert app.main(["review", "--input-file", str(path)]) == 1
    assert capsys.readouterr().err == "intake: CandidateNotFoundError\n"


def test_catalog_service_resolves_seeded_skills_without_a_candidate(tmp_path: Path) -> None:
    service = SkillCatalogService(_MemorySkillRepository())
    service.ensure_seeded()
    catalog = asyncio.run(service.enrich(["Python", "SQLite"]))
    assert catalog == service.catalog()
    candidate = Candidate(candidate_id="cand-1")
    assert service.resolve(candidate, ["Python"], reference_date=date(2026, 12, 6))[0].status == "missing"


def test_settings_and_parser_defaults_agree_and_are_secret_free(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "application")
    assert settings.llm_num_ctx == DEFAULT_LLM_NUM_CTX == 16_384
    assert settings.ollama_num_predict == DEFAULT_OLLAMA_NUM_PREDICT == 8_192
    parser = LLMResumeParser(_NullPort())
    assert parser.context_limit == DEFAULT_LLM_NUM_CTX
    assert parser.max_tokens == DEFAULT_OLLAMA_NUM_PREDICT
    dumped = json.dumps(settings.model_dump(mode="json"))
    for secret_marker in ("sk-", "ghp_", "AIza", "-----BEGIN"):
        assert secret_marker not in dumped


def test_cli_gaps_parser_surface_and_help() -> None:
    parser = app.build_parser()
    help_text = parser.format_help()
    assert "gaps" in help_text
    parsed_default = parser.parse_args(["gaps"])
    assert parsed_default.action == "gaps"
    assert parsed_default.expected_revision is None
    parsed_rev = parser.parse_args(["gaps", "--expected-revision", "3"])
    assert parsed_rev.action == "gaps"
    assert parsed_rev.expected_revision == 3


def test_main_loads_env_file_without_exports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S07-07: models set only in .env reach AppSettings without shell exports."""
    import os  # noqa: PLC0415
    import runpy  # noqa: PLC0415

    environ = {k: v for k, v in os.environ.items() if "MODEL_" not in k}
    monkeypatch.setattr(os, "environ", environ)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("MODEL_WRITER=writer-x\nMODEL_FORM=form-y\n", encoding="utf-8")
    seen: list[AppSettings] = []

    def capture(argv: list[str]) -> int:
        seen.append(AppSettings())
        return 0

    monkeypatch.setattr(app, "main", capture)
    with pytest.raises(SystemExit) as stop:
        runpy.run_module("job_automation", run_name="__main__")
    assert stop.value.code == 0
    assert (seen[0].model_writer, seen[0].model_form) == ("writer-x", "form-y")


def test_env_example_lists_every_settings_field() -> None:
    """S07-07: .env.example documents every AppSettings field by one of its names."""
    lines = (Path(__file__).parents[2] / ".env.example").read_text(encoding="utf-8").splitlines()
    keys = {line.split("=", 1)[0].lstrip("# ").strip() for line in lines if "=" in line}
    for name, field in AppSettings.model_fields.items():
        alias = field.validation_alias
        names = set(getattr(alias, "choices", ())) | {f"JOB_AGENT_{name.upper()}"}
        assert names & keys, name


def test_short_commands_route_to_intake_forms(monkeypatch: pytest.MonkeyPatch) -> None:  # IFP-04
    """profile and gaps are the upfront form and the gap form in python -m job_automation."""

    calls: list[str] = []

    def record(name: str) -> int:
        calls.append(name)
        return 0

    monkeypatch.setattr(_intake, "build_intake_container", lambda settings: SimpleNamespace(service="service"))
    monkeypatch.setattr(_intake, "_run_form", lambda service, keys, strict, revision: record("upfront"))
    monkeypatch.setattr(_intake, "_run_interactive_gaps", lambda container, revision: record("gaps"))
    assert app.main(["profile"]) == 0
    assert app.main(["gaps"]) == 0
    assert calls == ["upfront", "gaps"]


def _offline_container(tmp_path: Path) -> IntakeContainer:
    settings = AppSettings(app_data_root=tmp_path / "application")
    return build_intake_container(settings, llm_port=_NullPort())


def _scripted_input(monkeypatch: pytest.MonkeyPatch, answers: list[str]) -> None:
    queue = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(queue))


def test_profile_prompts_region_and_stores_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S37-04: the profile form asks for region and stores what was typed."""
    container = _offline_container(tmp_path)
    _scripted_input(monkeypatch, ["ON", "y"])
    assert _intake._run_form(container.service, ("region",), False) == 0
    state = container.service.get_active_state()
    assert state is not None
    assert state[0].personal_info.location is not None
    assert state[0].personal_info.location.region == "ON"


def test_region_long_name_not_uppercased(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S37-04: region is uppercased only when it is a short code."""
    container = _offline_container(tmp_path)
    _scripted_input(monkeypatch, ["Ontario", "y"])
    assert _intake._run_form(container.service, ("region",), False) == 0
    state = container.service.get_active_state()
    assert state is not None
    assert state[0].personal_info.location is not None
    assert state[0].personal_info.location.region == "Ontario"


def test_gaps_list_city_and_region_when_unset(tmp_path: Path) -> None:
    """S37-04: a country-only profile lists city and region as non-blocking gaps."""
    container = _offline_container(tmp_path)
    container.service.submit_upfront_facts(_upfront())
    state = container.service.get_active_state()
    assert state is not None and state[1] is not None
    by_field = {gap.field_key: gap for gap in state[1].gaps}
    for field_key in ("personal_info.location.city", "personal_info.location.region"):
        assert field_key in by_field, field_key
        assert by_field[field_key].blocking is False


def test_gaps_clear_after_profile_fill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S37-04: filling city and region through the profile removes both gap ids."""
    container = _offline_container(tmp_path)
    container.service.submit_upfront_facts(_upfront())
    before = container.service.get_active_state()
    assert before is not None and before[1] is not None
    assert "personal_info.location.city" in {gap.field_key for gap in before[1].gaps}
    _scripted_input(monkeypatch, ["Toronto", "ON", "y"])
    assert _intake._run_form(container.service, ("city", "region"), False) == 0
    state = container.service.get_active_state()
    assert state is not None and state[1] is not None
    fields = {gap.field_key for gap in state[1].gaps}
    assert "personal_info.location.city" not in fields
    assert "personal_info.location.region" not in fields
