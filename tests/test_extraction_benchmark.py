"""Offline synthetic tests for Stage 01 extraction benchmark and factual scorer."""

from __future__ import annotations

import hashlib
import importlib.resources
from decimal import Decimal

import pytest

from job_automation.candidate.intake_contracts import (
    ExtractedCredential,
    ExtractedEducation,
    ExtractedExperience,
    ExtractedResume,
)
from job_automation.extraction_benchmark_facts import (
    SCORER_VERSION,
    BenchmarkCaseBundle,
    BenchmarkCaseRecord,
    score_job_requirements_extraction,
    score_resume_extraction,
)
from job_automation.jobs.models import (
    AdministrativeRequirement,
    ExperienceRequirement,
    JobEvidence,
    JobRequirements,
    ProfessionalGroup,
    ProfessionalTerm,
)


def _load_bundle(filename: str) -> BenchmarkCaseBundle:
    raw = (
        importlib.resources.files("job_automation")
        .joinpath("benchmark_cases", filename)
        .read_text(encoding="utf-8")
    )
    return BenchmarkCaseBundle.model_validate_json(raw)


def test_packaged_benchmark_bundles_load_and_validate_via_importlib_resources() -> None:
    tuning = _load_bundle("tuning-v1.json")
    held_out = _load_bundle("held-out-v1.json")

    assert tuning.split == "tuning"
    assert tuning.dataset_revision == "tuning-v1"
    assert held_out.split == "held_out"
    assert held_out.dataset_revision == "held-out-v1"

    tuning_ids = {case.case_id for case in tuning.cases}
    held_out_ids = {case.case_id for case in held_out.cases}
    assert tuning_ids.isdisjoint(held_out_ids)
    assert {"ho-resume-01", "ho-resume-02", "ho-job-01", "ho-job-02"}.issubset(held_out_ids)

    for bundle in (tuning, held_out):
        for case in bundle.cases:
            expected_digest = hashlib.sha256(case.source_text.encode("utf-8")).hexdigest()
            assert case.source_sha256 == expected_digest
            assert any(claim.evaluator_note for claim in case.reference_claims)


def test_factual_scorer_accepts_authorized_resume_paraphrase() -> None:
    held_out = _load_bundle("held-out-v1.json")
    case = next(c for c in held_out.cases if c.case_id == "ho-resume-01")

    resume = ExtractedResume(
        first_name="Jordan",
        last_name="Ellis",
        experience=[
            ExtractedExperience(
                company="Northwind Cloud",
                title="SRE",
                start_date="2021-03",
                end_date="2024-03",
                highlights=["ran the monitoring service for 3 years"],
            ),
            ExtractedExperience(
                company="Cedar Valley Labs",
                title="Systems Developer",
            ),
        ],
        education=[
            ExtractedEducation(
                institution="Carleton University",
                credential="BSc",
                program="Computer Science",
            )
        ],
        credentials=[ExtractedCredential(name="CKA")],
    )

    summary = score_resume_extraction(case, resume)
    assert summary.scorer_version == SCORER_VERSION
    assert summary.status == "scored"
    assert summary.accuracy == pytest.approx(1.0)
    assert summary.matched_count == len(case.reference_claims)
    assert summary.findings == ()


def test_factual_scorer_flags_invented_employer_missing_credential_and_years_change() -> None:
    held_out = _load_bundle("held-out-v1.json")
    case = next(c for c in held_out.cases if c.case_id == "ho-resume-01")

    resume = ExtractedResume(
        first_name="Jordan",
        last_name="Ellis",
        experience=[
            ExtractedExperience(
                company="Northwind Cloud",
                title="Site Reliability Engineer",
                start_date="2021-03",
                end_date="2024-03",
                highlights=["operated the monitoring service for 5 years"],
            ),
            ExtractedExperience(
                company="Cedar Valley Labs",
                title="Systems Developer",
            ),
            ExtractedExperience(
                company="Phantom Cloud Inc",
                title="Principal Architect",
            ),
        ],
        education=[
            ExtractedEducation(
                institution="Carleton University",
                credential="BSc",
                program="Computer Science",
            )
        ],
        credentials=[],
    )

    summary = score_resume_extraction(case, resume)
    assert summary.status == "scored"
    assert summary.invented_count == 1
    assert summary.missing_count == 1
    assert summary.changed_count == 1
    assert summary.misclassified_count == 0
    assert summary.needs_review_count == 0
    assert summary.accuracy == pytest.approx(summary.matched_count / (summary.matched_count + 3))
    kinds = {f.finding_kind for f in summary.findings}
    assert kinds == {"invented", "missing", "changed"}


def test_factual_scorer_handles_job_priority_grouping_and_unknown_values() -> None:
    held_out = _load_bundle("held-out-v1.json")
    case = next(c for c in held_out.cases if c.case_id == "ho-job-01")

    quote = "Candidates must be authorized to work in Canada."
    reqs = JobRequirements(
        schema_version=1,
        coverage="requirements_found",
        administrative=(
            AdministrativeRequirement(
                kind="work_authorization",
                value="authorized to work in Canada",
                country_code="CA",
                importance="required",
                evidence=JobEvidence(quote=quote),
            ),
            AdministrativeRequirement(
                kind="degree",
                value="Master of Science",
                country_code=None,
                importance="required",
                evidence=JobEvidence(quote=quote),
            ),
        ),
        professional=(
            ProfessionalGroup(
                importance="required",
                operator="all_of",
                terms=(
                    ProfessionalTerm(
                        kind="skill",
                        name="Python",
                        minimum_years=Decimal("3"),
                        evidence=JobEvidence(quote=quote),
                    ),
                    ProfessionalTerm(
                        kind="skill",
                        name="Python",
                        minimum_years=Decimal("3"),
                        evidence=JobEvidence(quote=quote),
                    ),
                    ProfessionalTerm(
                        kind="skill",
                        name="PostgreSQL",
                        minimum_years=Decimal("3"),
                        evidence=JobEvidence(quote=quote),
                    ),
                ),
                evidence=JobEvidence(quote=quote),
            ),
            ProfessionalGroup(
                importance="preferred",
                operator="all_of",  # Wrong: source says FastAPI or Docker (any_of)
                terms=(
                    ProfessionalTerm(
                        kind="skill",
                        name="FastAPI",
                        minimum_years=None,
                        evidence=JobEvidence(quote=quote),
                    ),
                    ProfessionalTerm(
                        kind="skill",
                        name="Docker",
                        minimum_years=None,
                        evidence=JobEvidence(quote=quote),
                    ),
                ),
                evidence=JobEvidence(quote=quote),
            ),
            ProfessionalGroup(
                importance="required",  # Wrong: unstated priority must be preferred (AC18)
                operator="all_of",
                terms=(
                    ProfessionalTerm(
                        kind="skill",
                        name="OpenTelemetry",
                        minimum_years=None,
                        evidence=JobEvidence(quote=quote),
                    ),
                ),
                evidence=JobEvidence(quote=quote),
            ),
        ),
        experience=(
            ExperienceRequirement(
                kind="role",
                subject="backend engineering",
                minimum_years=Decimal("3"),
                importance="required",
                evidence=JobEvidence(quote=quote),
            ),
        ),
    )

    summary = score_job_requirements_extraction(case, reqs)
    assert summary.status == "scored"
    assert summary.matched_count == 3  # work_auth + python/postgres (deduped) + backend engineering
    assert summary.misclassified_count == 2  # any_of->all_of and unstated-priority->required
    assert summary.invented_count == 1  # guessed degree
    assert summary.missing_count == 0
    assert summary.changed_count == 0
    assert summary.accuracy == pytest.approx(3 / 6)


def test_factual_scorer_marks_unrecognized_free_text_as_needs_review() -> None:
    held_out = _load_bundle("held-out-v1.json")
    case = next(c for c in held_out.cases if c.case_id == "ho-resume-01")

    resume = ExtractedResume(
        experience=[
            ExtractedExperience(
                company="Northwind Cloud",
                title="Site Reliability Engineer",
                start_date="2021-03",
                end_date="2024-03",
                highlights=[
                    "operated the monitoring service for 3 years",
                    "mentored three junior engineers on incident response",
                ],
            ),
            ExtractedExperience(
                company="Cedar Valley Labs",
                title="Systems Developer",
            ),
        ],
        education=[
            ExtractedEducation(
                institution="Carleton University",
                credential="BSc",
                program="Computer Science",
            )
        ],
        credentials=[ExtractedCredential(name="Certified Kubernetes Administrator")],
    )

    summary = score_resume_extraction(case, resume)
    assert summary.status == "provisional_needs_review"
    assert summary.needs_review_count == 1
    assert any(f.finding_kind == "needs_review" for f in summary.findings)


def test_factual_scorer_handles_empty_truth_and_output_without_zero_division() -> None:
    source = "No explicit requirements listed."
    empty_case = BenchmarkCaseRecord(
        case_id="empty-01",
        kind="job_requirements",
        case_revision=1,
        source_text=source,
        source_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
        reference_claims=(),
    )
    empty_reqs = JobRequirements(
        schema_version=1,
        coverage="none_stated",
        administrative=(),
        professional=(),
        experience=(),
    )

    exact_empty = score_job_requirements_extraction(empty_case, empty_reqs)
    assert exact_empty.status == "exact_empty_match"
    assert exact_empty.accuracy is None

    unavailable = score_job_requirements_extraction(empty_case, None)
    assert unavailable.status == "unavailable"
    assert unavailable.accuracy is None


