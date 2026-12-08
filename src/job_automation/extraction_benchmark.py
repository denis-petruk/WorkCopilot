"""Stage 01 extraction benchmark loader, model-boundary observer, and sequential runner."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.resources
import json
import re
import time
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from job_automation.candidate.intake_contracts import ExtractedResume
from job_automation.candidate.privacy import sanitize_redacted_values
from job_automation.config import AppSettings
from job_automation.extraction_benchmark_facts import (
    BenchmarkCaseBundle,
    BenchmarkCaseRecord,
    FactualScoreSummary,
    JobRequirementsLike,
    score_job_requirements_extraction,
    score_resume_extraction,
)
from job_automation.infrastructure.llm.job_inference import (
    JOB_REQUIREMENTS_VERSION,
    JobRequirementsDTO,
    LLMJobRequirementsExtractor,
)
from job_automation.infrastructure.llm.resume_parser import (
    RESUME_EXTRACTION_VERSION,
    LLMResumeParser,
    ResumeExtraction,
)
from job_automation.jobs.contracts import (
    IncompleteJobRequirements,
    InvalidJobRequirements,
    JobDescriptionTooLarge,
    JobExtractionInput,
)
from job_automation.jobs.models import JobDescription, JobRequirements, JobSourceKey
from job_automation.shared.errors import DomainError, EmptyDocumentError
from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMError,
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
)

BENCHMARK_WORKFLOW_ID = "stage-01-extraction-baseline-v1"
BATCH_MODE_SINGLE_CALL: Literal["single_call_document_batch"] = "single_call_document_batch"
RESUME_VALIDATOR_ID = f"llm-resume-parser:{RESUME_EXTRACTION_VERSION}"
JOB_VALIDATOR_ID = f"llm-job-requirements-exact-quote:{JOB_REQUIREMENTS_VERSION}"

RetryStrategy = Literal["full_retry_delivered", "single_attempt_delivered", "selective_retry"]
ResultCacheStatus = Literal["fresh_inference", "result_cache_hit"]
AttemptStatus = Literal["succeeded", "failed", "cancelled"]
PhaseStatus = Literal[
    "not_invoked",
    "scored",
    "exact_empty_match",
    "provisional_needs_review",
    "unscorable_schema_error",
    "failed_pre_inference",
    "failed_lock_timeout",
    "failed_validation",
    "failed_provider",
]

_SAFE_REVISION_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class BenchmarkSetupError(DomainError):
    """Typed fail-closed setup error raised before any model invocation."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)


class LoadedCaseBundle(_StrictModel):
    bundle: BenchmarkCaseBundle
    bundle_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ArmSettingsSnapshot(_StrictModel):
    arm_id: str = Field(min_length=1)
    requested_model: str = Field(min_length=1)
    returned_models: tuple[str, ...] = ()
    model_artifact_version: str | None = None
    ollama_reasoning: bool
    ollama_temperature: float
    llm_num_ctx: int = Field(ge=1)
    resume_max_tokens: int = Field(ge=1)
    job_max_tokens: int = Field(ge=1)
    llm_timeout_s: float = Field(gt=0)
    resume_max_chars: int = Field(ge=1)
    resume_max_retries: int = Field(ge=0)
    job_max_chars: int = Field(ge=1)
    seed: int | None = None


class AttemptRecord(_StrictModel):
    attempt_index: int = Field(ge=1)
    status: AttemptStatus
    duration_ms: float = Field(ge=0.0)
    output_budget: int = Field(ge=1)
    safe_error_code: str | None
    returned_model: str | None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    cached_prompt_tokens: int | None = Field(default=None, ge=0)
    schema_name: str = Field(min_length=1)
    schema_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PhaseMeasurement(_StrictModel):
    phase: Literal["first_response", "final_result"]
    status: PhaseStatus
    safe_error_code: str | None
    score: FactualScoreSummary
    safe_output_projection: dict[str, object] | None


