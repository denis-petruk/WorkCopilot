"""Offline verification of the job-search CLI surface and composition root."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from job_automation import job_search_cli
from job_automation.bootstrap import build_intake_container, build_job_search_container
from job_automation.config import AppSettings
from job_automation.infrastructure.jobspy_adapter import JobSpyAdapter, LookupRequest, LookupRows
from job_automation.infrastructure.llm.job_inference import (
    JobRequirementsDTO,
    LLMJobQueryExpansion,
    LLMJobRequirementsExtractor,
)
from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
from job_automation.infrastructure.llm.resume_parser import LLMResumeParser
from job_automation.infrastructure.llm.skill_relation_proposer import LLMSkillRelationProposer
from job_automation.infrastructure.local_lock import AsyncSearchLease, SerializedLLMPort
from job_automation.infrastructure.storage.job_repo import SQLiteJobRepository
from job_automation.jobs.contracts import (
    BoardSearchResult,
    ExpansionProposal,
    ExpansionRequest,
    JobExtractionInput,
    JobExtractionPort,
    JobQueryExpansionPort,
    JobSearchPort,
    JobSearchResultEntry,
    ListJobResults,
    LookupCoverage,
    RunJobSearch,
    SearchQuery,
)
from job_automation.jobs.models import (
    Job,
    JobAlias,
    JobDescription,
    JobFingerprint,
    JobLocation,
    JobPostingFacts,
    JobPreferences,
    JobPreferencesPayload,
    JobRequirements,
    JobSourceKey,
    SearchScope,
    SearchTarget,
)
from job_automation.jobs.service import JobSearchService
from job_automation.shared.errors import StaleRevisionError
from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot

_CANARY = "SYNTHETIC-DESCRIPTION-CANARY"


@pytest.fixture(autouse=True)
def _isolated_app_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JOB_AGENT_APP_DATA_ROOT", str(tmp_path / "app-root"))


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
        job_search_cli, "build_job_search_container", lambda settings: container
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
        job_search_cli.main(["preferences-show", "--preferences-id", canary, "--unknown"])
    assert error.value.code == 2
    capture = capsys.readouterr()
    assert canary not in capture.out + capture.err


def test_preferences_create_replace_show_and_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    container = _install(monkeypatch)
    path = _private_file(tmp_path, _payload().model_dump_json())
    assert job_search_cli.main(["preferences-create", "--input-file", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"preferences_id": "p-1", "revision": 1}

    assert (
        job_search_cli.main(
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

    assert job_search_cli.main(["preferences-show", "--preferences-id", "p-1"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["payload"]["targets"][0]["title"] == "Python Developer"

    assert job_search_cli.main(["preferences-list"]) == 0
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
        job_search_cli.main(["search", "--preferences-id", "p-1", "--expected-revision", "1"]) == 0
    )
    outcome = json.loads(capsys.readouterr().out)
    assert outcome["status"] == "complete" and outcome["ready_count"] == 1
    assert container.service.search_calls == 1

    assert (
        job_search_cli.main(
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
    assert job_search_cli.main(["results", "--preferences-id", "p-1"]) == 0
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
    assert job_search_cli.main(["preferences-create", "--input-file", str(path)]) == 1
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
    assert job_search_cli.main(["search", "--preferences-id", "p-1", "--expected-revision", "1"]) == 1
    assert capsys.readouterr().err == "search: StaleRevisionError\n"


def test_bootstrap_wires_typed_ports_and_settings(tmp_path: Path) -> None:
    class _SearchPort:
        def __init__(self) -> None:
            self.calls = 0

        async def search(self, query: SearchQuery) -> BoardSearchResult:
            self.calls += 1
            return BoardSearchResult(postings=(), coverage=())

    class _ExtractionPort:
        prompt_version = "synthetic"
        model_contract = "synthetic"

        async def extract(self, request: JobExtractionInput) -> JobRequirements:
            return JobRequirements(
                schema_version=1, coverage="none_stated", administrative=(), professional=(), experience=()
            )

    class _ExpansionPort:
        async def propose(self, request: ExpansionRequest) -> ExpansionProposal:
            return ExpansionProposal(option_ids=())

    settings = AppSettings(app_data_root=tmp_path / "application")
    search: JobSearchPort = _SearchPort()
    extraction: JobExtractionPort = _ExtractionPort()
    expansion: JobQueryExpansionPort = _ExpansionPort()
    container = build_job_search_container(
        settings, search_port=search, extraction_port=extraction, expansion_port=expansion
    )
    assert container.search is search
    assert container.service.chunk_size == settings.job_preparation_chunk_size
    assert container.service.max_model_chars == settings.max_job_model_chars
    assert container.service.extraction is extraction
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
                parsed=JobRequirementsDTO(
                    schema_version=1,
                    coverage="none_stated",
                    administrative=[],
                    professional=[],
                    experience=[],
                ),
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
        assert isinstance(container.service.extraction, LLMJobRequirementsExtractor)
        assert container.service.extraction.llm is fake_llm
        assert container.service.extraction.max_chars == settings.max_job_model_chars
        assert container.service.extraction.max_tokens == settings.job_extraction_max_tokens
        assert container.service.extraction.temperature == settings.ollama_temperature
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
        extracted = asyncio.run(
            container.service.extraction.extract(
                JobExtractionInput(job_id="job-cli", job_revision=2, description=description)
            )
        )
        assert extracted.coverage == "none_stated"
        assert len(fake_llm.requests) == 1
    finally:
        container.close()
    assert runner.closed == 1


def test_bootstrap_default_containers_share_serialized_ollama_inference_lock(tmp_path: Path) -> None:
    settings = AppSettings(app_data_root=tmp_path / "application")
    search_container = build_job_search_container(settings)
    try:
        intake_container = build_intake_container(settings)
        assert isinstance(search_container.service.extraction, LLMJobRequirementsExtractor)
        assert isinstance(search_container.service.expansion, LLMJobQueryExpansion)
        assert search_container.service.extraction.llm is search_container.service.expansion.llm
        search_llm = search_container.service.extraction.llm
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
        job_search_cli.build_parser().parse_args(["--help"])
    assert error.value.code == 0
    assert "resume-search" in capsys.readouterr().out


def test_starting_a_search_requires_explicit_revisions() -> None:
    parser = job_search_cli.build_parser()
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
    assert job_search_cli.main(["results", "--preferences-id", "p-1"]) == 0
    row = json.loads(capsys.readouterr().out)["ready"][0]
    assert row["identity"] == {"source": "indeed:cli-1", "apply_key": "careers.example.com/jobs/7?"}
    assert (row["cache"], row["score"], row["eligibility"], row["route"], row["gaps"]) == (
        "hit",
        59.6,
        "unknown",
        "close",
        ["SQL"],
    )


# --- Stage 07 run driver -------------------------------------------------------------------------------------------

_PY = {"importance": "required", "operator": "all_of", "evidence": {"quote": "Required: Python."},
       "terms": [{"kind": "skill", "name": "Python", "minimum_years": None,
                  "evidence": {"quote": "Required: Python."}}]}  # fmt: skip
_FORM = ('<form data-final><label for="fn">First name</label><input id="fn" type="text" required>'
         '<label for="em">Email</label><input id="em" type="text" required>'
         '<label for="why">Why us?</label><textarea id="why" required></textarea></form>')  # fmt: skip


def _requirements(*administrative: dict[str, object]) -> dict[str, object]:
    return {"schema_version": 1, "coverage": "requirements_found", "administrative": list(administrative),
            "professional": [_PY], "experience": []}  # fmt: skip


_DRAFT = {"resume": {"summary": "Backend developer.", "positions": []}, "letter": "I build Python services."}


def _posting(pid: str, host: str = "boards.greenhouse.io") -> dict[str, object]:
    return {"id": pid, "title": "Senior Python Developer", "company": "Example Corp",
            "description": "Required: Python.", "apply_url": f"https://{host}/example/jobs/{pid}?gh_jid={pid}",
            "pages": [_FORM]}  # fmt: skip


def _case(*postings: dict[str, object], args: tuple[str, ...] = (), **extra: object) -> dict[str, object]:
    return {"args": ["--title", "Python Developer", "--location", "CA", *args], "postings": list(postings),
            "responses": {"MODEL_EXTRACT": [_requirements()], "MODEL_WRITER": [_DRAFT],
                          "MODEL_FORM": [{"answers": [{"id": "why", "value": "Your product."}]}]},
            "inputs": ["a", "y"] * len(postings), **extra}  # fmt: skip


def test_run_eligible_stops_at_final_review_with_calls(tmp_path: Path) -> None:
    """S07-01: one fresh eligible posting goes to final review; the report shows its calls by role."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    report, prompts = drive(_case(_posting("g1")), tmp_path)
    [posting] = report["postings"]
    assert posting["outcome"] == "applied" and posting["score"] == 100.0
    assert posting["calls"] == {"extraction": 1, "repair": 0, "tailoring": 1, "form": 1}
    assert any(p.startswith("[y]es submit") for p in prompts)
    assert report["calls"]["total"] == 3