# ---------------------------------------------------------------------------
# Step 02: Adaptive Reasoning, CountingLLMPort, Sequential Runner & Bootstrap
# ---------------------------------------------------------------------------


def _make_resume_extraction_payload() -> dict[str, object]:
    from job_automation.infrastructure.llm.resume_parser import ResumeExtraction

    payload: dict[str, object] = {field: None for field in ResumeExtraction.model_fields}
    payload.update(
        {
            "complete": True,
            "first_name": "Jordan",
            "last_name": "Ellis",
            "experience": [
                {
                    "company": "Northwind Cloud",
                    "title": "Site Reliability Engineer",
                    "start_date": "2021-03",
                    "end_date": "2024-03",
                    "highlights": ["operated the monitoring service for 3 years"],
                },
                {
                    "company": "Cedar Valley Labs",
                    "title": "Systems Developer",
                },
            ],
            "education": [
                {
                    "institution": "Carleton University",
                    "credential": "BSc",
                    "program": "Computer Science",
                }
            ],
            "credentials": [{"name": "Certified Kubernetes Administrator"}],
            "skills": [],
            "projects": [],
            "languages": [],
            "interests": [],
            "links": [],
        }
    )
    return payload


def _make_valid_job_dto() -> object:
    from job_automation.infrastructure.llm.job_inference import (
        AdministrativeRequirementDTO,
        ExperienceRequirementDTO,
        JobEvidenceDTO,
        JobRequirementsDTO,
        ProfessionalGroupDTO,
        ProfessionalTermDTO,
    )

    return JobRequirementsDTO(
        schema_version=1,
        coverage="requirements_found",
        administrative=[
            AdministrativeRequirementDTO(
                kind="work_authorization",
                value="authorized to work in Canada",
                country_code="CA",
                importance="required",
                evidence=JobEvidenceDTO(quote="Candidates must be authorized to work in Canada."),
            )
        ],
        professional=[
            ProfessionalGroupDTO(
                importance="required",
                operator="all_of",
                terms=[
                    ProfessionalTermDTO(
                        kind="skill",
                        name="Python",
                        minimum_years=3.0,
                        evidence=JobEvidenceDTO(
                            quote="Required: 3 years of experience with Python and PostgreSQL."
                        ),
                    ),
                    ProfessionalTermDTO(
                        kind="skill",
                        name="PostgreSQL",
                        minimum_years=3.0,
                        evidence=JobEvidenceDTO(
                            quote="Required: 3 years of experience with Python and PostgreSQL."
                        ),
                    ),
                ],
                evidence=JobEvidenceDTO(
                    quote="Required: 3 years of experience with Python and PostgreSQL."
                ),
            ),
            ProfessionalGroupDTO(
                importance="preferred",
                operator="any_of",
                terms=[
                    ProfessionalTermDTO(
                        kind="skill",
                        name="FastAPI",
                        minimum_years=None,
                        evidence=JobEvidenceDTO(
                            quote="Experience with FastAPI or Docker is a plus."
                        ),
                    ),
                    ProfessionalTermDTO(
                        kind="skill",
                        name="Docker",
                        minimum_years=None,
                        evidence=JobEvidenceDTO(
                            quote="Experience with FastAPI or Docker is a plus."
                        ),
                    ),
                ],
                evidence=JobEvidenceDTO(quote="Experience with FastAPI or Docker is a plus."),
            ),
            ProfessionalGroupDTO(
                importance="preferred",
                operator="all_of",
                terms=[
                    ProfessionalTermDTO(
                        kind="skill",
                        name="OpenTelemetry",
                        minimum_years=None,
                        evidence=JobEvidenceDTO(quote="Familiarity with OpenTelemetry tracing."),
                    )
                ],
                evidence=JobEvidenceDTO(quote="Familiarity with OpenTelemetry tracing."),
            ),
        ],
        experience=[
            ExperienceRequirementDTO(
                kind="role",
                subject="backend engineering",
                minimum_years=3.0,
                importance="required",
                evidence=JobEvidenceDTO(
                    quote="Minimum 3 years of backend engineering experience."
                ),
            )
        ],
    )


def test_ollama_adapter_propagates_adaptive_reasoning_setting_and_cache_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    from job_automation.config import AppSettings
    from job_automation.infrastructure.llm import ollama as ollama_mod
    from job_automation.infrastructure.llm.ollama import OllamaLLMAdapter
    from job_automation.shared.ids import RequestId
    from job_automation.shared.llm import LLMPriority, LLMRequest

    default_settings = AppSettings()
    assert default_settings.ollama_reasoning is False

    captured_kwargs: list[dict[str, Any]] = []

    class _FakeChatOllama:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.append(kwargs)

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> object:
            return object()

    monkeypatch.setattr(ollama_mod, "ChatOllama", _FakeChatOllama)

    req = LLMRequest(
        request_id=RequestId("req-reasoning-check"),
        prompt="hello",
        schema_name="BenchmarkCaseRecord",
        model_role="MODEL_EXTRACT",
        priority=LLMPriority.APPLICATION,
        max_tokens=256,
        timeout_s=30.0,
    )

    adapter_off = OllamaLLMAdapter(AppSettings(ollama_reasoning=False), "MODEL_EXTRACT")
    adapter_off._build_runnable("qwen3.5:9b", BenchmarkCaseRecord, req)
    assert captured_kwargs[-1]["reasoning"] is False
    assert next(iter(adapter_off._runnable_cache))[-1] is False

    adapter_on = OllamaLLMAdapter(AppSettings(ollama_reasoning=True), "MODEL_EXTRACT")
    adapter_on._build_runnable("qwen3.5:9b", BenchmarkCaseRecord, req)
    assert captured_kwargs[-1]["reasoning"] is True
    assert next(iter(adapter_on._runnable_cache))[-1] is True


def test_benchmark_ollama_transport_disables_proxy_and_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    from job_automation import bootstrap
    from job_automation.config import AppSettings
    from job_automation.infrastructure.llm import ollama as ollama_mod
    from job_automation.shared.ids import RequestId
    from job_automation.shared.llm import LLMPriority, LLMRequest

    captured: list[dict[str, Any]] = []

    class FakeChat:
        def __init__(self, **kwargs: Any) -> None:
            captured.append(kwargs)

        def with_structured_output(self, *_args: Any, **_kwargs: Any) -> object:
            return object()

    monkeypatch.setattr(ollama_mod, "ChatOllama", FakeChat)
    settings = AppSettings()
    request = LLMRequest(
        request_id=RequestId("req-local-only"), prompt="synthetic", schema_name="BenchmarkCaseRecord",
        model_role="MODEL_EXTRACT", priority=LLMPriority.APPLICATION, max_tokens=256, timeout_s=30.0,
    )
    benchmark = bootstrap.build_extraction_benchmark_executors(settings)
    adapter = benchmark.observer._inner
    assert isinstance(adapter, ollama_mod.OllamaLLMAdapter)
    adapter._build_runnable("synthetic", BenchmarkCaseRecord, request)
    assert captured[-1]["client_kwargs"] == {
        "timeout": 30.0, "follow_redirects": False, "trust_env": False,
        "headers": {"Authorization": "benchmark-local"},
    }
    import asyncio

    import httpx
    sync_request = httpx.Request("POST", "http://localhost", headers={"Authorization": "benchmark-local"})
    captured[-1]["sync_client_kwargs"]["event_hooks"]["request"][0](sync_request)
    assert "authorization" not in sync_request.headers
    async_request = httpx.Request("POST", "http://localhost", headers={"Authorization": "benchmark-local"})
    asyncio.run(captured[-1]["async_client_kwargs"]["event_hooks"]["request"][0](async_request))
    assert "authorization" not in async_request.headers
    ordinary = ollama_mod.OllamaLLMAdapter(settings, "MODEL_EXTRACT")
    ordinary._build_runnable("synthetic", BenchmarkCaseRecord, request)
    assert captured[-1]["client_kwargs"] == {"timeout": 30.0}


def test_ollama_sdk_does_not_insert_synthetic_ambient_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_ollama import ChatOllama

    monkeypatch.setenv("OLLAMA_API_KEY", "synthetic-secret-marker")
    chat = ChatOllama(
        model="synthetic", base_url="http://localhost:11434",
        client_kwargs={"headers": {"Authorization": "benchmark-local"}, "trust_env": False},
    )
    assert chat._client._client.headers["authorization"] == "benchmark-local"
    assert chat._async_client._client.headers["authorization"] == "benchmark-local"


def test_held_out_loader_rejects_tuning_split_and_digest_mismatch() -> None:
    from pydantic import ValidationError

    from job_automation.extraction_benchmark import BenchmarkSetupError, load_packaged_bundle

    loaded = load_packaged_bundle("held-out-v1", required_split="held_out")
    assert loaded.bundle.split == "held_out"
    assert len(loaded.bundle_sha256) == 64

    with pytest.raises(BenchmarkSetupError):
        load_packaged_bundle("tuning-v1", required_split="held_out")

    with pytest.raises(BenchmarkSetupError):
        load_packaged_bundle("../held-out-v1", required_split="held_out")

    with pytest.raises(ValidationError):
        BenchmarkCaseRecord(
            case_id="bad-digest",
            kind="resume",
            case_revision=1,
            source_text="Synthetic text",
            source_sha256="0" * 64,
            reference_claims=(),
        )