class CaseArmMeasurement(_StrictModel):
    case_id: str = Field(min_length=1)
    case_revision: int = Field(gt=0)
    case_kind: Literal["resume", "job_requirements"]
    arm_id: str = Field(min_length=1)
    cache_status: ResultCacheStatus
    batch_mode: Literal["single_call_document_batch"] = BATCH_MODE_SINGLE_CALL
    retry_strategy: RetryStrategy
    prompt_version: str = Field(min_length=1)
    wire_schema_name: str = Field(min_length=1)
    wire_schema_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    domain_schema_version: int | None
    validator_id: str = Field(min_length=1)
    dispatched_calls: int = Field(ge=0)
    total_elapsed_ms: float = Field(ge=0.0)
    attempts: tuple[AttemptRecord, ...]
    first_response: PhaseMeasurement
    final_result: PhaseMeasurement
    trace_event_count: int = Field(ge=0)


class PhaseAggregateStats(_StrictModel):
    total_cases: int = Field(ge=0)
    scored_cases: int = Field(ge=0)
    exact_empty_cases: int = Field(ge=0)
    needs_review_cases: int = Field(ge=0)
    unavailable_cases: int = Field(ge=0)
    mean_accuracy: float | None = Field(default=None, ge=0.0, le=1.0)


def canonical_schema_sha256(schema: type[BaseModel]) -> str:
    """Compute canonical SHA-256 digest of a Pydantic model's JSON schema."""
    encoded = json.dumps(schema.model_json_schema(), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_packaged_bundle(
    dataset_revision: str,
    *,
    required_split: Literal["held_out", "tuning"] = "held_out",
) -> LoadedCaseBundle:
    """Load and validate a packaged synthetic benchmark bundle before any model call."""
    if not _SAFE_REVISION_RE.fullmatch(dataset_revision) or ".." in dataset_revision:
        raise BenchmarkSetupError("benchmark:invalid_dataset")
    resource = importlib.resources.files("job_automation").joinpath(
        "benchmark_cases", f"{dataset_revision}.json"
    )
    try:
        raw_bytes = resource.read_bytes()
    except (FileNotFoundError, IsADirectoryError, OSError):
        raise BenchmarkSetupError("benchmark:invalid_dataset") from None
    bundle_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        bundle = BenchmarkCaseBundle.model_validate_json(raw_bytes)
    except (ValidationError, ValueError):
        raise BenchmarkSetupError("benchmark:invalid_dataset") from None
    if bundle.dataset_revision != dataset_revision or bundle.split != required_split:
        raise BenchmarkSetupError("benchmark:invalid_dataset")
    return LoadedCaseBundle(bundle=bundle, bundle_sha256=bundle_sha256)


def _classify_exception_code(exc: Exception) -> str:
    if isinstance(exc, LLMTimeout):
        return "timeout"
    if isinstance(exc, (LLMSchemaError, ValidationError)):
        return "schema_validation"
    if isinstance(exc, LLMContextOverflow):
        return "context_limit"
    if isinstance(exc, LLMUnsupportedCapability):
        return "model_unavailable"
    if isinstance(exc, LLMError):
        return "provider_error"
    return "unexpected_error"


class CountingLLMPort(LLMPort):
    """Per-(case, arm) model-boundary observer counting dispatched calls and recording attempts."""

    def __init__(self, inner: LLMPort, *, record_requests: bool = False) -> None:
        self._inner = inner
        self._record_requests = record_requests
        self.dispatched_calls: int = 0
        self.attempts: list[AttemptRecord] = []
        self.recorded_requests: list[LLMRequest] = []
        self.first_parsed: BaseModel | None = None
        self.first_attempt_status: Literal[
            "not_invoked", "parsed", "unscorable_schema_error", "provider_error"
        ] = "not_invoked"
        self.first_error_code: str | None = None

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        self.dispatched_calls += 1
        attempt_index = self.dispatched_calls
        if self._record_requests:
            self.recorded_requests.append(request)
        started = time.monotonic()
        output_budget = request.max_tokens
        schema_name = schema.__name__
        schema_digest = canonical_schema_sha256(schema)
        try:
            result = await self._inner.invoke(request, schema)
        except (asyncio.CancelledError, LLMCancelled):
            elapsed_ms = max(0.0, round((time.monotonic() - started) * 1000.0, 3))
            self.attempts.append(
                AttemptRecord(
                    attempt_index=attempt_index,
                    status="cancelled",
                    duration_ms=elapsed_ms,
                    output_budget=output_budget,
                    safe_error_code="cancelled",
                    returned_model=None,
                    schema_name=schema_name,
                    schema_sha256=schema_digest,
                )
            )
            if attempt_index == 1:
                self.first_attempt_status = "provider_error"
                self.first_error_code = "cancelled"
            raise
        except Exception as exc:
            elapsed_ms = max(0.0, round((time.monotonic() - started) * 1000.0, 3))
            safe_code = _classify_exception_code(exc)
            self.attempts.append(
                AttemptRecord(
                    attempt_index=attempt_index,
                    status="failed",
                    duration_ms=elapsed_ms,
                    output_budget=output_budget,
                    safe_error_code=safe_code,
                    returned_model=None,
                    schema_name=schema_name,
                    schema_sha256=schema_digest,
                )
            )
            if attempt_index == 1:
                self.first_attempt_status = (
                    "unscorable_schema_error"
                    if isinstance(exc, (LLMSchemaError, ValidationError))
                    else "provider_error"
                )
                self.first_error_code = safe_code
            raise
        elapsed_ms = max(0.0, round((time.monotonic() - started) * 1000.0, 3))
        if attempt_index == 1:
            self.first_parsed = result.parsed
            self.first_attempt_status = "parsed"
        cached_prompt = (
            result.usage.cached_prompt_tokens if result.usage.cached_tokens_available else None
        )
        self.attempts.append(
            AttemptRecord(
                attempt_index=attempt_index,
                status="succeeded",
                duration_ms=elapsed_ms,
                output_budget=output_budget,
                safe_error_code=None,
                returned_model=result.model_name,
                prompt_tokens=result.usage.prompt_tokens,
                completion_tokens=result.usage.completion_tokens,
                cached_prompt_tokens=cached_prompt,
                schema_name=schema_name,
                schema_sha256=schema_digest,
            )
        )
        return result


def build_arm_settings_snapshot(
    arm_id: str,
    settings: AppSettings,
    *,
    returned_models: Sequence[str] = (),
    model_artifact_version: str | None = None,
    seed: int | None = None,
) -> ArmSettingsSnapshot:
    """Build a strict snapshot of operator-configured arm settings."""
    return ArmSettingsSnapshot(
        arm_id=arm_id,
        requested_model=settings.model_extract.strip() or "local-extract",
        returned_models=tuple(dict.fromkeys(m for m in returned_models if m)),
        model_artifact_version=model_artifact_version,
        ollama_reasoning=settings.ollama_reasoning,
        ollama_temperature=settings.ollama_temperature,
        llm_num_ctx=settings.llm_num_ctx,
        resume_max_tokens=settings.ollama_num_predict,
        job_max_tokens=settings.job_extraction_max_tokens,
        llm_timeout_s=settings.llm_timeout_s,
        resume_max_chars=settings.max_extract_chars,
        resume_max_retries=settings.max_extract_retries,
        job_max_chars=settings.max_job_model_chars,
        seed=seed,
    )


def project_safe_resume_output(output: ExtractedResume | None) -> dict[str, object] | None:
    """Project an ExtractedResume into a compact, display-safe JSON dictionary."""
    if output is None:
        return None
    return {
        "experience": [
            {
                "company": exp.company,
                "title": exp.title,
                "start_date": exp.start_date,
                "end_date": exp.end_date,
                "highlights": list(exp.highlights or ()),
            }
            for exp in (output.experience or ())
        ],
        "education": [
            {
                "institution": edu.institution,
                "credential": edu.credential,
                "program": edu.program,
            }
            for edu in (output.education or ())
        ],
        "credentials": [
            {"name": cred.name, "issuer": cred.issuer, "date": cred.date}
            for cred in (output.credentials or ())
        ],
        "skills": [skill.name for skill in (output.skills or ())],
    }


def project_safe_job_output(output: JobRequirementsLike | None) -> dict[str, object] | None:
    """Project JobRequirements or JobRequirementsDTO into a compact, display-safe JSON dictionary."""
    if output is None:
        return None
    return {
        "coverage": output.coverage,
        "administrative": [
            {
                "kind": item.kind,
                "value": item.value,
                "country_code": item.country_code,
                "importance": item.importance,
            }
            for item in output.administrative
        ],
        "professional": [
            {
                "operator": group.operator,
                "importance": group.importance,
                "terms": [
                    {
                        "kind": term.kind,
                        "name": term.name,
                        "minimum_years": (
                            float(term.minimum_years) if term.minimum_years is not None else None
                        ),
                    }
                    for term in group.terms
                ],
            }
            for group in output.professional
        ],
        "experience": [
            {
                "kind": exp.kind,
                "subject": exp.subject,
                "minimum_years": float(exp.minimum_years) if exp.minimum_years is not None else None,
                "importance": exp.importance,
            }
            for exp in output.experience
        ],
    }


def _status_from_score(score: FactualScoreSummary) -> PhaseStatus:
    if score.status == "exact_empty_match":
        return "exact_empty_match"
    if score.status == "provisional_needs_review":
        return "provisional_needs_review"
    if score.status == "scored":
        return "scored"
    return "failed_provider"


def _build_first_resume_phase(
    case: BenchmarkCaseRecord,
    observer: CountingLLMPort,
) -> PhaseMeasurement:
    if observer.dispatched_calls == 0:
        return PhaseMeasurement(
            phase="first_response",
            status="not_invoked",
            safe_error_code=None,
            score=score_resume_extraction(case, None),
            safe_output_projection=None,
        )
    if observer.first_attempt_status == "parsed" and isinstance(observer.first_parsed, ResumeExtraction):
        raw = observer.first_parsed.model_dump(exclude_unset=True, exclude={"complete"})
        try:
            extracted = ExtractedResume.model_validate(sanitize_redacted_values(raw))
        except ValidationError:
            return PhaseMeasurement(
                phase="first_response",
                status="unscorable_schema_error",
                safe_error_code="schema_validation",
                score=score_resume_extraction(case, None),
                safe_output_projection=None,
            )
        score = score_resume_extraction(case, extracted)
        return PhaseMeasurement(
            phase="first_response",
            status=_status_from_score(score),
            safe_error_code=None,
            score=score,
            safe_output_projection=project_safe_resume_output(extracted),
        )
    if observer.first_attempt_status == "unscorable_schema_error":
        return PhaseMeasurement(
            phase="first_response",
            status="unscorable_schema_error",
            safe_error_code=observer.first_error_code or "schema_validation",
            score=score_resume_extraction(case, None),
            safe_output_projection=None,
        )
    return PhaseMeasurement(
        phase="first_response",
        status="failed_provider",
        safe_error_code=observer.first_error_code or "provider_error",
        score=score_resume_extraction(case, None),
        safe_output_projection=None,
    )


def _build_first_job_phase(
    case: BenchmarkCaseRecord,
    observer: CountingLLMPort,
) -> PhaseMeasurement:
    if observer.dispatched_calls == 0:
        return PhaseMeasurement(
            phase="first_response",
            status="not_invoked",
            safe_error_code=None,
            score=score_job_requirements_extraction(case, None),
            safe_output_projection=None,
        )
    if observer.first_attempt_status == "parsed" and isinstance(observer.first_parsed, JobRequirementsDTO):
        score = score_job_requirements_extraction(case, observer.first_parsed)
        return PhaseMeasurement(
            phase="first_response",
            status=_status_from_score(score),
            safe_error_code=None,
            score=score,
            safe_output_projection=project_safe_job_output(observer.first_parsed),
        )
    if observer.first_attempt_status == "unscorable_schema_error":
        return PhaseMeasurement(
            phase="first_response",
            status="unscorable_schema_error",
            safe_error_code=observer.first_error_code or "schema_validation",
            score=score_job_requirements_extraction(case, None),
            safe_output_projection=None,
        )
    return PhaseMeasurement(
        phase="first_response",
        status="failed_provider",
        safe_error_code=observer.first_error_code or "provider_error",
        score=score_job_requirements_extraction(case, None),
        safe_output_projection=None,
    )


def _classify_final_failure(
    exc: Exception,
    dispatched_calls: int,
) -> tuple[PhaseStatus, str]:
    if dispatched_calls == 0:
        if isinstance(exc, LLMTimeout):
            return "failed_lock_timeout", "lock_timeout"
        if isinstance(exc, (EmptyDocumentError, LLMContextOverflow, JobDescriptionTooLarge)):
            return "failed_pre_inference", _pre_inference_code(exc)
        return "failed_provider", _classify_exception_code(exc)
    if isinstance(exc, (InvalidJobRequirements, IncompleteJobRequirements)):
        code = (
            "incomplete_requirements"
            if isinstance(exc, IncompleteJobRequirements)
            else "invalid_requirements"
        )
        return "failed_validation", code
    if isinstance(exc, (LLMSchemaError, ValidationError)):
        return "unscorable_schema_error", "schema_validation"
    return "failed_provider", _classify_exception_code(exc)


def _pre_inference_code(exc: Exception) -> str:
    if isinstance(exc, EmptyDocumentError):
        return "empty_document"
    if isinstance(exc, JobDescriptionTooLarge):
        return "description_too_large"
    return "context_limit"


def _make_job_input(case: BenchmarkCaseRecord) -> JobExtractionInput:
    encoded = case.source_text.encode("utf-8")
    source_key = JobSourceKey(provider="indeed", provider_job_id=f"bench-{case.case_id}")
    description = JobDescription(
        source=source_key,
        text=case.source_text,
        sha256=hashlib.sha256(encoded).hexdigest(),
        sanitizer_version=1,
    )
    return JobExtractionInput(
        job_id=f"bench-{case.case_id}",
        job_revision=case.case_revision,
        description=description,
    )


async def run_case_for_arm(
    case: BenchmarkCaseRecord,
    *,
    arm_id: str,
    resume_parser: LLMResumeParser,
    job_extractor: LLMJobRequirementsExtractor,
    observer: CountingLLMPort,
    trace_event_count: int = 0,
    cached_measurement: CaseArmMeasurement | None = None,
) -> CaseArmMeasurement:
    """Execute one synthetic case through the delivered public extractor for a single arm."""
    if cached_measurement is not None:
        return cached_measurement.model_copy(
            update={
                "arm_id": arm_id,
                "cache_status": "result_cache_hit",
                "dispatched_calls": 0,
                "attempts": (),
                "total_elapsed_ms": 0.0,
                "trace_event_count": 0,
            }
        )

    is_resume = case.kind == "resume"
    prompt_version = RESUME_EXTRACTION_VERSION if is_resume else JOB_REQUIREMENTS_VERSION
    wire_schema_cls: type[BaseModel] = ResumeExtraction if is_resume else JobRequirementsDTO
    wire_schema_name = wire_schema_cls.__name__
    wire_schema_sha256 = canonical_schema_sha256(wire_schema_cls)
    domain_schema_version = 3 if is_resume else 1
    validator_id = RESUME_VALIDATOR_ID if is_resume else JOB_VALIDATOR_ID
    retry_strategy: RetryStrategy = (
        "full_retry_delivered" if is_resume else "single_attempt_delivered"
    )

    started = time.monotonic()
    final_resume: ExtractedResume | None = None
    final_job: JobRequirements | None = None
    caught_exc: Exception | None = None

    try:
        if is_resume:
            final_resume = await resume_parser.extract(case.source_text)
        else:
            final_job = await job_extractor.extract(_make_job_input(case))
    except (asyncio.CancelledError, LLMCancelled):
        raise
    except Exception as exc:
        caught_exc = exc

    total_elapsed_ms = max(0.0, round((time.monotonic() - started) * 1000.0, 3))

    if is_resume:
        first_phase = _build_first_resume_phase(case, observer)
        if caught_exc is None and final_resume is not None:
            final_score = score_resume_extraction(case, final_resume)
            final_phase = PhaseMeasurement(
                phase="final_result",
                status=_status_from_score(final_score),
                safe_error_code=None,
                score=final_score,
                safe_output_projection=project_safe_resume_output(final_resume),
            )
        else:
            assert caught_exc is not None
            f_status, f_code = _classify_final_failure(caught_exc, observer.dispatched_calls)
            final_phase = PhaseMeasurement(
                phase="final_result",
                status=f_status,
                safe_error_code=f_code,
                score=score_resume_extraction(case, None),
                safe_output_projection=None,
            )
    else:
        first_phase = _build_first_job_phase(case, observer)
        if caught_exc is None and final_job is not None:
            final_score = score_job_requirements_extraction(case, final_job)
            final_phase = PhaseMeasurement(
                phase="final_result",
                status=_status_from_score(final_score),
                safe_error_code=None,
                score=final_score,
                safe_output_projection=project_safe_job_output(final_job),
            )
        else:
            assert caught_exc is not None
            f_status, f_code = _classify_final_failure(caught_exc, observer.dispatched_calls)
            final_phase = PhaseMeasurement(
                phase="final_result",
                status=f_status,
                safe_error_code=f_code,
                score=score_job_requirements_extraction(case, None),
                safe_output_projection=None,
            )

    return CaseArmMeasurement(
        case_id=case.case_id,
        case_revision=case.case_revision,
        case_kind=case.kind,
        arm_id=arm_id,
        cache_status="fresh_inference",
        batch_mode=BATCH_MODE_SINGLE_CALL,
        retry_strategy=retry_strategy,
        prompt_version=prompt_version,
        wire_schema_name=wire_schema_name,
        wire_schema_sha256=wire_schema_sha256,
        domain_schema_version=domain_schema_version,
        validator_id=validator_id,
        dispatched_calls=observer.dispatched_calls,
        total_elapsed_ms=total_elapsed_ms,
        attempts=tuple(observer.attempts),
        first_response=first_phase,
        final_result=final_phase,
        trace_event_count=trace_event_count,
    )


def aggregate_phase_stats(
    measurements: Sequence[CaseArmMeasurement],
    phase: Literal["first_response", "final_result"],
) -> PhaseAggregateStats:
    """Compute aggregate factual accuracy counts across a sequence of case-arm measurements."""
    scored_values: list[float] = []
    scored_cases = 0
    exact_empty_cases = 0
    needs_review_cases = 0
    unavailable_cases = 0
    for item in measurements:
        phase_result = item.first_response if phase == "first_response" else item.final_result
        score = phase_result.score
        if score.status == "scored":
            scored_cases += 1
            if score.accuracy is not None:
                scored_values.append(score.accuracy)
        elif score.status == "exact_empty_match":
            exact_empty_cases += 1
        elif score.status == "provisional_needs_review":
            needs_review_cases += 1
            if score.accuracy is not None:
                scored_values.append(score.accuracy)
        else:
            unavailable_cases += 1
    mean_accuracy = (
        round(sum(scored_values) / len(scored_values), 6) if scored_values else None
    )
    return PhaseAggregateStats(
        total_cases=len(measurements),
        scored_cases=scored_cases,
        exact_empty_cases=exact_empty_cases,
        needs_review_cases=needs_review_cases,
        unavailable_cases=unavailable_cases,
        mean_accuracy=mean_accuracy,
    )


__all__ = [
    "BENCHMARK_WORKFLOW_ID",
    "BATCH_MODE_SINGLE_CALL",
    "RESUME_VALIDATOR_ID",
    "JOB_VALIDATOR_ID",
    "RetryStrategy",
    "ResultCacheStatus",
    "AttemptStatus",
    "PhaseStatus",
    "BenchmarkSetupError",
    "LoadedCaseBundle",
    "ArmSettingsSnapshot",
    "AttemptRecord",
    "PhaseMeasurement",
    "CaseArmMeasurement",
    "PhaseAggregateStats",
    "CountingLLMPort",
    "canonical_schema_sha256",
    "load_packaged_bundle",
    "build_arm_settings_snapshot",
    "project_safe_resume_output",
    "project_safe_job_output",
    "run_case_for_arm",
    "aggregate_phase_stats",
]