def test_run_max_postings_two_then_report(tmp_path: Path) -> None:
    """S07-06: --max-postings 2 handles exactly two postings, then resolution and the report."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    case = _case(_posting("m1"), _posting("m2"), _posting("m3"), args=("--max-postings", "2"))
    report, _ = drive(case, tmp_path)
    assert [p["outcome"] for p in report["postings"]] == ["applied", "applied"]
    assert report["calls"]["extraction"] == 2 and "recommendations" in report


def test_run_ats_filter_skips_with_reason(tmp_path: Path) -> None:
    """S07-01: --ats keeps account-free hosts; others are skipped with ats_filtered and cost no drafting call."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    case = _case(_posting("w1", "example.wd5.myworkdayjobs.com"), args=("--ats", "greenhouse,lever,ashby"))
    case["inputs"] = []
    report, _ = drive(case, tmp_path)
    assert [(p["outcome"], p["calls"]["tailoring"]) for p in report["postings"]] == [("ats_filtered", 0)]


def test_run_setup_asks_once_per_country_then_none(tmp_path: Path) -> None:
    """S07-03: no saved facts: two questions per covered country, Canada defaults on Enter; a second run asks none."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    case = _case(args=("--location", "Toronto, Ontario, CA"), work_authorizations=[], inputs=["", ""])
    _, first = drive(case, tmp_path)
    _, second = drive({**case, "inputs": []}, tmp_path)
    assert len([p for p in first if "Canada" in p]) == 2 and not [p for p in second if "Canada" in p]
    profile = json.loads((tmp_path / "profile.json").read_text(encoding="utf-8"))
    assert profile["work_authorizations"][0] | {"confirmed_at": None} == {
        "country_code": "CA", "authorized": True, "requires_sponsorship": False, "confirmed_at": None
    }


def test_run_report_lists_error_field_and_reason(tmp_path: Path) -> None:
    """S07-04: a resolver ERROR on a required field skips the posting; the report keeps label and reason."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    case = _case(_posting("e1"))
    case["responses"]["MODEL_FORM"] = [{"answers": [{"id": "why", "error": "No fact says why."}]}]  # type: ignore[index]
    case["inputs"] = ["a"]
    report, _ = drive(case, tmp_path)
    assert [(p["outcome"], p["reasons"]) for p in report["postings"]] == [
        ("skipped", ["ERROR:Why us?:No fact says why."])
    ]