def test_runner_records_first_and_final_accuracy_versions_budgets_calls_and_runtime(
    tmp_path: object,
) -> None:
    import asyncio
    from pathlib import Path

    from pydantic import BaseModel

    from job_automation.bootstrap import build_extraction_benchmark_executors
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark import (
        BATCH_MODE_SINGLE_CALL,
        load_packaged_bundle,
        run_case_for_arm,
    )
    from job_automation.infrastructure.llm.job_inference import (
        JOB_REQUIREMENTS_VERSION,
        JobRequirementsDTO,
    )
    from job_automation.infrastructure.llm.resume_parser import (
        RESUME_EXTRACTION_VERSION,
        ResumeExtraction,
    )
    from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot

    assert isinstance(tmp_path, Path)

    class _FakeLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            if schema is ResumeExtraction:
                parsed: BaseModel = ResumeExtraction.model_validate(_make_resume_extraction_payload())
            else:
                assert schema is JobRequirementsDTO
                parsed = _make_valid_job_dto()  # type: ignore[assignment]
            return LLMResult(
                request_id=request.request_id,
                parsed=parsed,
                model_name="qwen3.5:9b",
                usage=UsageSnapshot(
                    calls=1,
                    prompt_tokens=120,
                    completion_tokens=45,
                    cached_prompt_tokens=80,
                    cached_tokens_available=True,
                ),
            )

    bundle = load_packaged_bundle("held-out-v1").bundle
    resume_case = next(c for c in bundle.cases if c.case_id == "ho-resume-01")
    job_case = next(c for c in bundle.cases if c.case_id == "ho-job-01")
    settings = AppSettings(app_data_root=tmp_path / "data", model_extract="qwen3.5:9b")

    res_exec = build_extraction_benchmark_executors(settings, llm_port=_FakeLLM())
    res_m = asyncio.run(
        run_case_for_arm(
            resume_case,
            arm_id="arm_1",
            resume_parser=res_exec.resume_parser,
            job_extractor=res_exec.job_extractor,
            observer=res_exec.observer,
            trace_event_count=len(res_exec.trace_events),
        )
    )
    assert res_m.prompt_version == RESUME_EXTRACTION_VERSION
    assert res_m.cache_status == "fresh_inference"
    assert res_m.batch_mode == BATCH_MODE_SINGLE_CALL
    assert res_m.retry_strategy == "full_retry_delivered"
    assert res_m.dispatched_calls == 1
    assert res_m.total_elapsed_ms >= 0.0
    assert res_m.attempts[0].output_budget > 0
    assert res_m.attempts[0].cached_prompt_tokens == 80
    assert res_m.first_response.status == "scored"
    assert res_m.first_response.score.accuracy == pytest.approx(1.0)
    assert res_m.final_result.status == "scored"
    assert res_m.final_result.score.accuracy == pytest.approx(1.0)

    job_exec = build_extraction_benchmark_executors(settings, llm_port=_FakeLLM())
    job_m = asyncio.run(
        run_case_for_arm(
            job_case,
            arm_id="arm_1",
            resume_parser=job_exec.resume_parser,
            job_extractor=job_exec.job_extractor,
            observer=job_exec.observer,
            trace_event_count=len(job_exec.trace_events),
        )
    )
    assert job_m.prompt_version == JOB_REQUIREMENTS_VERSION
    assert job_m.retry_strategy == "single_attempt_delivered"
    assert job_m.dispatched_calls == 1
    assert job_m.attempts[0].output_budget > 0
    assert job_m.first_response.score.accuracy == pytest.approx(1.0)
    assert job_m.final_result.score.accuracy == pytest.approx(1.0)


def test_call_counting_pre_inference_retry_and_single_attempt(tmp_path: object) -> None:
    import asyncio
    from pathlib import Path

    from pydantic import BaseModel

    from job_automation.bootstrap import build_extraction_benchmark_executors
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark import load_packaged_bundle, run_case_for_arm
    from job_automation.infrastructure.llm.job_inference import (
        AdministrativeRequirementDTO,
        JobEvidenceDTO,
        JobRequirementsDTO,
    )
    from job_automation.infrastructure.llm.resume_parser import ResumeExtraction
    from job_automation.infrastructure.local_lock import AdvisoryLock
    from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot

    assert isinstance(tmp_path, Path)
    bundle = load_packaged_bundle("held-out-v1").bundle
    resume_case = next(c for c in bundle.cases if c.case_id == "ho-resume-01")
    job_case = next(c for c in bundle.cases if c.case_id == "ho-job-01")

    class _NeverCalledLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            raise AssertionError("model should not be invoked")

    # 1. Pre-inference rejection -> 0 calls
    small_settings = AppSettings(
        app_data_root=tmp_path / "data_small",
        max_extract_chars=10,
    )
    pre_exec = build_extraction_benchmark_executors(small_settings, llm_port=_NeverCalledLLM())
    pre_m = asyncio.run(
        run_case_for_arm(
            resume_case,
            arm_id="arm_1",
            resume_parser=pre_exec.resume_parser,
            job_extractor=pre_exec.job_extractor,
            observer=pre_exec.observer,
        )
    )
    assert pre_m.dispatched_calls == 0
    assert pre_m.first_response.status == "not_invoked"
    assert pre_m.final_result.status == "failed_pre_inference"

    # 2. Lock timeout before dispatch -> 0 calls
    lock_path = tmp_path / "data_lock" / "llm" / "inference.lock"
    busy_lock = AdvisoryLock(lock_path)
    lease = busy_lock.try_acquire()
    assert lease is not None
    try:
        lock_settings = AppSettings(
            app_data_root=tmp_path / "data_lock",
            llm_timeout_s=0.05,
            max_extract_retries=0,
        )
        lock_exec = build_extraction_benchmark_executors(
            lock_settings,
            llm_port=_NeverCalledLLM(),
            inference_lock=busy_lock,
        )
        lock_m = asyncio.run(
            run_case_for_arm(
                resume_case,
                arm_id="arm_1",
                resume_parser=lock_exec.resume_parser,
                job_extractor=lock_exec.job_extractor,
                observer=lock_exec.observer,
            )
        )
    finally:
        lease.release()
    assert lock_m.dispatched_calls == 0
    assert lock_m.first_response.status == "not_invoked"
    assert lock_m.final_result.status == "failed_lock_timeout"

    # 3. Résumé attempt 1 LLMSchemaError, attempt 2 valid -> 2 calls
    class _RetryOnceLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            self.calls += 1
            if self.calls == 1:
                raise LLMSchemaError("bad_schema_first")
            return LLMResult(
                request_id=request.request_id,
                parsed=ResumeExtraction.model_validate(_make_resume_extraction_payload()),
                model_name="qwen3.5:9b",
                usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=50),
            )

    retry_settings = AppSettings(app_data_root=tmp_path / "data_retry", max_extract_retries=1)
    retry_exec = build_extraction_benchmark_executors(retry_settings, llm_port=_RetryOnceLLM())
    retry_m = asyncio.run(
        run_case_for_arm(
            resume_case,
            arm_id="arm_1",
            resume_parser=retry_exec.resume_parser,
            job_extractor=retry_exec.job_extractor,
            observer=retry_exec.observer,
        )
    )
    assert retry_m.dispatched_calls == 2
    assert retry_m.first_response.status == "unscorable_schema_error"
    assert retry_m.final_result.status == "scored"
    assert retry_m.final_result.score.accuracy == pytest.approx(1.0)

    # 4. Job posting non-verbatim quote -> 1 call, first DTO scored while final fails validation
    class _BadQuoteJobLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            dto = JobRequirementsDTO(
                schema_version=1,
                coverage="requirements_found",
                administrative=[
                    AdministrativeRequirementDTO(
                        kind="work_authorization",
                        value="authorized to work in Canada",
                        country_code="CA",
                        importance="required",
                        evidence=JobEvidenceDTO(quote="NON_VERBATIM_PARAPHRASE_NOT_IN_TEXT"),
                    )
                ],
                professional=[],
                experience=[],
            )
            return LLMResult(
                request_id=request.request_id,
                parsed=dto,
                model_name="qwen3.5:9b",
                usage=UsageSnapshot(calls=1, prompt_tokens=90, completion_tokens=40),
            )

    job_exec = build_extraction_benchmark_executors(retry_settings, llm_port=_BadQuoteJobLLM())
    job_m = asyncio.run(
        run_case_for_arm(
            job_case,
            arm_id="arm_1",
            resume_parser=job_exec.resume_parser,
            job_extractor=job_exec.job_extractor,
            observer=job_exec.observer,
        )
    )
    assert job_m.dispatched_calls == 1
    assert job_m.first_response.status == "scored"
    assert job_m.first_response.score.matched_count == 1
    assert job_m.final_result.status == "failed_validation"
    assert job_m.final_result.safe_error_code == "invalid_requirements"

    # 5. Dispatched failure with 0 token usage still counts dispatched_calls == 1
    class _ZeroUsageLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            return LLMResult(
                request_id=request.request_id,
                parsed=_make_valid_job_dto(),  # type: ignore[arg-type]
                model_name="qwen3.5:9b",
                usage=UsageSnapshot(calls=1, prompt_tokens=0, completion_tokens=0),
            )

    zero_exec = build_extraction_benchmark_executors(retry_settings, llm_port=_ZeroUsageLLM())
    zero_m = asyncio.run(
        run_case_for_arm(
            job_case,
            arm_id="arm_1",
            resume_parser=zero_exec.resume_parser,
            job_extractor=zero_exec.job_extractor,
            observer=zero_exec.observer,
        )
    )
    assert zero_m.dispatched_calls == 1
    assert zero_m.final_result.status == "unscorable_schema_error"


