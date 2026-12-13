"""Saved-search, run, extract and tailor subcommands of the single app, offline, plus the composition root."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation.entrypoints import _job_search, app
from job_automation.entrypoints._job_search import ROLES, CliPorts, MissingRolesError
from job_automation.entrypoints.bootstrap import build_intake_container, build_job_search_container
from job_automation.entrypoints.config import AppSettings
from job_automation.infrastructure.llm.job_inference import (
    JobModelExtraction,
    LLMJobModelExtractor,
    LLMJobQueryExpansion,
)
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.infrastructure.llm.skill_relation_proposer import LLMSkillRelationProposer
from job_automation.infrastructure.locking.local_lock import AsyncSearchLease, SerializedLLMPort
from job_automation.infrastructure.search.jobspy_adapter import JobSpyAdapter, LookupRequest, LookupRows
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.jobs.application.service import JobSearchService
from job_automation.jobs.domain.models import (
    Job,
    JobAlias,
    JobDescription,
    JobFingerprint,
    JobLocation,
    JobModel,
    JobPostingFacts,
    JobPreferences,
    JobPreferencesPayload,
    JobSourceKey,
    SearchScope,
    SearchTarget,
)
from job_automation.jobs.ports import (
    BoardSearchResult,
    ExpansionProposal,
    ExpansionRequest,
    JobQueryExpansionPort,
    JobSearchPort,
    JobSearchResultEntry,
    ListJobResults,
    LookupCoverage,
    RunJobSearch,
    SearchQuery,
)
from job_automation.shared.errors import StaleRevisionError
from job_automation.shared.ids import RequestId
from job_automation.shared.llm import LLMError, LLMPriority, LLMRequest, LLMResult, UsageSnapshot
from job_automation.tailoring.application.service import TailoringService
from tests.support.offline import FakeJobSearch, ScriptedLLM, seed_candidate

_CANARY = "SYNTHETIC-DESCRIPTION-CANARY"


def _payload() -> JobPreferencesPayload:
    return JobPreferencesPayload(
        schema_version=1,
        targets=(SearchTarget(title="Python Developer"),),
        scopes=(SearchScope(country_code="CA", work_mode="remote"),),
    )


def _preferences(revision: int = 1) -> JobPreferences:
    return JobPreferences(preferences_id="p-1", candidate_id="c-1", revision=revision, payload=_payload())


def _job() -> Job:
    key = JobSourceKey(provider="indeed", provider_job_id="cli-1")
    return Job(
        schema_version=1,
        job_id="job-cli",
        revision=2,
        canonical_source=key,
        aliases=(JobAlias(source=key, url="https://www.indeed.com/viewjob?jk=cli-1"),),
        posting=JobPostingFacts(title="Python Developer", company="Example", remote_country_codes=("CA",)),
        description=JobDescription(
            source=key,
            text=_CANARY,
            sha256=hashlib.sha256(_CANARY.encode("utf-8")).hexdigest(),
            sanitizer_version=1,
        ),
    )


def _entry() -> JobSearchResultEntry:
    return JobSearchResultEntry(
        run_id="run-1",
        preferences_id="p-1",
        preferences_revision=1,
        job_id="job-cli",
        job_revision=2,
        queue_position=1,
        extraction_status="ready",
    )


class _Service:
    def __init__(self) -> None:
        self.created: list[JobPreferencesPayload] = []
        self.replaced: list[tuple[str, int, JobPreferencesPayload]] = []
        self.search_calls = 0
        self.resume_calls = 0

    def create_preferences(self, payload: JobPreferencesPayload) -> JobPreferences:
        self.created.append(payload)
        return _preferences()

    def replace_preferences(
        self, preferences_id: str, expected_revision: int, payload: JobPreferencesPayload
    ) -> JobPreferences:
        self.replaced.append((preferences_id, expected_revision, payload))
        return _preferences(expected_revision + 1)

    def show_preferences(self, preferences_id: str) -> JobPreferences:
        return _preferences()

    def list_preferences(self) -> tuple[JobPreferences, ...]:
        return (_preferences(),)

    async def search_jobs(self, preferences_id: str, expected_revision: int) -> RunJobSearch:
        self.search_calls += 1
        return RunJobSearch(
            status="complete",
            run_id="run-1",
            preferences_id=preferences_id,
            preferences_revision=expected_revision,
            ready_count=1,
        )

    async def resume_search(
        self, preferences_id: str, expected_revision: int, run_id: str
    ) -> RunJobSearch:
        self.resume_calls += 1
        return RunJobSearch(
            status="complete",
            run_id=run_id,
            preferences_id=preferences_id,
            preferences_revision=expected_revision,
            ready_count=1,
        )

    def list_results(self, preferences_id: str) -> ListJobResults:
        entry = _entry()
        return ListJobResults(
            preferences_id=preferences_id,
            preferences_revision=1,
            run_id="run-1",
            phase="complete",
            coverage=(LookupCoverage(query_ordinal=0, provider="indeed", status="exhausted_supported_search"),),
            ready=(entry,),
            prepared=(_job(),),
        )


class _Container:
    def __init__(self) -> None:
        self.service = _Service()
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def _install(monkeypatch: pytest.MonkeyPatch) -> _Container:
    container = _Container()
    monkeypatch.setattr(
        _job_search, "build_job_search_container", lambda settings: container
    )
    return container


def _private_file(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "command.json"
    path.touch(mode=0o600)
    path.write_text(content, encoding="utf-8")
    return path


def test_parser_rejects_unknown_flags_without_echo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    canary = "SYNTHETIC-CLI-CANARY"
    with pytest.raises(SystemExit) as error:
        app.main(["preferences-show", "--preferences-id", canary, "--unknown"])
    assert error.value.code == 2
    capture = capsys.readouterr()
    assert canary not in capture.out + capture.err


def test_preferences_create_replace_show_and_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    container = _install(monkeypatch)
    path = _private_file(tmp_path, _payload().model_dump_json())
    assert app.main(["preferences-create", "--input-file", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"preferences_id": "p-1", "revision": 1}

    assert (
        app.main(
            [
                "preferences-replace",
                "--preferences-id",
                "p-1",
                "--expected-revision",
                "1",
                "--input-file",
                str(path),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"preferences_id": "p-1", "revision": 2}

    assert app.main(["preferences-show", "--preferences-id", "p-1"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["payload"]["targets"][0]["title"] == "Python Developer"

    assert app.main(["preferences-list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["preferences"] == [
        {"preferences_id": "p-1", "revision": 1, "title_count": 1, "scope_count": 1}
    ]
    assert container.closed == 4


def test_search_and_resume_print_safe_outcomes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    container = _install(monkeypatch)
    assert (
        app.main(["search", "--preferences-id", "p-1", "--expected-revision", "1"]) == 0
    )
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["status"] == "complete" and outcome["ready_count"] == 1
    assert container.service.search_calls == 1

    assert (
        app.main(
            ["resume-search", "--preferences-id", "p-1", "--expected-revision", "1", "--run-id", "run-1"]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["run_id"] == "run-1"
    assert container.service.resume_calls == 1


def test_results_print_metadata_without_description_text(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(monkeypatch)
    assert app.main(["results", "--preferences-id", "p-1"]) == 0
    output = capsys.readouterr().out
    assert _CANARY not in output
    payload = json.loads(output)
    assert payload["counts"] == {"ready": 1, "pending": 0, "unresolved": 0}
    assert payload["ready"][0]["title"] == "Python Developer"
    assert payload["coverage"][0]["status"] == "exhausted_supported_search"


def test_invalid_input_is_rejected_without_echoing_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    container = _install(monkeypatch)
    path = _private_file(tmp_path, json.dumps({"schema_version": 1, "canary": _CANARY}))
    assert app.main(["preferences-create", "--input-file", str(path)]) == 1
    capture = capsys.readouterr()
    assert capture.err == "search: invalid_input\n"
    assert _CANARY not in capture.out + capture.err
    assert container.closed == 1


def test_domain_errors_are_reported_by_class_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    container = _install(monkeypatch)

    def fail(preferences_id: str, expected_revision: int) -> None:
        raise StaleRevisionError("preferences:stale_revision")

    monkeypatch.setattr(container.service, "search_jobs", fail)
    assert app.main(["search", "--preferences-id", "p-1", "--expected-revision", "1"]) == 1
    assert capsys.readouterr().err == "search: StaleRevisionError\n"


def test_bootstrap_wires_typed_ports_and_settings(tmp_path: Path) -> None:
    class _SearchPort:
        def __init__(self) -> None:
            self.calls = 0

        async def search(self, query: SearchQuery) -> BoardSearchResult:
            self.calls += 1
            return BoardSearchResult(postings=(), coverage=())

    class _Extractor:
        async def extract(self, chunks: object) -> JobModel:
            return JobModel()

    class _ExpansionPort:
        async def propose(self, request: ExpansionRequest) -> ExpansionProposal:
            return ExpansionProposal(option_ids=())

    settings = AppSettings(app_data_root=tmp_path / "application")
    search: JobSearchPort = _SearchPort()
    extractor = _Extractor()
    expansion: JobQueryExpansionPort = _ExpansionPort()
    container = build_job_search_container(
        settings, search_port=search, extractor=extractor, expansion_port=expansion
    )
    assert container.search is search
    assert container.service.chunk_size == settings.job_preparation_chunk_size
    assert container.service.max_model_chars == settings.max_job_model_chars
    assert container.service.extractor is extractor
    assert container.service.expansion is expansion
    container.close()


def test_bootstrap_wires_real_adapters_locks_and_close(tmp_path: Path) -> None:
    class _Runner:
        def __init__(self) -> None:
            self.requests: list[LookupRequest] = []
            self.closed = 0

        def run(self, request: LookupRequest) -> LookupRows:
            self.requests.append(request)
            return LookupRows(rows=())

        def close(self) -> None:
            self.closed += 1

    class _FakeLLM:
        def __init__(self) -> None:
            self.requests: list[LLMRequest] = []

        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            self.requests.append(request)
            del schema
            return LLMResult(
                request_id=request.request_id,
                parsed=JobModelExtraction(preferred_skills=(_CANARY,)),
                model_name="fake-extract",
                usage=UsageSnapshot(calls=1, prompt_tokens=10, completion_tokens=4),
            )

    settings = AppSettings(app_data_root=tmp_path / "application")
    runner = _Runner()
    fake_llm = _FakeLLM()
    container = build_job_search_container(settings, llm_port=fake_llm, search_runner=runner)
    try:
        assert isinstance(container.repo, SQLiteJobRepository)
        assert isinstance(container.service, JobSearchService)
        assert isinstance(container.search, JobSpyAdapter)
        assert container.search._runner is runner
        assert container.search._timeout_s == settings.job_lookup_timeout_s
        assert container.search._max_bytes == settings.max_job_description_bytes
        assert isinstance(container.service.expansion, LLMJobQueryExpansion)
        assert container.service.expansion.llm is fake_llm
        assert isinstance(container.service.extractor, LLMJobModelExtractor)
        assert container.service.extractor.llm is fake_llm
        assert container.service.extractor.max_tokens == settings.job_extraction_max_tokens
        assert isinstance(container.service.lease, AsyncSearchLease)
        assert container.service.lease._lock.path == (settings.app_data_root / "jobs" / "search.lock").absolute()

        search_res = asyncio.run(
            container.search.search(
                SearchQuery(
                    query_ordinal=0,
                    title="Python Developer",
                    country_code="CA",
                    work_mode="remote",
                    providers=("indeed",),
                )
            )
        )
        assert search_res.postings == ()
        assert len(runner.requests) == 1

        description = _job().description
        assert description is not None
        assert container.service.chunk is not None
        extracted = asyncio.run(container.service.extractor.extract(container.service.chunk(description.text)))
        assert extracted.requirements == (_CANARY,)
        assert len(fake_llm.requests) == 1
    finally:
        container.close()
    assert runner.closed == 1


def test_bootstrap_default_containers_share_serialized_ollama_inference_lock(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "application")
    search_container = build_job_search_container(settings)
    try:
        intake_container = build_intake_container(settings)
        assert isinstance(search_container.service.extractor, LLMJobModelExtractor)
        assert isinstance(search_container.service.expansion, LLMJobQueryExpansion)
        assert search_container.service.extractor.llm is search_container.service.expansion.llm
        search_llm = search_container.service.extractor.llm
        assert isinstance(search_llm, SerializedLLMPort)
        assert isinstance(search_llm._inner, OllamaLLMAdapter)

        assert isinstance(intake_container.service._extractor, LLMResumeParser)
        assert isinstance(intake_container.skill_service._proposer, LLMSkillRelationProposer)
        assert intake_container.service._extractor.llm is intake_container.skill_service._proposer.llm
        intake_llm = intake_container.service._extractor.llm
        assert isinstance(intake_llm, SerializedLLMPort)
        assert isinstance(intake_llm._inner, OllamaLLMAdapter)

        expected_lock = (settings.app_data_root / "llm" / "inference.lock").absolute()
        assert search_llm._lock.path == expected_lock
        assert intake_llm._lock.path == expected_lock
    finally:
        search_container.close()


def test_help_is_available_without_configuration(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as error:
        app.build_parser().parse_args(["--help"])
    assert error.value.code == 0
    assert "resume-search" in capsys.readouterr().out


def test_starting_a_search_requires_explicit_revisions() -> None:
    parser = app.build_parser()
    with pytest.raises(SystemExit) as error:
        parser.parse_args(["search", "--preferences-id", "p-1"])
    assert error.value.code == 2
    with pytest.raises(SystemExit):
        parser.parse_args(["preferences-replace", "--preferences-id", "p-1", "--json-stdin"])


def test_results_show_identity_cache_score_eligibility_route(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """S02-04"""
    container = _install(monkeypatch)
    base = container.service.list_results("p-1")
    keyed = _job().model_copy(
        update={
            "fingerprint": JobFingerprint(
                company="careers.example.com/jobs/7?", title="apply-key", location=JobLocation(city="apply-key")
            )
        }
    )
    entry = base.ready[0].model_copy(
        update={"route": "close", "score": 59.6, "gaps": ("SQL",), "eligibility": "unknown", "cache": "hit"}
    )
    monkeypatch.setattr(
        container.service, "list_results", lambda _id: base.model_copy(update={"ready": (entry,), "prepared": (keyed,)})
    )
    assert app.main(["results", "--preferences-id", "p-1"]) == 0
    row = json.loads(capsys.readouterr().out)["ready"][0]
    assert row["identity"] == {"source": "indeed:cli-1", "apply_key": "careers.example.com/jobs/7?"}
    assert (row["cache"], row["score"], row["eligibility"], row["route"], row["gaps"]) == (
        "hit",
        59.6,
        "unknown",
        "close",
        ["SQL"],
    )


def offline_ports(*, apply_url: str = "http://127.0.0.1/apply") -> CliPorts:
    llm = ScriptedLLM()
    return CliPorts(llm={role: llm for role in ROLES}, search=FakeJobSearch(apply_url))


@pytest.fixture(autouse=True)
def _root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app"))


def _prefs_file(tmp_path: Path) -> Path:
    payload = JobPreferencesPayload(
        schema_version=1,
        targets=(SearchTarget(title="Python Developer"),),
        scopes=(SearchScope(country_code="CA", work_mode="remote"),),
    )
    path = tmp_path / "prefs.json"
    path.touch(mode=0o600)
    path.write_text(payload.model_dump_json(), encoding="utf-8")
    return path


def test_main_search_offline_writes_results(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: offline search writes ready results."""
    path = _prefs_file(tmp_path)
    db = SQLiteDatabase(tmp_path / "app" / "application.db")
    db.apply_migrations()
    seed_candidate(db)  # a confirmed synthetic candidate, as extract leaves it
    ports = offline_ports()
    assert app.main(["preferences-create", "--input-file", str(path)], ports=ports) == 0
    created = json.loads(capsys.readouterr().out)
    pid = created["preferences_id"]
    assert app.main(["search", "--preferences-id", pid, "--expected-revision", "1"], ports=ports) == 0
    capsys.readouterr()
    assert app.main(["results", "--preferences-id", pid], ports=ports) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["ready"] >= 1


