"""JA-01 metadata-only event contract and best-effort process-local publication."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Annotated, Any, Literal, Protocol
from uuid import uuid4

from pydantic import (
    UUID4,
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from job_automation.shared.errors import DomainError, PersistenceError
from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
    ModelRole,
)

WorkflowName = Literal["inference", "candidate_intake", "skill_catalog", "job_search"]
NodeName = Literal[
    "invoke",
    "decode_resume",
    "extract_resume",
    "recover_sections",
    "propose_skill_relations",
    "extract_job_requirements",
]
RUN_TRACE: ContextVar[tuple[str, str] | None] = ContextVar("run_trace", default=None)
"""(graph node, run id) set by the run graph around a node's port call; ids only, never field values."""


RUN_TRACE_KEYS: ContextVar[Mapping[str, str | bool | int] | None] = ContextVar("run_trace_keys", default=None)
"""Extra run-context keys (S35 D2): enum, bool and int values only; never a host, URL, label or field value."""
_RUN_TRACE_ALLOWED = frozenset({"form_site_kind", "posting_ordinal"})  # only keys some run node actually sets
DRAFT_RETRY: ContextVar[bool] = ContextVar("draft_retry", default=False)
"""Set only around the tailoring draft's single retry: its dispatch spends the posting's retry slot, not one of 4."""
_ENUM_VALUE = re.compile(r"[a-z][a-z_]{0,31}")


@contextmanager
def run_trace(node: str, run_id: str, keys: Mapping[str, str | bool | int]) -> Iterator[None]:
    """Attribute the model calls made inside the block to a graph node of a run."""
    context, extra = RUN_TRACE.set((node, run_id)), RUN_TRACE_KEYS.set(keys)
    try:
        yield
    finally:
        RUN_TRACE_KEYS.reset(extra)
        RUN_TRACE.reset(context)


def run_trace_fields() -> dict[str, str | bool | int]:
    """The ``node`` and ``run_id`` row fields of the active run context plus its safe enum/bool/int keys."""
    ctx = RUN_TRACE.get()
    fields: dict[str, str | bool | int] = {} if ctx is None else {"node": ctx[0], "run_id": ctx[1]}
    for name, value in (RUN_TRACE_KEYS.get() or {}).items():
        if name == "posting_ordinal" and (type(value) is not int or not 1 <= value <= 3):
            continue
        if name not in _RUN_TRACE_ALLOWED:
            continue
        if isinstance(value, bool | int) or (isinstance(value, str) and _ENUM_VALUE.fullmatch(value)):
            fields[name] = value
    return fields


class AttemptBoundaryError(DomainError):
    """Stop the run; this is neither a retryable model error nor a document-quality failure."""


class PostingAttempts:
    """Dispatch ledger shared by both NVIDIA roles in one bounded document run."""

    def __init__(self, run_id: str, limit: int, record: Callable[[dict[str, Any]], None]) -> None:
        if type(limit) is not int or not 1 <= limit <= 3:
            raise ValueError("run:invalid_attempt_cohort")
        self.run_id = run_id
        self.counts = [0] * limit  # regular dispatches, at most 4 per posting
        self.retries = [0] * limit  # the draft retry's slot, at most 1 per posting and outside the 4
        self._record = record
        self._lock = Lock()

    def charge(self) -> None:
        context = RUN_TRACE.get()
        ordinal = (RUN_TRACE_KEYS.get() or {}).get("posting_ordinal")
        if (context not in (("extract", self.run_id), ("tailor", self.run_id))
                or type(ordinal) is not int or not 1 <= ordinal <= len(self.counts)):
            raise AttemptBoundaryError("run:attempt_unattributed")
        index, retry = ordinal - 1, DRAFT_RETRY.get()
        with self._lock:
            if (self.retries[index] >= 1) if retry else (self.counts[index] >= 4):
                raise AttemptBoundaryError("run:posting_attempt_limit")
            try:
                self._record({
                    "event": "model.dispatch", "provider": "nvidia", "run_id": self.run_id,
                    "node": context[0], "posting_ordinal": ordinal,
                    "attempt": self.counts[index] + self.retries[index] + 1,
                })
            except (OSError, PersistenceError):
                raise AttemptBoundaryError("run:attempt_trace_unavailable") from None
            if retry:
                self.retries[index] += 1
            else:
                self.counts[index] += 1


ErrorCode = Literal[
    "transport", "timeout", "model_unavailable", "malformed_response", "schema_validation",
    "business_validation", "context_limit", "cancelled", "unknown",
    "resume:output_limit_reached", "resume:token_usage_missing", "resume:invalid_structure",
]
SchemaId = Literal[
    "unregistered",
    "ResumeExtraction",
    "ResumeSectionRecovery",
    "SkillRelationProposal",
    "JobRequirements",
    "JobModel",
]
PromptId = Literal[
    "unregistered",
    "candidate.extract",
    "candidate.recover",
    "skills.propose_relations",
    "jobs.extract_requirements",
]