def test_both_arms_receive_identical_source_and_zero_reference_canaries(tmp_path: object) -> None:
    import asyncio
    from pathlib import Path

    from pydantic import BaseModel

    from job_automation.bootstrap import build_extraction_benchmark_executors
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark import load_packaged_bundle, run_case_for_arm
    from job_automation.infrastructure.llm.resume_parser import ResumeExtraction
    from job_automation.shared.llm import LLMRequest, LLMResult, LLMSchemaError, UsageSnapshot

    assert isinstance(tmp_path, Path)
    bundle = load_packaged_bundle("held-out-v1").bundle
    resume_case = next(c for c in bundle.cases if c.case_id == "ho-resume-01")
    canaries = [c.evaluator_note for c in resume_case.reference_claims if c.evaluator_note]
    assert canaries

    class _RetryFakeLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            self.calls += 1
            if self.calls == 1:
                raise LLMSchemaError("force_retry")
            return LLMResult(
                request_id=request.request_id,
                parsed=ResumeExtraction.model_validate(_make_resume_extraction_payload()),
                model_name="qwen3.5:9b",
                usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=50),
            )

    s1 = AppSettings(app_data_root=tmp_path / "arm1", model_extract="model-a", ollama_reasoning=False)
    s2 = AppSettings(app_data_root=tmp_path / "arm2", model_extract="model-b", ollama_reasoning=True)
    e1 = build_extraction_benchmark_executors(s1, llm_port=_RetryFakeLLM(), record_requests=True)
    e2 = build_extraction_benchmark_executors(s2, llm_port=_RetryFakeLLM(), record_requests=True)

    asyncio.run(
        run_case_for_arm(
            resume_case,
            arm_id="arm_1",
            resume_parser=e1.resume_parser,
            job_extractor=e1.job_extractor,
            observer=e1.observer,
        )
    )
    asyncio.run(
        run_case_for_arm(
            resume_case,
            arm_id="arm_2",
            resume_parser=e2.resume_parser,
            job_extractor=e2.job_extractor,
            observer=e2.observer,
        )
    )

    assert len(e1.observer.recorded_requests) == 2
    assert len(e2.observer.recorded_requests) == 2
    arm1_texts = [[m.content for m in r.resolved_messages()] for r in e1.observer.recorded_requests]
    arm2_texts = [[m.content for m in r.resolved_messages()] for r in e2.observer.recorded_requests]
    assert arm1_texts == arm2_texts
    joined = "\n".join(text for req_msgs in arm1_texts for text in req_msgs)
    for canary in canaries:
        assert canary not in joined


def test_bootstrap_job_requirements_factory_preserves_search_container_contract(
    tmp_path: object,
) -> None:
    from pathlib import Path

    from pydantic import BaseModel

    from job_automation.bootstrap import build_job_requirements_extractor
    from job_automation.config import AppSettings
    from job_automation.infrastructure.llm.job_inference import JOB_REQUIREMENTS_VERSION
    from job_automation.shared.llm import LLMRequest, LLMResult

    assert isinstance(tmp_path, Path)

    class _DummyLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            raise AssertionError("not called")

    settings = AppSettings(
        app_data_root=tmp_path / "data",
        model_extract="qwen3.5:9b",
        llm_num_ctx=12_288,
        job_extraction_max_tokens=1_200,
        max_job_model_chars=9_000,
        ollama_temperature=0.2,
    )
    extractor = build_job_requirements_extractor(settings, llm_port=_DummyLLM())
    assert extractor.temperature == 0.2
    assert extractor.context_limit == 12_288
    assert extractor.max_tokens == 1_200
    assert extractor.max_chars == 9_000
    assert extractor.model_contract == (
        f"qwen3.5:9b|ctx=12288|max=1200|temp=0.2|{JOB_REQUIREMENTS_VERSION}"
    )


# ---------------------------------------------------------------------------
# Step 03: Read-Only Git Provenance, Security Guards, Result Cache & Evidence
# ---------------------------------------------------------------------------


def _init_synthetic_git_repo(repo_dir: object) -> None:
    import os
    import subprocess
    from pathlib import Path

    assert isinstance(repo_dir, Path)
    repo_dir.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", ""),
        "GIT_AUTHOR_NAME": "Synthetic Test",
        "GIT_AUTHOR_EMAIL": "synthetic@example.invalid",
        "GIT_COMMITTER_NAME": "Synthetic Test",
        "GIT_COMMITTER_EMAIL": "synthetic@example.invalid",
    }
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, env=env, capture_output=True)
    (repo_dir / "README.md").write_text("synthetic\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True, env=env, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial synthetic commit"],
        cwd=repo_dir,
        check=True,
        env=env,
        capture_output=True,
    )


def test_evidence_provenance_captures_clean_dirty_and_detects_drift(tmp_path: object) -> None:
    from pathlib import Path

    from job_automation.extraction_benchmark_evidence import (
        BenchmarkProvenanceError,
        capture_checkout_provenance,
        verify_provenance_unchanged,
    )

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "synth_repo"
    _init_synthetic_git_repo(repo)

    initial = capture_checkout_provenance(repo)
    assert len(initial.commit_sha) == 40
    assert initial.is_dirty is False
    assert verify_provenance_unchanged(initial, repo) == initial

    (repo / "untracked.txt").write_text("drift\n", encoding="utf-8")
    dirty = capture_checkout_provenance(repo)
    assert dirty.commit_sha == initial.commit_sha
    assert dirty.is_dirty is True

    with pytest.raises(BenchmarkProvenanceError):
        verify_provenance_unchanged(initial, repo)


def test_result_cache_reuses_unchanged_clean_entry_and_skips_dirty_checkout(tmp_path: object) -> None:
    import asyncio
    from pathlib import Path

    from pydantic import BaseModel

    from job_automation.bootstrap import build_extraction_benchmark_executors
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark import (
        build_arm_settings_snapshot,
        load_packaged_bundle,
        run_case_for_arm,
    )
    from job_automation.extraction_benchmark_evidence import (
        CheckoutProvenance,
        compute_result_cache_key,
        lookup_cached_arm_result,
        store_cached_arm_result,
    )
    from job_automation.infrastructure.llm.resume_parser import ResumeExtraction
    from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot

    assert isinstance(tmp_path, Path)
    bundle = load_packaged_bundle("held-out-v1").bundle
    case = next(c for c in bundle.cases if c.case_id == "ho-resume-01")

    class _FakeLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            return LLMResult(
                request_id=request.request_id,
                parsed=ResumeExtraction.model_validate(_make_resume_extraction_payload()),
                model_name="qwen3.5:9b",
                usage=UsageSnapshot(calls=1, prompt_tokens=110, completion_tokens=40),
            )

    settings_off = AppSettings(app_data_root=tmp_path / "data", model_extract="qwen3.5:9b", ollama_reasoning=False)
    settings_on = AppSettings(app_data_root=tmp_path / "data", model_extract="qwen3.5:9b", ollama_reasoning=True)
    execs = build_extraction_benchmark_executors(settings_off, llm_port=_FakeLLM())
    fresh = asyncio.run(
        run_case_for_arm(
            case,
            arm_id="arm_1",
            resume_parser=execs.resume_parser,
            job_extractor=execs.job_extractor,
            observer=execs.observer,
        )
    )
    clean_prov = CheckoutProvenance(commit_sha="a" * 40, is_dirty=False)
    dirty_prov = CheckoutProvenance(commit_sha="a" * 40, is_dirty=True)
    cache_dir = tmp_path / "ext_cache"

    key_off = compute_result_cache_key(
        case,
        build_arm_settings_snapshot("arm_1", settings_off),
        application_commit_sha=clean_prov.commit_sha,
        prompt_version=fresh.prompt_version,
        wire_schema_sha256=fresh.wire_schema_sha256,
        validator_id=fresh.validator_id,
    )
    key_on = compute_result_cache_key(
        case,
        build_arm_settings_snapshot("arm_1", settings_on),
        application_commit_sha=clean_prov.commit_sha,
        prompt_version=fresh.prompt_version,
        wire_schema_sha256=fresh.wire_schema_sha256,
        validator_id=fresh.validator_id,
    )
    assert key_off != key_on

    assert store_cached_arm_result(cache_dir, key_off, fresh, provenance=dirty_prov) is None
    assert lookup_cached_arm_result(cache_dir, key_off, provenance=dirty_prov) is None

    stored_path = store_cached_arm_result(cache_dir, key_off, fresh, provenance=clean_prov)
    assert stored_path is not None and stored_path.is_file()
    hit = lookup_cached_arm_result(cache_dir, key_off, provenance=clean_prov)
    assert hit is not None
    assert lookup_cached_arm_result(cache_dir, key_on, provenance=clean_prov) is None

    reused = asyncio.run(
        run_case_for_arm(
            case,
            arm_id="arm_1",
            resume_parser=execs.resume_parser,
            job_extractor=execs.job_extractor,
            observer=execs.observer,
            cached_measurement=hit,
        )
    )
    assert reused.cache_status == "result_cache_hit"
    assert reused.dispatched_calls == 0