def test_scripted_llm_unscripted_prompt_raises() -> None:
    """QTW-02: an unscripted prompt is a typed error."""
    request = LLMRequest(
        request_id=RequestId("r1"), prompt="x", schema_name="Nope", model_role="MODEL_EXTRACT",
        priority=LLMPriority.APPLICATION, max_tokens=10, timeout_s=1,
    )
    with pytest.raises(LLMError, match="offline:unscripted:Nope"):
        asyncio.run(ScriptedLLM().invoke(request, BaseModel))


def test_run_with_injected_ports_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: the run command has no offline mode; injected ports are refused, never mixed with live adapters."""
    assert app.main(["run"], ports=offline_ports()) == 2
    assert "run:offline_unsupported" in capsys.readouterr().err


def _resume(tmp_path: Path) -> Path:
    path = tmp_path / "resume.txt"
    path.write_text("Alex Example\nCanada\nPython developer.\n", encoding="utf-8")
    return path


def _ready(tmp_path: Path, ports: CliPorts, capsys: pytest.CaptureFixture[str]) -> None:
    """Extract with --yes, then the owner's upfront facts and confirm through the intake commands."""
    argv = ["extract", "--resume-file", str(_resume(tmp_path)), "--yes"]
    assert app.main(argv, ports=ports) == 0
    facts = tmp_path / "facts.json"
    facts.touch(mode=0o600)
    facts.write_text(json.dumps({
        "personal_info": {"first_name": "Alex", "last_name": "Example"}, "expected_revision": 1}), encoding="utf-8")
    assert app.main(["upfront", "--input-file", str(facts)]) == 0
    capsys.readouterr()
    assert app.main(["status"]) == 0
    revision = json.loads(capsys.readouterr().out)["candidate"]["revision"]
    assert app.main(["confirm", "--expected-revision", str(revision)]) == 0
    capsys.readouterr()