Positive = Annotated[int, Field(gt=0)]
Nonnegative = Annotated[int, Field(ge=0)]
SafeMetadataText = Annotated[str, StringConstraints(min_length=1, max_length=128)]

_MODEL_TAG_PATTERN = re.compile(
    r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?(?::[A-Za-z0-9._-]+)?$"
)

_SCHEMA_PROMPTS: dict[str, tuple[SchemaId, PromptId]] = {
    "ResumeExtraction": ("ResumeExtraction", "candidate.extract"),
    "ResumeSectionRecovery": ("ResumeSectionRecovery", "candidate.recover"),
    "SkillRelationProposal": ("SkillRelationProposal", "skills.propose_relations"),
    "JobRequirements": ("JobRequirements", "jobs.extract_requirements"),
    "JobModel": ("JobModel", "jobs.extract_requirements"),
}


def _is_valid_model_tag(value: object) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= 128) or ".." in value:
        return False
    if _MODEL_TAG_PATTERN.fullmatch(value) is None:
        return False
    base = value.split(":", 1)[0]
    return not any(seg in {".", ".."} for seg in base.split("/"))


def _validate_model_tag(value: str) -> str:
    if not _is_valid_model_tag(value):
        raise ValueError("invalid model identifier")
    return value


def _matches_requested_model(requested: str, returned: str) -> bool:
    return requested == returned != "unavailable"


ModelTag = Annotated[str, StringConstraints(min_length=1, max_length=128), AfterValidator(_validate_model_tag)]
ModelIdentifier = ModelTag | Literal["unavailable"]


def safe_model_identifier(configured: str) -> ModelIdentifier:
    """Validate Ollama model tags with strict regex constraints; mask invalid inputs."""
    return configured if _is_valid_model_tag(configured) else "unavailable"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class TraceContext(_StrictModel):
    trace_id: UUID4
    span_id: UUID4
    parent_span_id: UUID4 | None
    span_kind: Literal["stage", "inference"]
    workflow_name: WorkflowName
    node_name: NodeName | None

    @model_validator(mode="after")
    def _check_span_relationships(self) -> TraceContext:
        if self.parent_span_id == self.span_id:
            raise ValueError("a span cannot be its own parent")
        if self.span_kind == "inference" and self.parent_span_id is None:
            raise ValueError("an inference span requires a parent stage")
        return self


class RequestedOptions(_StrictModel):
    temperature: Annotated[float, Field(allow_inf_nan=False)] | None = None
    num_ctx: Positive | None = None
    num_predict: Positive | None = None
    timeout_ms: Positive | None = None
    seed: int | None = None


class Identity(_StrictModel):
    provider: Literal["ollama"] = "ollama"
    model_role: ModelRole
    requested_model: ModelIdentifier
    returned_model: ModelTag | None = None
    prompt_id: PromptId
    prompt_version: SafeMetadataText | None = None
    schema_id: SchemaId
    requested_options: RequestedOptions

    @model_validator(mode="after")
    def _screen_model_metadata(self) -> Identity:
        if self.returned_model is not None and not _matches_requested_model(
            self.requested_model, self.returned_model
        ):
            raise ValueError("unverified returned model identifier")
        return self


class InferenceMetrics(_StrictModel):
    total_duration_ns: Nonnegative | None = None
    load_duration_ns: Nonnegative | None = None
    prompt_eval_count: Nonnegative | None = None
    prompt_eval_duration_ns: Nonnegative | None = None
    eval_count: Nonnegative | None = None
    eval_duration_ns: Nonnegative | None = None
    client_elapsed_ns: Nonnegative | None = None
    ttft_ns: Nonnegative | None = None
    requirements_n: Nonnegative | None = None
    duties_n: Nonnegative | None = None
    unverified_dropped: Nonnegative | None = None
    duties_capped: Nonnegative | None = None
    qualification_dropped: Nonnegative | None = None
    non_skill_n: Nonnegative | None = None
    generic_dropped: Nonnegative | None = None
    domain_moved: Nonnegative | None = None
    preferred_moved: Nonnegative | None = None
    footer_dropped: Nonnegative | None = None
    sponsorship_reset: Nonnegative | None = None
    keyword_recalled: Nonnegative | None = None


class TraceError(_StrictModel):
    code: ErrorCode


class _CancelledError(TraceError):
    code: Literal["cancelled"] = "cancelled"