def test_evidence_atomic_publish_permissions_and_cleanup_on_failure(
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import os
    import stat
    from datetime import UTC, datetime
    from pathlib import Path

    from pydantic import BaseModel

    from job_automation.bootstrap import build_extraction_benchmark_executors
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark import (
        BENCHMARK_WORKFLOW_ID,
        JOB_VALIDATOR_ID,
        RESUME_VALIDATOR_ID,
        aggregate_phase_stats,
        build_arm_settings_snapshot,
        load_packaged_bundle,
        run_case_for_arm,
    )
    from job_automation.extraction_benchmark_evidence import (
        BenchmarkPersistenceError,
        BlindCaseAssignment,
        ComparisonResultRecord,
        publish_comparison_result,
    )
    from job_automation.infrastructure.llm.resume_parser import ResumeExtraction
    from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot

    assert isinstance(tmp_path, Path)
    loaded = load_packaged_bundle("held-out-v1")
    case = next(c for c in loaded.bundle.cases if c.case_id == "ho-resume-01")

    class _FakeLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            return LLMResult(
                request_id=request.request_id,
                parsed=ResumeExtraction.model_validate(_make_resume_extraction_payload()),
                model_name="qwen3.5:9b",
                usage=UsageSnapshot(calls=1, prompt_tokens=100, completion_tokens=40),
            )

    s1 = AppSettings(app_data_root=tmp_path / "d1", model_extract="model-a", ollama_reasoning=False)
    s2 = AppSettings(app_data_root=tmp_path / "d1", model_extract="model-b", ollama_reasoning=True)
    e1 = build_extraction_benchmark_executors(s1, llm_port=_FakeLLM())
    e2 = build_extraction_benchmark_executors(s2, llm_port=_FakeLLM())
    m1 = asyncio.run(
        run_case_for_arm(
            case, arm_id="arm_1", resume_parser=e1.resume_parser, job_extractor=e1.job_extractor, observer=e1.observer
        )
    )
    m2 = asyncio.run(
        run_case_for_arm(
            case, arm_id="arm_2", resume_parser=e2.resume_parser, job_extractor=e2.job_extractor, observer=e2.observer
        )
    )

    record = ComparisonResultRecord(
        run_id="run_test_0001",
        created_at_utc=datetime.now(UTC),
        dataset_id=loaded.bundle.dataset_id,
        dataset_revision=loaded.bundle.dataset_revision,
        dataset_sha256=loaded.bundle_sha256,
        application_commit_sha="b" * 40,
        application_is_dirty=False,
        workflow_id=BENCHMARK_WORKFLOW_ID,
        resume_validator_id=RESUME_VALIDATOR_ID,
        job_validator_id=JOB_VALIDATOR_ID,
        scorer_version=SCORER_VERSION,
        arms={
            "arm_1": build_arm_settings_snapshot("arm_1", s1, returned_models=("qwen3.5:9b",)),
            "arm_2": build_arm_settings_snapshot("arm_2", s2, returned_models=("qwen3.5:9b",)),
        },
        case_assignments=(
            BlindCaseAssignment(
                case_id=case.case_id,
                case_revision=case.case_revision,
                case_kind=case.kind,
                source_sha256=case.source_sha256,
                label_a_arm="arm_1",
                label_b_arm="arm_2",
                execution_order=("arm_1", "arm_2"),
                human_rating="tie",
            ),
        ),
        measurements=(m1, m2),
        aggregates={
            "arm_1": {
                "first_response": aggregate_phase_stats((m1,), "first_response"),
                "final_result": aggregate_phase_stats((m1,), "final_result"),
            },
            "arm_2": {
                "first_response": aggregate_phase_stats((m2,), "first_response"),
                "final_result": aggregate_phase_stats((m2,), "final_result"),
            },
        },
    )

    out_dir = tmp_path / "private_results"
    saved = publish_comparison_result(record, out_dir)
    assert stat.S_IMODE(out_dir.lstat().st_mode) == 0o700
    assert stat.S_IMODE(saved.lstat().st_mode) == 0o600

    loaded_record = ComparisonResultRecord.model_validate_json(saved.read_text(encoding="utf-8"))
    assert loaded_record.run_id == "run_test_0001"
    assert loaded_record.arms["arm_2"].ollama_reasoning is True

    with pytest.raises(BenchmarkPersistenceError):
        publish_comparison_result(record, out_dir)

    fail_record = record.model_copy(update={"run_id": "run_test_0002"})

    def _boom(_src: object, _dst: object) -> None:
        raise OSError("simulated_link_failure")

    monkeypatch.setattr(os, "link", _boom)
    with pytest.raises(BenchmarkPersistenceError):
        publish_comparison_result(fail_record, out_dir)
    leftovers = [p.name for p in out_dir.iterdir() if p.name.startswith(".tmp_")]
    assert leftovers == []


def test_evidence_rejects_non_loopback_and_embedded_userinfo() -> None:
    from urllib.parse import urlunsplit

    from job_automation.extraction_benchmark_evidence import (
        BenchmarkSecurityError,
        validate_loopback_ollama_host,
    )

    for netloc in ("127.0.0.1:11434", "localhost:11434", "[::1]:11434"):
        url = urlunsplit(("http", netloc, "", "", ""))
        assert validate_loopback_ollama_host(url) == url

    remote_url = urlunsplit(("http", "remote-ollama.local:11434", "", "", ""))
    with pytest.raises(BenchmarkSecurityError):
        validate_loopback_ollama_host(remote_url)

    marker = "synthetic-userinfo-canary"
    auth_netloc = f"bench:{marker}@127.0.0.1:11434"
    bad_url = urlunsplit(("http", auth_netloc, "", "", ""))
    with pytest.raises(BenchmarkSecurityError) as exc_info:
        validate_loopback_ollama_host(bad_url)
    assert marker not in str(exc_info.value)


def test_evidence_rejects_in_git_symlink_and_traversal_destinations(tmp_path: object) -> None:
    from pathlib import Path

    from job_automation.extraction_benchmark_evidence import (
        BenchmarkSecurityError,
        validate_evidence_directory,
    )

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "synth_repo"
    _init_synthetic_git_repo(repo)
    (repo / ".gitignore").write_text("ignored_out/\n", encoding="utf-8")
    ignored_dir = repo / "ignored_out"
    ignored_dir.mkdir()

    with pytest.raises(BenchmarkSecurityError):
        validate_evidence_directory(ignored_dir / "nested")

    real_dir = tmp_path / "real_out"
    real_dir.mkdir()
    symlink_dir = tmp_path / "link_out"
    symlink_dir.symlink_to(real_dir)
    with pytest.raises(BenchmarkSecurityError):
        validate_evidence_directory(symlink_dir / "sub")

    parent_seg = "." * 2
    with pytest.raises(BenchmarkSecurityError):
        validate_evidence_directory(tmp_path / "a" / parent_seg / "b")


# ---------------------------------------------------------------------------
# Step 04: Terminal CLI, Blind A/B Display, Rating Loop & Selective Save-Retry
# ---------------------------------------------------------------------------


def _make_fake_port_for_all_held_out(model_name: str, *, counter: list[int] | None = None) -> object:
    from pydantic import BaseModel

    from job_automation.infrastructure.llm.job_inference import (
        ExperienceRequirementDTO,
        JobEvidenceDTO,
        JobRequirementsDTO,
        ProfessionalGroupDTO,
        ProfessionalTermDTO,
    )
    from job_automation.infrastructure.llm.resume_parser import ResumeExtraction
    from job_automation.shared.llm import LLMRequest, LLMResult, UsageSnapshot

    class _AllCasesFakeLLM:
        async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
            if counter is not None:
                counter.append(1)
            if schema is ResumeExtraction:
                payload = _make_resume_extraction_payload()
                if "Pacific Ledger Analytics" in request.prompt:
                    payload["first_name"] = "Morgan"
                    payload["last_name"] = "Chen"
                    payload["experience"] = [
                        {
                            "company": "Pacific Ledger Analytics",
                            "title": "Data Platform Engineer",
                            "start_date": "2022-07",
                            "end_date": "Present",
                            "highlights": ["Led warehouse ingestion pipelines for 4 years of historical records"],
                        }
                    ]
                    payload["education"] = []
                    payload["credentials"] = [{"name": "AWS Certified Data Engineer"}]
                parsed: BaseModel = ResumeExtraction.model_validate(payload)
            else:
                if "Terraform or Pulumi" in request.prompt:
                    parsed = JobRequirementsDTO(
                        schema_version=1,
                        coverage="requirements_found",
                        administrative=[],
                        professional=[
                            ProfessionalGroupDTO(
                                importance="required",
                                operator="any_of",
                                terms=[
                                    ProfessionalTermDTO(
                                        kind="skill",
                                        name="Terraform",
                                        minimum_years=2.0,
                                        evidence=JobEvidenceDTO(
                                            quote="Must have 2 years of experience with Terraform or Pulumi."
                                        ),
                                    ),
                                    ProfessionalTermDTO(
                                        kind="skill",
                                        name="Pulumi",
                                        minimum_years=2.0,
                                        evidence=JobEvidenceDTO(
                                            quote="Must have 2 years of experience with Terraform or Pulumi."
                                        ),
                                    ),
                                ],
                                evidence=JobEvidenceDTO(
                                    quote="Must have 2 years of experience with Terraform or Pulumi."
                                ),
                            )
                        ],
                        experience=[
                            ExperienceRequirementDTO(
                                kind="domain",
                                subject="cloud infrastructure",
                                minimum_years=4.0,
                                importance="required",
                                evidence=JobEvidenceDTO(
                                    quote="At least 4 years of cloud infrastructure experience required."
                                ),
                            )
                        ],
                    )
                else:
                    parsed = _make_valid_job_dto()  # type: ignore[assignment]
            return LLMResult(
                request_id=request.request_id,
                parsed=parsed,
                model_name=model_name,
                usage=UsageSnapshot(calls=1, prompt_tokens=110, completion_tokens=45),
            )

    return _AllCasesFakeLLM()


def test_cli_rejects_identical_arm_configurations_with_zero_calls(tmp_path: object) -> None:
    import io
    import random
    from pathlib import Path

    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_cli import run_comparison_session

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    calls: list[int] = []

    def _port_factory(cfg: AppSettings, _arm: str) -> object:
        return _make_fake_port_for_all_held_out(cfg.model_extract, counter=calls)

    s1 = AppSettings(app_data_root=tmp_path / "data", model_extract="qwen3.5:9b")
    s2 = AppSettings(app_data_root=tmp_path / "data", model_extract="qwen3.5:9b")
    out, err = io.StringIO(), io.StringIO()
    res = run_comparison_session(
        s1,
        s2,
        save_dir=tmp_path / "out",
        arm_port_factory=_port_factory,  # type: ignore[arg-type]
        input_fn=lambda _p: "1",
        output_stream=out,
        error_stream=err,
        repo_root=repo,
        rng=random.Random(7),
    )
    assert res.exit_code == 1
    assert calls == []
    assert "identical_arm_settings" in err.getvalue()

    # Arms differing only in ollama_reasoning are accepted
    s2_reason = AppSettings(
        app_data_root=tmp_path / "data", model_extract="qwen3.5:9b", ollama_reasoning=True
    )
    res_reason = run_comparison_session(
        s1,
        s2_reason,
        save_dir=tmp_path / "out_reason",
        arm_port_factory=_port_factory,  # type: ignore[arg-type]
        input_fn=lambda _p: "3",
        output_stream=io.StringIO(),
        error_stream=io.StringIO(),
        repo_root=repo,
        rng=random.Random(7),
    )
    assert res_reason.exit_code == 0

    # Arms differing only in job_extraction_max_tokens are accepted
    s2_budget = AppSettings(
        app_data_root=tmp_path / "data",
        model_extract="qwen3.5:9b",
        job_extraction_max_tokens=1800,
    )
    res_budget = run_comparison_session(
        s1,
        s2_budget,
        save_dir=tmp_path / "out_budget",
        arm_port_factory=_port_factory,  # type: ignore[arg-type]
        input_fn=lambda _p: "3",
        output_stream=io.StringIO(),
        error_stream=io.StringIO(),
        repo_root=repo,
        rng=random.Random(7),
    )
    assert res_budget.exit_code == 0


def test_cli_blind_display_hides_identities_metrics_and_escapes_control_chars(
    tmp_path: object,
) -> None:
    import io
    import random
    from pathlib import Path

    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_cli import run_comparison_session, sanitize_terminal_text
    from job_automation.infrastructure.llm.job_inference import JOB_REQUIREMENTS_VERSION
    from job_automation.infrastructure.llm.resume_parser import RESUME_EXTRACTION_VERSION

    assert isinstance(tmp_path, Path)
    assert sanitize_terminal_text("\x1b[31mRed\x1b[0m\x07\x1b]0;title\x07\tok\nline2") == "Red    ok\nline2"

    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    s1 = AppSettings(
        app_data_root=tmp_path / "data",
        model_extract="unique-arm-alpha-tag",
        ollama_reasoning=False,
        job_extraction_max_tokens=1400,
    )
    s2 = AppSettings(
        app_data_root=tmp_path / "data",
        model_extract="unique-arm-beta-tag",
        ollama_reasoning=True,
        job_extraction_max_tokens=1900,
    )
    out = io.StringIO()
    pre_reveal_snapshots: list[str] = []

    def _capture_input(_prompt: str) -> str:
        pre_reveal_snapshots.append(out.getvalue())
        return "3"

    res = run_comparison_session(
        s1,
        s2,
        save_dir=tmp_path / "out",
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
        input_fn=_capture_input,
        output_stream=out,
        error_stream=io.StringIO(),
        repo_root=repo,
        rng=random.Random(11),
        terminal_width=120,
    )
    assert res.exit_code == 0
    blind_text = pre_reveal_snapshots[-1]
    for forbidden in (
        "unique-arm-alpha-tag",
        "unique-arm-beta-tag",
        RESUME_EXTRACTION_VERSION,
        JOB_REQUIREMENTS_VERSION,
        "fresh_inference",
        "elapsed_ms",
        "ollama_reasoning",
    ):
        assert forbidden not in blind_text


def test_cli_accepts_all_four_ratings_and_reprompts_on_invalid_input(tmp_path: object) -> None:
    import io
    import random
    from pathlib import Path

    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_cli import run_comparison_session

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    s1 = AppSettings(app_data_root=tmp_path / "data", model_extract="model-a")
    s2 = AppSettings(app_data_root=tmp_path / "data", model_extract="model-b")
    answers = iter(["invalid", "1", "2", "3", "4"] + ["3"] * 6)
    out = io.StringIO()

    res = run_comparison_session(
        s1,
        s2,
        save_dir=tmp_path / "out",
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
        input_fn=lambda _p: next(answers),
        output_stream=out,
        error_stream=io.StringIO(),
        repo_root=repo,
        rng=random.Random(3),
    )
    assert res.exit_code == 0
    assert res.record is not None
    assert [a.human_rating for a in res.record.case_assignments] == [
        "A better",
        "B better",
        "tie",
        "both unacceptable",
    ] + ["tie"] * 6
    assert "Invalid choice." in out.getvalue()


def test_cli_eof_or_interrupt_aborts_without_publishing_result(tmp_path: object) -> None:
    import io
    import random
    from pathlib import Path

    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_cli import run_comparison_session

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    s1 = AppSettings(app_data_root=tmp_path / "data", model_extract="model-a")
    s2 = AppSettings(app_data_root=tmp_path / "data", model_extract="model-b")

    for exc_type in (EOFError, KeyboardInterrupt):
        out_dir = tmp_path / f"out_{exc_type.__name__}"

        def _raise_on_prompt(_p: str, _et: type[BaseException] = exc_type) -> str:
            raise _et()

        res = run_comparison_session(
            s1,
            s2,
            save_dir=out_dir,
            arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
            input_fn=_raise_on_prompt,
            output_stream=io.StringIO(),
            error_stream=io.StringIO(),
            repo_root=repo,
            rng=random.Random(5),
        )
        assert res.exit_code != 0
        assert res.saved_path is None
        assert list(out_dir.glob("*.json")) == []


def test_cli_post_rating_save_failure_retries_without_duplicate_inference(
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import random
    import stat
    from pathlib import Path

    from job_automation import extraction_benchmark_cli as cli_mod
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_evidence import (
        BenchmarkPersistenceError,
        publish_comparison_result,
    )

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    s1 = AppSettings(app_data_root=tmp_path / "data", model_extract="model-a")
    s2 = AppSettings(app_data_root=tmp_path / "data", model_extract="model-b")
    calls: list[int] = []
    publish_attempts = 0

    def _flaky_publish(record: object, dest: Path) -> Path:
        nonlocal publish_attempts
        publish_attempts += 1
        if publish_attempts == 1:
            raise BenchmarkPersistenceError("benchmark:simulated_transient_disk_error")
        return publish_comparison_result(record, dest)  # type: ignore[arg-type]

    monkeypatch.setattr(cli_mod, "publish_comparison_result", _flaky_publish)

    responses = iter(["1", "2", "3", "4"] + ["3"] * 6 + ["y", ""])
    res = cli_mod.run_comparison_session(
        s1,
        s2,
        save_dir=tmp_path / "out_retry",
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract, counter=calls),  # type: ignore[arg-type,return-value]
        input_fn=lambda _p: next(responses),
        output_stream=io.StringIO(),
        error_stream=io.StringIO(),
        repo_root=repo,
        rng=random.Random(9),
    )
    assert res.exit_code == 0
    assert res.saved_path is not None and res.saved_path.is_file()
    assert stat.S_IMODE(res.saved_path.lstat().st_mode) == 0o600
    assert publish_attempts == 2
    assert len(calls) == 20  # 10 held-out cases x 2 arms, zero duplicate LLM calls on save retry


def test_cli_records_actual_traces_and_does_not_attribute_order_seed_to_model(tmp_path: object) -> None:
    import io
    from pathlib import Path

    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_cli import run_comparison_session

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    settings = [AppSettings(app_data_root=tmp_path / "data", model_extract=name) for name in ("a", "b")]

    def run(dest: str) -> object:
        return run_comparison_session(
            settings[0], settings[1], save_dir=tmp_path / dest,
            arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
            input_fn=lambda _: "3", output_stream=io.StringIO(), error_stream=io.StringIO(),
            repo_root=repo, seed=42,
        )

    first = run("one")
    second = run("two")
    from job_automation.extraction_benchmark_cli import ComparisonSessionResult
    assert isinstance(first, ComparisonSessionResult) and first.record is not None
    assert isinstance(second, ComparisonSessionResult) and second.record is not None
    assert all(m.trace_event_count > 0 for m in first.record.measurements)
    assert all(arm.seed is None for arm in first.record.arms.values())
    assert first.record.case_assignments == second.record.case_assignments


@pytest.mark.parametrize("abort", [True, False])
def test_cli_cache_not_published_on_abort_or_provenance_drift(tmp_path: object, abort: bool) -> None:
    import io
    from pathlib import Path

    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_cli import run_comparison_session

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    settings = [AppSettings(app_data_root=tmp_path / "data", model_extract=name) for name in ("a", "b")]

    def answer(_: str) -> str:
        if abort:
            raise EOFError
        (repo / "drift.txt").write_text("synthetic drift")
        return "3"

    result = run_comparison_session(
        settings[0], settings[1], save_dir=tmp_path / "out", use_result_cache=True,
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
        input_fn=answer, output_stream=io.StringIO(), error_stream=io.StringIO(), repo_root=repo,
    )
    assert result.exit_code != 0
    assert not list((tmp_path / "data" / "benchmarks" / "extraction_cache").glob("*.json"))
    assert not list((tmp_path / "out").glob("*.json"))


def test_cli_unsafe_optional_cache_falls_back_to_inference(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    from pathlib import Path

    from job_automation import extraction_benchmark_cli as cli
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_evidence import BenchmarkSecurityError

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    settings = [AppSettings(app_data_root=tmp_path / "data", model_extract=name) for name in ("a", "b")]
    calls: list[int] = []

    def reject_cache(*_args: object, **_kwargs: object) -> None:
        raise BenchmarkSecurityError("benchmark:synthetic_unsafe_cache")

    monkeypatch.setattr(cli, "lookup_cached_arm_result", reject_cache)
    result = cli.run_comparison_session(
        settings[0], settings[1], save_dir=tmp_path / "out", use_result_cache=True,
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract, counter=calls),  # type: ignore[arg-type,return-value]
        input_fn=lambda _: "3", output_stream=io.StringIO(), error_stream=io.StringIO(), repo_root=repo,
    )
    assert result.exit_code == 0
    assert result.saved_path is not None and result.saved_path.is_file()
    assert len(calls) == 20


def test_cli_cache_failure_discards_pending_entries_and_disables_further_access(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    from pathlib import Path

    from job_automation import extraction_benchmark_cli as cli
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_evidence import BenchmarkSecurityError

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    settings = [AppSettings(app_data_root=tmp_path / "data", model_extract=name) for name in ("a", "b")]
    lookups: list[int] = []
    writes: list[int] = []
    calls: list[int] = []

    def lookup(*_args: object, **_kwargs: object) -> None:
        lookups.append(1)
        if len(lookups) == 2:
            raise BenchmarkSecurityError("benchmark:synthetic_unsafe_cache")
        return None

    def store(*_args: object, **_kwargs: object) -> None:
        writes.append(1)

    monkeypatch.setattr(cli, "lookup_cached_arm_result", lookup)
    monkeypatch.setattr(cli, "store_cached_arm_result", store)
    result = cli.run_comparison_session(
        settings[0], settings[1], save_dir=tmp_path / "out", use_result_cache=True,
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract, counter=calls),  # type: ignore[arg-type,return-value]
        input_fn=lambda _: "3", output_stream=io.StringIO(), error_stream=io.StringIO(), repo_root=repo,
    )
    assert result.exit_code == 0
    assert result.saved_path is not None and result.saved_path.is_file()
    assert len(calls) == 20
    assert len(lookups) == 2
    assert writes == []


def test_checkout_provenance_ignores_foreign_git_environment(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path

    from job_automation.extraction_benchmark_evidence import capture_checkout_provenance

    assert isinstance(tmp_path, Path)
    checkout, foreign = tmp_path / "checkout", tmp_path / "foreign"
    _init_synthetic_git_repo(checkout)
    _init_synthetic_git_repo(foreign)
    expected = capture_checkout_provenance(checkout)
    monkeypatch.setenv("GIT_DIR", str(foreign / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(foreign))
    monkeypatch.setenv("GIT_INDEX_FILE", str(foreign / "missing-index"))
    assert capture_checkout_provenance(checkout) == expected


def test_cli_save_retry_rechecks_provenance_before_publication(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    from pathlib import Path

    from job_automation import extraction_benchmark_cli as cli
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_evidence import BenchmarkPersistenceError

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    settings = [AppSettings(app_data_root=tmp_path / "data", model_extract=name) for name in ("a", "b")]
    attempts: list[int] = []

    def fail_once(_record: object, _dest: Path) -> Path:
        attempts.append(1)
        raise BenchmarkPersistenceError("benchmark:synthetic_failure")

    monkeypatch.setattr(cli, "publish_comparison_result", fail_once)
    answers = iter(["3"] * 10 + ["y", ""])

    def answer(_: str) -> str:
        value = next(answers)
        if value == "y":
            (repo / "drift.txt").write_text("synthetic drift")
        return value

    result = cli.run_comparison_session(
        settings[0], settings[1], save_dir=tmp_path / "out", use_result_cache=True,
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
        input_fn=answer, output_stream=io.StringIO(), error_stream=io.StringIO(), repo_root=repo,
    )
    assert result.exit_code == 1
    assert result.error_code == "benchmark:provenance_drifted"
    assert len(attempts) == 1
    assert not list((tmp_path / "out").glob("*.json"))
    assert not list((tmp_path / "data" / "benchmarks" / "extraction_cache").glob("*.json"))


def test_cli_optional_cache_failure_still_reveals_saved_result(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    from pathlib import Path

    from job_automation import extraction_benchmark_cli as cli
    from job_automation.config import AppSettings
    from job_automation.extraction_benchmark_evidence import BenchmarkPersistenceError

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    settings = [AppSettings(app_data_root=tmp_path / "data", model_extract=name) for name in ("a", "b")]

    def fail_cache(*_args: object, **_kwargs: object) -> None:
        raise BenchmarkPersistenceError("benchmark:synthetic_failure")

    monkeypatch.setattr(cli, "store_cached_arm_result", fail_cache)
    out, err = io.StringIO(), io.StringIO()
    result = cli.run_comparison_session(
        settings[0], settings[1], save_dir=tmp_path / "out", use_result_cache=True,
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
        input_fn=lambda _: "3", output_stream=out, error_stream=err, repo_root=repo,
    )
    assert result.exit_code == 0 and result.saved_path is not None and result.saved_path.is_file()
    assert "benchmark_warning: cache_not_saved" in err.getvalue()
    assert "model=" in out.getvalue()


def test_evidence_writer_rejects_ancestor_swap(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from pathlib import Path
    from typing import cast

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    ancestor = tmp_path / "external"
    destination = ancestor / "output"
    evidence.validate_evidence_directory(destination)
    original_open = os.open
    swapped = False

    def swap_on_temp(path: object, flags: int, *args: object, **kwargs: object) -> int:
        nonlocal swapped
        if isinstance(path, str) and path.startswith(".tmp_") and not swapped:
            swapped = True
            ancestor.rename(tmp_path / "original")
            ancestor.symlink_to(repo, target_is_directory=True)
        return original_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", swap_on_temp)
    class Record:
        run_id = "run_test_0001"

        def model_dump_json(self, *, indent: int) -> str:
            return "{}"

    with pytest.raises(evidence.BenchmarkSecurityError, match="directory_drift"):
        evidence.publish_comparison_result(cast(evidence.ComparisonResultRecord, Record()), destination)
    assert swapped
    assert not list(repo.rglob("*.json"))
    assert not list((tmp_path / "original" / "output").iterdir())


def test_evidence_rejects_writable_ancestor_and_unavailable_git(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o777)
    unsafe.chmod(0o777)
    with pytest.raises(evidence.BenchmarkSecurityError, match="unsafe_ancestor"):
        evidence.validate_evidence_directory(unsafe / "child")
    assert not (unsafe / "child").exists()

    def unavailable(*args: object, **kwargs: object) -> object:
        raise OSError("unavailable")

    monkeypatch.setattr(subprocess, "run", unavailable)
    with pytest.raises(evidence.BenchmarkSecurityError, match="git_probe_unavailable"):
        evidence.validate_evidence_directory(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


def test_evidence_rejects_linked_worktree_marker_before_creation(tmp_path: object) -> None:
    from pathlib import Path

    from job_automation.extraction_benchmark_evidence import BenchmarkSecurityError, validate_evidence_directory

    assert isinstance(tmp_path, Path)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text("gitdir: /synthetic/missing", encoding="utf-8")
    with pytest.raises(BenchmarkSecurityError, match="in_git_destination_rejected"):
        validate_evidence_directory(linked / "missing" / "child")
    assert not (linked / "missing").exists()


def test_cache_read_rejects_directory_move_before_access(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    cache = tmp_path / "cache"
    evidence.validate_evidence_directory(cache)
    key = "a" * 64
    (cache / f"{key}.json").write_text("{}", encoding="utf-8")
    original_probe = evidence._check_outside_git

    def move_during_probe(path: Path) -> None:
        original_probe(path)
        if path == cache:
            cache.rename(repo / "moved")
            cache.symlink_to(repo, target_is_directory=True)

    monkeypatch.setattr(evidence, "_check_outside_git", move_during_probe)
    with pytest.raises(evidence.BenchmarkSecurityError, match="directory_drift"):
        evidence.lookup_cached_arm_result(
            cache, key, provenance=evidence.CheckoutProvenance(commit_sha="b" * 40, is_dirty=False)
        )


def test_evidence_rejects_move_during_git_probe_before_mkdir(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    parent = tmp_path / "outside"
    parent.mkdir(mode=0o700)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    original = evidence._check_outside_git

    def move(path: Path) -> None:
        original(path)
        if path == parent:
            parent.rename(repo / "moved")
            parent.symlink_to(repo, target_is_directory=True)

    monkeypatch.setattr(evidence, "_check_outside_git", move)
    with pytest.raises(evidence.BenchmarkSecurityError, match="directory_drift"):
        evidence.validate_evidence_directory(parent / "new")
    assert not (repo / "moved" / "new").exists()


def test_temp_open_move_prevents_payload_write(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    destination = tmp_path / "destination"
    evidence.validate_evidence_directory(destination)
    original_open = os.open
    original_fdopen = os.fdopen
    wrote: list[bytes] = []

    def move(path: object, flags: int, *args: object, **kwargs: object) -> int:
        fd = original_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]
        if isinstance(path, str) and path.startswith(".tmp_"):
            destination.rename(tmp_path / "moved")
        return fd

    class TrackingHandle:
        def __init__(self, fd: int) -> None:
            self.handle = original_fdopen(fd, "wb")

        def __enter__(self) -> TrackingHandle:
            return self

        def __exit__(self, *args: object) -> None:
            self.handle.close()

        def fileno(self) -> int:
            return self.handle.fileno()

        def write(self, payload: bytes) -> int:
            wrote.append(payload)
            return self.handle.write(payload)

        def flush(self) -> None:
            self.handle.flush()

    monkeypatch.setattr(os, "open", move)
    monkeypatch.setattr(os, "fdopen", lambda fd, mode: TrackingHandle(fd))
    with pytest.raises(evidence.BenchmarkSecurityError, match="directory_drift"):
        evidence._atomic_write_private_json(destination / "result.json", b"private", allow_overwrite=False)
    assert wrote == []
    assert not list((tmp_path / "moved").iterdir())


def test_evidence_restrictive_umask_produces_private_result(tmp_path: object) -> None:
    import os
    import stat
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    destination = tmp_path / "private"
    evidence.validate_evidence_directory(destination)
    previous = os.umask(0o777)
    try:
        result = evidence._atomic_write_private_json(destination / "result.json", b"{}", allow_overwrite=False)
    finally:
        os.umask(previous)
    assert stat.S_IMODE(result.stat().st_mode) == 0o600
    assert result.read_bytes() == b"{}"


def test_temp_replacement_during_fsync_is_rejected_without_deleting_replacement(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    destination = tmp_path / "destination"
    evidence.validate_evidence_directory(destination)
    original_fsync = os.fsync
    replacements: list[Path] = []

    def replace_source(fd: int) -> None:
        original_fsync(fd)
        source = next(destination.glob(".tmp_*.json"))
        source.rename(destination / "moved_source")
        source.write_bytes(b"replacement")
        replacements.append(source)

    monkeypatch.setattr(os, "fsync", replace_source)
    with pytest.raises(evidence.BenchmarkSecurityError, match="unsafe_temp_file"):
        evidence._atomic_write_private_json(destination / "result.json", b"{}", allow_overwrite=False)
    assert not (destination / "result.json").exists()
    assert replacements[0].read_bytes() == b"replacement"


def test_temp_descriptor_stays_open_until_publication(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    destination = tmp_path / "destination"
    evidence.validate_evidence_directory(destination)
    original_fsync = os.fsync
    original_link = os.link
    opened: list[int] = []

    def capture_fd(fd: int) -> None:
        original_fsync(fd)
        opened.append(fd)

    def verify_open(*args: object, **kwargs: object) -> None:
        assert len(opened) == 1
        os.fstat(opened[0])
        original_link(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "fsync", capture_fd)
    monkeypatch.setattr(os, "link", verify_open)
    result = evidence._atomic_write_private_json(destination / "result.json", b"{}", allow_overwrite=False)
    assert result.read_bytes() == b"{}"


def test_evidence_rejects_special_directory_mode(tmp_path: object) -> None:
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    directory.chmod(0o1700)
    with pytest.raises(evidence.BenchmarkSecurityError, match="unsafe_directory_mode"):
        evidence.validate_evidence_directory(directory)


def test_fdopen_failure_removes_temporary_file(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    destination = tmp_path / "destination"
    evidence.validate_evidence_directory(destination)

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("synthetic failure")

    monkeypatch.setattr(os, "fdopen", fail)
    with pytest.raises(evidence.BenchmarkPersistenceError, match="atomic_publish_failed"):
        evidence._atomic_write_private_json(destination / "result.json", b"{}", allow_overwrite=False)
    assert not list(destination.iterdir())


def test_cache_fifo_is_a_nonblocking_miss(tmp_path: object) -> None:
    import os
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    cache = tmp_path / "cache"
    evidence.validate_evidence_directory(cache)
    key = "a" * 64
    os.mkfifo(cache / f"{key}.json", 0o600)
    assert evidence.lookup_cached_arm_result(
        cache, key, provenance=evidence.CheckoutProvenance(commit_sha="b" * 40, is_dirty=False)
    ) is None


def test_sticky_ancestor_accepts_trusted_child_and_rejects_untrusted(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    sticky = tmp_path / "sticky"
    sticky.mkdir()
    sticky.chmod(0o1777)
    child = sticky / "child"
    child.mkdir(mode=0o700)
    assert evidence.validate_evidence_directory(child) == child
    target_inode = child.stat().st_ino
    original_fstat = os.fstat

    def untrusted(fd: int) -> os.stat_result:
        result = original_fstat(fd)
        if result.st_ino == target_inode:
            values = list(result)
            values[4] = os.geteuid() + 10000
            return os.stat_result(values)
        return result

    monkeypatch.setattr(os, "fstat", untrusted)
    with pytest.raises(evidence.BenchmarkSecurityError, match="unsafe_ancestor"):
        evidence.validate_evidence_directory(child / "missing")
    assert not (child / "missing").exists()


def test_git_indeterminate_probe_fails_closed(tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)

    def indeterminate(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(args=[], returncode=128, stdout=b"", stderr=b"other failure")

    monkeypatch.setattr(subprocess, "run", indeterminate)
    with pytest.raises(evidence.BenchmarkSecurityError, match="git_probe_indeterminate"):
        evidence.validate_evidence_directory(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


def test_evidence_rejects_real_linked_worktree(tmp_path: object) -> None:
    import os
    import subprocess
    from pathlib import Path

    from job_automation import extraction_benchmark_evidence as evidence

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    linked = tmp_path / "linked"
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(linked)], cwd=repo, env=env, check=True, capture_output=True
    )
    with pytest.raises(evidence.BenchmarkSecurityError, match="in_git_destination_rejected"):
        evidence.validate_evidence_directory(linked / "missing")
    assert not (linked / "missing").exists()


def test_cli_offline_end_to_end_reveals_and_saves_complete_evidence(tmp_path: object) -> None:
    import io
    import random
    from pathlib import Path

    from job_automation.extraction_benchmark_cli import main
    from job_automation.extraction_benchmark_evidence import ComparisonResultRecord

    assert isinstance(tmp_path, Path)
    repo = tmp_path / "repo"
    _init_synthetic_git_repo(repo)
    out_dir = tmp_path / "e2e_out"
    out, err = io.StringIO(), io.StringIO()
    answers = iter(["1", "2", "3", "4"] + ["3"] * 6)

    exit_code = main(
        [
            "compare",
            "--data-root",
            str(tmp_path / "data"),
            "--model",
            "model-alpha",
            "--no-reasoning",
            "--alternate-model",
            "model-beta",
            "--alternate-reasoning",
            "--save-dir",
            str(out_dir),
        ],
        arm_port_factory=lambda cfg, _arm: _make_fake_port_for_all_held_out(cfg.model_extract),  # type: ignore[arg-type,return-value]
        input_fn=lambda _p: next(answers),
        output_stream=out,
        error_stream=err,
        repo_root=repo,
        rng=random.Random(13),
        terminal_width=90,
    )
    assert exit_code == 0, err.getvalue()
    assert "=== Comparison Reveal ===" in out.getvalue()
    saved_files = list(out_dir.glob("*.json"))
    assert len(saved_files) == 1
    parsed = ComparisonResultRecord.model_validate_json(saved_files[0].read_text(encoding="utf-8"))
    assert parsed.arms["arm_1"].requested_model == "model-alpha"
    assert parsed.arms["arm_1"].ollama_reasoning is False
    assert parsed.arms["arm_2"].requested_model == "model-beta"
    assert parsed.arms["arm_2"].ollama_reasoning is True
    assert len(parsed.measurements) == 20