def test_run_unknown_eligibility_parks_then_resumes_with_original_score(tmp_path: Path) -> None:
    """S07-02: score >= 60 with unknown foreign eligibility parks, is asked in resolution, then resumes as scored."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    us: dict[str, object] = {"kind": "work_authorization", "value": "authorized to work in the United States",
                             "country_code": "US", "importance": "required",
                             "evidence": {"quote": "Authorized to work in the United States."}}  # fmt: skip
    posting = {**_posting("u1"), "description": "Required: Python. Authorized to work in the United States."}
    case = _case(posting, inputs=["y", "n", "a", "y"])
    case["responses"]["MODEL_EXTRACT"] = [_requirements(us)]  # type: ignore[index]
    report, prompts = drive(case, tmp_path)
    assert [p for p in prompts if "United States" in p] == [
        "[profile] Authorized to work in United States? ",
        "[profile] Will you require visa sponsorship to work in United States? ",
    ]
    [posting] = report["postings"]
    assert (posting["outcome"], posting["score"]) == ("applied", 100.0)


def test_run_setup_reasks_until_yes_or_no(tmp_path: Path) -> None:
    """S07-03: setup takes only y/n; other text is asked again, and Enter has no default outside Canada."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    case = _case(args=("--location", "US"), work_authorizations=[], inputs=["maybe", "", "y", "", "n"])
    _, prompts = drive(case, tmp_path)
    assert len([p for p in prompts if "United States" in p]) == 5
    profile = json.loads((tmp_path / "profile.json").read_text(encoding="utf-8"))
    assert profile["work_authorizations"][0] | {"confirmed_at": None} == {
        "country_code": "US", "authorized": True, "requires_sponsorship": False, "confirmed_at": None
    }


def test_run_form_park_finished_in_resolution_is_not_run_again(tmp_path: Path) -> None:
    """S07-01: a form park that resolution submits keeps one draft and one final review; the report says applied."""
    from job_automation.run_benchmark import drive  # noqa: PLC0415

    case = _case(_posting("p1"), inputs=["a", "all", "Your product.", "y"])
    case["responses"]["MODEL_FORM"] = [{"answers": []}]  # type: ignore[index]
    report, prompts = drive(case, tmp_path)
    [posting] = report["postings"]
    assert (posting["outcome"], posting["calls"]["tailoring"]) == ("applied", 1)
    assert len([p for p in prompts if p.startswith("[y]es submit")]) == 1
    assert report["resolution_applied"] == [posting["job_id"]]