class _Envelope(_StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    event_id: UUID4
    sequence: Positive
    occurred_at_utc: datetime
    context: TraceContext

    @model_validator(mode="after")
    def _check_clock(self) -> _Envelope:
        if self.occurred_at_utc.utcoffset() != timedelta(0):
            raise ValueError("trace timestamps require UTC")
        return self


class _StageEvent(_Envelope):
    @model_validator(mode="after")
    def _check_scope(self) -> _StageEvent:
        if self.context.span_kind != "stage":
            raise ValueError("event and scope kinds differ")
        return self


class StageStarted(_StageEvent):
    event_type: Literal["stage.started", "stage.completed"]


class StageFailed(_StageEvent):
    event_type: Literal["stage.failed"]
    error: TraceError


class StageCancelled(_StageEvent):
    event_type: Literal["stage.cancelled"]
    error: _CancelledError


class _CallEvent(_Envelope):
    call_id: UUID4

    @model_validator(mode="after")
    def _check_scope(self) -> _CallEvent:
        if self.context.span_kind != "inference":
            raise ValueError("call events require inference scope")
        return self


class CallStarted(_CallEvent):
    event_type: Literal["call.started"] = "call.started"
    identity: Identity


class CallCompleted(_CallEvent):
    event_type: Literal["call.completed"] = "call.completed"
    identity: Identity
    metrics: InferenceMetrics


class CallFailed(_CallEvent):
    event_type: Literal["call.failed"] = "call.failed"
    identity: Identity
    error: TraceError
    metrics: InferenceMetrics | None = None
    validation_loc: tuple[str, ...] | None = None
    validation_type: tuple[str, ...] | None = None


class CallCancelled(_CallEvent):
    event_type: Literal["call.cancelled"] = "call.cancelled"
    error: _CancelledError


TraceEvent = Annotated[
    StageStarted | StageFailed | StageCancelled | CallStarted | CallCompleted | CallFailed | CallCancelled,
    Field(discriminator="event_type"),
]
TRACE_EVENT_ADAPTER: TypeAdapter[TraceEvent] = TypeAdapter(TraceEvent)


class TraceSink(Protocol):
    """Bounded synchronous consumer of typed metadata within the app process."""

    def __call__(self, event: TraceEvent, /) -> None: ...


@dataclass
class _Trace:
    trace_id: UUID4 = field(default_factory=uuid4)
    sequence: int = 0
    lock: Lock = field(default_factory=Lock)

    def next_sequence(self) -> int:
        with self.lock:
            self.sequence += 1
            return self.sequence


_current_scope: ContextVar[TraceScope | None] = ContextVar("llm_trace_scope", default=None)
_current_attempt: ContextVar[InferenceAttempt | None] = ContextVar("llm_trace_attempt", default=None)


@dataclass
class TraceScope:
    publisher: TracePublisher
    _trace: _Trace
    context: TraceContext

    def _emit(self, event_type: str, **fields: object) -> None:
        self.publisher._emit(self._trace, self.context, event_type, **fields)


class TracePublisher:
    """One optional sink. Scope, sequence and delivery are independent of app state."""

    def __init__(self, sink: TraceSink | None = None) -> None:
        self._sink = sink

    def capture_stage(self) -> TraceScope | None:
        scope = _current_scope.get()
        if scope is not None and scope.publisher is self:
            return scope
        return None

    def _open_stage(
        self, workflow_name: WorkflowName, node_name: NodeName | None, parent: TraceScope | None
    ) -> TraceScope | None:
        if self._sink is None:
            return None
        try:
            trace = parent._trace if parent is not None else _Trace()
            context = TraceContext(
                trace_id=trace.trace_id, span_id=uuid4(),
                parent_span_id=parent.context.span_id if parent is not None else None,
                span_kind="stage", workflow_name=workflow_name, node_name=node_name,
            )
        except Exception:
            return None
        return TraceScope(self, trace, context)

    @contextmanager
    def scope(
        self,
        workflow_name: WorkflowName,
        node_name: NodeName | None = None,
        *,
        parent: TraceScope | None = None,
    ) -> Iterator[TraceScope | None]:
        parent = parent if parent is not None else self.capture_stage()
        active = self._open_stage(workflow_name, node_name, parent)
        if active is None:
            yield None
            return
        token = _current_scope.set(active)
        active._emit("stage.started")
        error: ErrorCode | None = None
        try:
            yield active
        except (asyncio.CancelledError, LLMCancelled):
            error = "cancelled"
            raise
        except Exception as exc:
            error = _stage_error_code(exc)
            raise
        finally:
            if error is None:
                active._emit("stage.completed")
            else:
                terminal = "cancelled" if error == "cancelled" else "failed"
                active._emit(f"stage.{terminal}", error={"code": error})
            _current_scope.reset(token)

    @contextmanager
    def attempt(self, scope: TraceScope | None) -> Iterator[InferenceAttempt | None]:
        attempt = None
        if scope is not None:
            with contextlib.suppress(Exception):
                context = TraceContext(
                    trace_id=scope.context.trace_id, span_id=uuid4(), parent_span_id=scope.context.span_id,
                    span_kind="inference", workflow_name=scope.context.workflow_name,
                    node_name=scope.context.node_name,
                )
                attempt = InferenceAttempt(scope, context, uuid4())
        token = _current_attempt.set(attempt)
        try:
            yield attempt
        finally:
            _current_attempt.reset(token)

    def _emit(self, trace: _Trace, context: TraceContext, event_type: str, **fields: object) -> None:
        # A sink cannot turn valid inference or persistence into an application failure.
        with contextlib.suppress(Exception, asyncio.CancelledError):
            if self._sink is not None:
                self._sink(TRACE_EVENT_ADAPTER.validate_python({
                    "event_type": event_type, "event_id": uuid4(), "sequence": trace.next_sequence(),
                    "occurred_at_utc": datetime.now(UTC), "context": context, **fields,
                }))  # fmt: skip


_STAGE_ERRORS: tuple[tuple[type[Exception], ErrorCode], ...] = (
    (LLMTimeout, "timeout"),
    (LLMSchemaError, "schema_validation"),
    (LLMContextOverflow, "context_limit"),
    (LLMUnsupportedCapability, "model_unavailable"),
)


def _stage_error_code(error: Exception) -> ErrorCode:
    return next((code for kind, code in _STAGE_ERRORS if isinstance(error, kind)), "unknown")


@dataclass
class InferenceAttempt:
    parent: TraceScope
    context: TraceContext
    call_id: UUID4
    _identity: Identity | None = None
    _terminal: bool = False

    def start(
        self,
        schema_name: str,
        role: ModelRole,
        model: str,
        *,
        prompt_version: str | None = None,
        **options: int | float | None,
    ) -> None:
        with contextlib.suppress(Exception):
            schema_id, prompt_id = _SCHEMA_PROMPTS.get(schema_name, ("unregistered", "unregistered"))
            clean_options = {key: value for key, value in options.items() if value is not None}
            self._identity = Identity(
                model_role=role,
                requested_model=safe_model_identifier(model),
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                schema_id=schema_id,
                requested_options=RequestedOptions.model_validate(clean_options),
            )
            self._emit("call.started", identity=self._identity)

    def complete(self, model: object, metrics: Mapping[str, int | None]) -> None:
        if self._identity is None or self._terminal:
            return
        self._terminal = True
        identity = self._identity
        if (
            type(model) is str
            and _is_valid_model_tag(model)
            and _matches_requested_model(identity.requested_model, model)
        ):
            identity = identity.model_copy(update={"returned_model": model})
        self._emit("call.completed", identity=identity, metrics=dict(metrics))

    def fail(
        self,
        code: ErrorCode,
        *,
        elapsed_ns: int,
        prompt_eval_count: int | None = None,
        eval_count: int | None = None,
        validation_loc: tuple[str, ...] = (),
        validation_type: tuple[str, ...] = (),
    ) -> None:
        if self._identity is None or self._terminal:
            return
        self._terminal = True
        if code == "cancelled":
            self._emit("call.cancelled", error={"code": code})
            return
        metrics = {"client_elapsed_ns": elapsed_ns, "prompt_eval_count": prompt_eval_count, "eval_count": eval_count}
        self._emit(
            "call.failed",
            identity=self._identity,
            error={"code": code},
            metrics={name: value for name, value in metrics.items() if value is not None},
            validation_loc=validation_loc or None,
            validation_type=validation_type or None,
        )

    def _emit(self, event_type: str, **fields: object) -> None:
        self.parent.publisher._emit(
            self.parent._trace, self.context, event_type, call_id=self.call_id, **fields
        )


@contextmanager
def observe_inference(publisher: TracePublisher | None) -> Iterator[InferenceAttempt | None]:
    """Use the queued attempt, or open a standalone SDK observation for direct adapter use."""
    current = _current_attempt.get()
    if current is not None or publisher is None:
        yield current
        return
    parent = publisher.capture_stage()
    if parent is not None and parent.context.span_kind == "stage":
        with publisher.attempt(parent) as attempt:
            yield attempt
        return
    with publisher.scope("inference", "invoke", parent=parent) as scope:
        with publisher.attempt(scope) as attempt:
            yield attempt