def _intake_status(capsys: pytest.CaptureFixture[str]) -> str:
    assert app.main(["status"]) == 0
    return str(json.loads(capsys.readouterr().out)["candidate"]["intake_status"])


def test_extract_yes_leaves_upfront_facts_unconfirmed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: --yes skips only the profile prompt; the profile is not ready until facts are confirmed."""
    argv = ["extract", "--resume-file", str(_resume(tmp_path)), "--yes"]
    assert app.main(argv, ports=offline_ports()) == 0
    assert "extract: upfront_facts_pending" in capsys.readouterr().err
    assert _intake_status(capsys) != "ready"


def test_extract_with_owner_facts_is_ready(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: ready through the normal intake path."""
    _ready(tmp_path, offline_ports(), capsys)
    assert _intake_status(capsys) == "ready"


def test_extract_prompt_no_keeps_draft(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: declining the prompt saves nothing."""
    args = app.build_parser().parse_args(["extract", "--resume-file", str(_resume(tmp_path))])
    llm = offline_ports().llm["MODEL_EXTRACT"]
    assert _job_search._extract(args, AppSettings(), llm_port=llm, confirm=lambda _: "n") == 0
    assert "extract: not_saved" in capsys.readouterr().err
    assert _intake_status(capsys) != "ready"


def test_extract_missing_file_returns_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: a missing résumé is invalid input."""
    argv = ["extract", "--resume-file", str(tmp_path / "missing.txt"), "--yes"]
    assert app.main(argv, ports=offline_ports()) == 1
    assert "extract: invalid_input" in capsys.readouterr().err


def _flow(tmp_path: Path, ports: CliPorts, capsys: pytest.CaptureFixture[str]) -> str:
    """Ready profile, document review off, one saved search, search; returns the preferences id."""
    _ready(tmp_path, ports, capsys)
    assert app.main(["document-review", "--set", "off"], ports=ports) == 0
    capsys.readouterr()
    assert app.main(["preferences-create", "--input-file", str(_prefs_file(tmp_path))], ports=ports) == 0
    pid = str(json.loads(capsys.readouterr().out)["preferences_id"])
    assert app.main(["search", "--preferences-id", pid, "--expected-revision", "1"], ports=ports) == 0
    capsys.readouterr()
    return pid


def test_tailor_offline_writes_documents(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: tailoring writes documents under the data root."""
    ports = offline_ports()
    _flow(tmp_path, ports, capsys)
    assert app.main(["tailor"], ports=ports) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("HANDOFF ")]
    assert lines
    job_id = json.loads(lines[0].removeprefix("HANDOFF "))["job_id"]
    assert any(job_id in str(f) for f in (tmp_path / "app").rglob("*") if f.is_file())  # saved under the data root


def test_tailor_preferences_errors_return_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """QTW-02: no saved search and several saved searches are distinct typed errors, both exit 1."""
    ports = offline_ports()
    assert app.main(["tailor"], ports=ports) == 1
    assert "NoPreferencesError" in capsys.readouterr().err
    _ready(tmp_path, ports, capsys)
    for _ in range(2):
        app.main(["preferences-create", "--input-file", str(_prefs_file(tmp_path))], ports=ports)
    assert app.main(["tailor"], ports=ports) == 1
    assert "AmbiguousPreferencesError" in capsys.readouterr().err


def test_run_parser_has_only_pipeline_flags(capsys: pytest.CaptureFixture[str]) -> None:
    """The run command has no hidden apply path and no flags the run pipeline ignores."""
    parser = app.build_parser()
    args = parser.parse_args(["run", "--title", "Python Developer", "--location", "CA", "--no-form"])
    assert (args.title, args.location, args.no_form) == ("Python Developer", "CA", True)
    for flag in (["--apply"], ["--ats", "greenhouse"], ["--max-postings", "2"]):
        with pytest.raises(SystemExit):
            parser.parse_args(["run", *flag])
        capsys.readouterr()


def test_ports_missing_role_is_typed_error() -> None:
    """QTW-02: a llm mapping without all three roles is a typed error, not a KeyError."""
    with pytest.raises(MissingRolesError):
        CliPorts(llm={"MODEL_EXTRACT": ScriptedLLM()})


def test_tailor_is_bounded_by_run_max_postings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QTW-02: tailor without --max-postings passes at most run_max_postings of two ready postings to deliver."""
    ports = offline_ports()
    pid = _flow(tmp_path, ports, capsys)
    monkeypatch.setenv("JOB_AGENT_RUN_MAX_POSTINGS", "1")
    real, sizes = JobSearchService.list_results, list[int]()

    def two_ready(self: JobSearchService, preferences_id: str) -> ListJobResults:
        found = real(self, preferences_id)
        return found.model_copy(update={"ready": found.ready * 2})

    async def deliver(_self: object, items: Iterable[object], *_: object) -> list[object]:
        sizes.append(len(list(items)))
        return []

    monkeypatch.setattr(JobSearchService, "list_results", two_ready)
    monkeypatch.setattr(TailoringService, "deliver", deliver)
    assert app.main(["tailor", "--preferences-id", pid], ports=ports) == 0
    assert sizes == [1]


def test_resume_file_creates_its_folder(tmp_path: Path) -> None:
    """S09-14"""
    path = Path(_job_search._resume_file(tmp_path, "job-new", "# Mina Example\nPython"))
    assert path.is_file() and path.parent.name == "job-new"


@pytest.mark.parametrize(
    ("argv", "label"),
    [
        (["bench", "--bogus"], "bench"),
        (["load", "a", "b"], "load"),
        (["traces", "1", "2"], "traces"),
        (["reset", "--bogus"], "reset"),
        (["run", "--bogus"], "run"),
        (["tailor", "--bogus"], "tailor"),
        (["extract"], "extract"),
        (["preferences-show"], "search"),
        (["status", "--bogus"], "intake"),
    ],
)
def test_argument_errors_name_the_failing_command(
    argv: list[str], label: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stop:
        app.main(argv)
    assert stop.value.code == 2 and capsys.readouterr().err.endswith(f"{label}: invalid_arguments\n")


def test_run_help_describes_what_run_does() -> None:
    help_text = next(
        action.help
        for action in app.build_parser()._subparsers._group_actions[0]._choices_actions  # type: ignore[union-attr]
        if action.dest == "run"
    )
    assert help_text is not None and "resolve" not in help_text and "tailor" in help_text
