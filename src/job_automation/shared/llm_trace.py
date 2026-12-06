"""JA-01 metadata-only event contract and best-effort process-local publication."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import Context, ContextVar, copy_context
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
    SerializerFunctionWrapHandler,
    StringConstraints,
    TypeAdapter,
    model_serializer,
    model_validator,
)

from job_automation.shared.llm import (
    LLMCancelled,
    LLMContextOverflow,
    LLMSchemaError,
    LLMTimeout,
    LLMUnsupportedCapability,
    ModelRole,
)

WorkflowName = Literal["inference", "candidate_intake"]
NodeName = Literal["invoke", "decode_resume", "extract_resume", "recover_sections"]
Outcome = Literal["completed", "cancelled", "failed", "accepted", "rejected", "fallback", "skipped"]
ErrorCode = Literal[
    "transport", "timeout", "model_unavailable", "malformed_response", "schema_validation",
    "business_validation", "context_limit", "cancelled", "unknown",
]
ArtifactKind = Literal["request", "raw_response", "parsed_output", "transformation", "validation", "persisted_result"]
AggregateType = Literal["candidate"]
PersistenceStatus = Literal["committed", "rejected", "not_attempted"]
SchemaId = Literal["unregistered", "ResumeExtraction", "ResumeSectionRecovery"]
PromptId = Literal["unregistered", "candidate.extract", "candidate.recover"]

Positive = Annotated[int, Field(gt=0)]
Nonnegative = Annotated[int, Field(ge=0)]
RunIdentifier = Annotated[str, StringConstraints(pattern=r"^run-[0-9a-f]{64}-[0-9]+$", max_length=90)]
Sha256Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
SafeMetadataText = Annotated[str, StringConstraints(min_length=1, max_length=128)]
CaptureMode = Literal["metadata_only", "redacted_payload", "full_payload"]
ArtifactAvailability = Literal["not_captured", "available", "redacted", "truncated", "purged"]

_MODEL_TAG_PATTERN = re.compile(
    r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?(?::[A-Za-z0-9._-]+)?$"
)

_SCHEMA_PROMPTS: dict[str, tuple[SchemaId, PromptId]] = {
    "ResumeExtraction": ("ResumeExtraction", "candidate.extract"),
    "ResumeSectionRecovery": ("ResumeSectionRecovery", "candidate.recover"),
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


def _model_base_name(tag: str) -> str:
    return tag.split(":", 1)[0].removeprefix("library/")


def _matches_requested_model(requested: ModelIdentifier, returned: str, digest: str | None) -> bool:
    if requested == "unavailable" or returned == "unavailable":
        return False
    if returned == requested:
        return True
    return digest is not None and _model_base_name(requested) == _model_base_name(returned)


ModelTag = Annotated[str, StringConstraints(min_length=1, max_length=128), AfterValidator(_validate_model_tag)]
ModelIdentifier = ModelTag | Literal["unavailable"]


def safe_model_identifier(configured: str) -> ModelIdentifier:
    """Validate Ollama model tags with strict regex constraints; mask invalid inputs."""
    return configured if _is_valid_model_tag(configured) else "unavailable"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class TraceContext(_StrictModel):
    run_id: RunIdentifier | None
    trace_id: UUID4
    span_id: UUID4
    parent_span_id: UUID4 | None
    span_kind: Literal["run", "stage", "inference"]
    workflow_name: WorkflowName
    node_name: NodeName | None

    @model_validator(mode="after")
    def _check_span_relationships(self) -> TraceContext:
        if self.parent_span_id == self.span_id:
            raise ValueError("a span cannot be its own parent")
        if self.span_kind == "run" and (self.parent_span_id is not None or self.run_id is None):
            raise ValueError("a run requires a run identifier and no parent")
        if self.span_kind == "inference" and self.parent_span_id is None:
            raise ValueError("an inference span requires a parent stage")
        if self.span_kind == "stage" and self.parent_span_id is None and self.run_id is not None:
            raise ValueError("a root stage must be outside an application run")
        return self


class CallRef(_StrictModel):
    call_id: UUID4
    logical_call_id: UUID4
    attempt: Positive


class RequestedOptions(_StrictModel):
    temperature: Annotated[float, Field(allow_inf_nan=False)] | None = None
    num_ctx: Positive | None = None
    num_predict: Positive | None = None
    timeout_ms: Positive | None = None
    seed: int | None = None

    @model_serializer(mode="wrap")
    def _omit_unknown(self, serialize: SerializerFunctionWrapHandler) -> dict[str, Any]:
        serialized = serialize(self)
        if not isinstance(serialized, Mapping):
            raise TypeError("expected mapping from serializer")
        return {key: value for key, value in serialized.items() if isinstance(key, str) and value is not None}


def _coerce_options(options: RequestedOptions | Mapping[str, Any] | None) -> RequestedOptions | None:
    if options is None or isinstance(options, RequestedOptions):
        return options
    return RequestedOptions(**options)


class Identity(_StrictModel):
    provider: Literal["ollama"] = "ollama"
    model_role: ModelRole
    requested_model: ModelIdentifier
    returned_model: ModelTag | None = None
    model_digest: Sha256Digest | None = None
    runtime_version: SafeMetadataText | None = None
    prompt_id: PromptId
    prompt_version: SafeMetadataText | None = None
    template_hash: SafeMetadataText | None = None
    rendered_hash: SafeMetadataText | None = None
    schema_id: SchemaId
    schema_version: SafeMetadataText | None = None
    requested_options: RequestedOptions
    effective_options: RequestedOptions | None = None

    @model_validator(mode="after")
    def _screen_model_metadata(self) -> Identity:
        if self.returned_model is not None and not _matches_requested_model(
            self.requested_model, self.returned_model, self.model_digest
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


class ArtifactRef(_StrictModel):
    kind: ArtifactKind
    capture_mode: CaptureMode = "metadata_only"
    availability: ArtifactAvailability = "not_captured"
    payload_ref: UUID4 | None = None
    redaction_version: SafeMetadataText | None = None


class TraceError(_StrictModel):
    code: ErrorCode


class _CancelledError(TraceError):
    code: Literal["cancelled"] = "cancelled"


class CommitRef(_StrictModel):
    aggregate_type: AggregateType
    aggregate_ref: UUID4
    revision: Positive | None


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


class _RunStageEvent(_Envelope):
    @model_validator(mode="after")
    def _check_scope(self) -> _RunStageEvent:
        event_type = getattr(self, "event_type", None)
        if not isinstance(event_type, str):
            raise ValueError("event_type must be a string")
        kind = event_type.split(".", 1)[0]  # concrete variants supply the discriminator
        if self.context.span_kind != kind:
            raise ValueError("event and scope kinds differ")
        return self


class RunStageStarted(_RunStageEvent):
    event_type: Literal["run.started", "stage.started"]


class RunStageCompleted(_RunStageEvent):
    event_type: Literal["run.completed", "stage.completed"]
    outcome: Outcome | None = None


class RunStageFailed(_RunStageEvent):
    event_type: Literal["run.failed", "stage.failed"]
    outcome: Outcome | None = None
    error: TraceError


class RunStageCancelled(_RunStageEvent):
    event_type: Literal["run.cancelled", "stage.cancelled"]
    outcome: Outcome | None = None
    error: _CancelledError


class _CallEvent(_Envelope, CallRef):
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


class CallCancelled(_CallEvent):
    event_type: Literal["call.cancelled"] = "call.cancelled"
    error: _CancelledError


class _Validation(_Envelope):
    status: Literal["accepted", "rejected"]
    error: TraceError | None = None

    @model_validator(mode="after")
    def _check_rejection(self) -> _Validation:
        if (self.status == "rejected") != (self.error is not None):
            raise ValueError("only rejected checks require an error")
        return self


class CallValidation(_CallEvent, _Validation):
    event_type: Literal["call.validation"] = "call.validation"
    source: Literal["adapter", "gateway"]
    check: Literal["parse", "schema"]

    @model_validator(mode="after")
    def _check_owner(self) -> CallValidation:
        if self.source == "gateway" and self.check != "schema":
            raise ValueError("the gateway only checks schema")
        return self


class StageArtifact(_RunStageEvent):
    event_type: Literal["stage.artifact"] = "stage.artifact"
    artifact: ArtifactRef
    call_ref: CallRef | None = None


class StageValidation(_RunStageEvent, _Validation):
    event_type: Literal["stage.validation"] = "stage.validation"
    source: Literal["stage"] = "stage"
    check: Literal["business"] = "business"
    call_ref: CallRef | None = None


class PersistenceOutcome(_Envelope):
    event_type: Literal["persistence.outcome"] = "persistence.outcome"
    status: PersistenceStatus
    commit: CommitRef | None = None

    @model_validator(mode="after")
    def _check_commit(self) -> PersistenceOutcome:
        if self.context.span_kind != "stage" or (self.status == "committed") != (self.commit is not None):
            raise ValueError("only committed stage outcomes require a commit reference")
        return self


TraceEvent = Annotated[
    RunStageStarted | RunStageCompleted | RunStageFailed | RunStageCancelled | CallStarted | CallCompleted
    | CallFailed | CallCancelled | CallValidation | StageArtifact | StageValidation | PersistenceOutcome,
    Field(discriminator="event_type"),
]
TRACE_EVENT_ADAPTER: TypeAdapter[TraceEvent] = TypeAdapter(TraceEvent)


class TraceSink(Protocol):
    """Bounded synchronous consumer of typed metadata within the app process."""

    def __call__(self, event: TraceEvent, /) -> None: ...


class TracePayloadSink(TraceSink, Protocol):
    """Extended synchronous trace consumer accepting optional artifact payloads."""

    def append(self, event: TraceEvent, payloads: Sequence[Any] = ()) -> None: ...


@dataclass(frozen=True, slots=True)
class TraceDiagnostics:
    """Privacy-safe aggregate counters for trace publication."""

    enabled: bool
    emitted: int
    sink_errors: int
    preparation_errors: int


@dataclass
class _Trace:
    trace_id: UUID4 = field(default_factory=uuid4)
    sequence: int = 0
    lock: Lock = field(default_factory=Lock)
    aggregate_refs: dict[tuple[AggregateType, str], UUID4] = field(default_factory=dict)

    def next_sequence(self) -> int:
        with self.lock:
            self.sequence += 1
            return self.sequence

    def aggregate_ref(self, kind: AggregateType, key: str | None) -> UUID4:
        if key is None:
            return uuid4()
        with self.lock:
            pair = (kind, key)
            if pair not in self.aggregate_refs:
                self.aggregate_refs[pair] = uuid4()
            return self.aggregate_refs[pair]


_current_scope: ContextVar[TraceScope | None] = ContextVar("llm_trace_scope", default=None)
_current_attempt: ContextVar[InferenceAttempt | None] = ContextVar("llm_trace_attempt", default=None)


def detached_trace_context() -> Context:
    """Copy task context without retaining a caller's trace in a background worker."""
    context = copy_context()
    context.run(_current_scope.set, None)
    context.run(_current_attempt.set, None)
    return context


@dataclass
class TraceScope:
    publisher: TracePublisher
    _trace: _Trace
    context: TraceContext
    _outcome: Outcome | None = None
    _error: ErrorCode | None = None

    def finish(self, outcome: Outcome | None = None, *, error: ErrorCode | None = None) -> None:
        """Set terminal metadata after a business outcome that the caller observed."""
        self._outcome = outcome
        self._error = error

    def artifact(
        self,
        kind: ArtifactKind,
        *,
        call_ref: CallRef | None = None,
        payloads: Sequence[Any] = (),
    ) -> None:
        self._emit("stage.artifact", payloads=payloads, artifact={"kind": kind}, call_ref=call_ref)

    def validation(self, accepted: bool, *, call_ref: CallRef | None = None) -> None:
        self._emit(
            "stage.validation", status="accepted" if accepted else "rejected",
            error=None if accepted else {"code": "business_validation"}, call_ref=call_ref,
        )

    def persistence(
        self, status: PersistenceStatus, *, aggregate_type: AggregateType | None = None,
        aggregate_key: str | None = None, aggregate_ref: UUID4 | None = None, revision: int | None = None,
    ) -> None:
        try:
            commit = None
            if status == "committed" and aggregate_type is not None:
                commit = {
                    "aggregate_type": aggregate_type,
                    "aggregate_ref": aggregate_ref or self._trace.aggregate_ref(aggregate_type, aggregate_key),
                    "revision": revision,
                }
            self._emit("persistence.outcome", status=status, commit=commit)
        except (Exception, asyncio.CancelledError):
            # Failure to prepare a reference cannot undo a confirmed repository outcome.
            self.publisher._record_error("preparation")

    def _emit(
        self,
        event_type: str,
        *,
        payloads: Sequence[Any] = (),
        **fields: object,
    ) -> None:
        self.publisher._emit(self._trace, self.context, event_type, payloads=payloads, **fields)


class TracePublisher:
    """One optional sink. Scope, sequence and delivery are independent of app state."""

    def __init__(self, sink: TraceSink | None = None) -> None:
        self._sink = sink
        self._diag_lock = Lock()
        self._emitted = 0
        self._sink_errors = 0
        self._preparation_errors = 0

    def diagnostics(self) -> TraceDiagnostics:
        """Return an atomic snapshot of trace publication counters."""
        with self._diag_lock:
            return TraceDiagnostics(
                enabled=self._sink is not None,
                emitted=self._emitted,
                sink_errors=self._sink_errors,
                preparation_errors=self._preparation_errors,
            )

    def _record_error(self, kind: Literal["preparation", "sink"]) -> None:
        if kind == "preparation" and self._sink is None:
            return
        with self._diag_lock:
            if kind == "preparation":
                self._preparation_errors += 1
            else:
                self._sink_errors += 1

    def capture_stage(self) -> TraceScope | None:
        scope = _current_scope.get()
        if scope is not None and scope.publisher is self:
            return scope
        return None

    @contextmanager
    def scope(
        self,
        workflow_name: WorkflowName,
        node_name: NodeName | None = None,
        *,
        kind: Literal["run", "stage"] = "stage",
        parent: TraceScope | None = None,
        run_id: str | None = None,
    ) -> Iterator[TraceScope | None]:
        resolved_parent = parent if (parent is not None or kind == "run") else self.capture_stage()
        active: TraceScope | None = None
        if self._sink is not None:
            try:
                trace = resolved_parent._trace if resolved_parent is not None else _Trace()
                context = TraceContext(
                    run_id=resolved_parent.context.run_id if resolved_parent is not None else run_id,
                    trace_id=trace.trace_id, span_id=uuid4(),
                    parent_span_id=resolved_parent.context.span_id if resolved_parent is not None else None,
                    span_kind=kind, workflow_name=workflow_name, node_name=node_name,
                )
                active = TraceScope(self, trace, context)
            except Exception:
                self._record_error("preparation")
        if active is None:
            yield None
            return
        token = _current_scope.set(active)
        active._emit(f"{kind}.started")
        try:
            yield active
        except (asyncio.CancelledError, LLMCancelled):
            active.finish(active._outcome, error="cancelled")
            raise
        except Exception as exc:
            active.finish(active._outcome, error=active._error or _stage_error_code(exc))
            raise
        finally:
            if active._error is None:
                active._emit(f"{kind}.completed", outcome=active._outcome)
            else:
                terminal = "cancelled" if active._error == "cancelled" else "failed"
                active._emit(f"{kind}.{terminal}", outcome=active._outcome, error={"code": active._error})
            _current_scope.reset(token)

    @contextmanager
    def attempt(
        self, scope: TraceScope | None, number: int = 1, *, logical_call_id: UUID4 | None = None
    ) -> Iterator[InferenceAttempt | None]:
        attempt = None
        if scope is not None:
            try:
                context = TraceContext(
                    run_id=scope.context.run_id, trace_id=scope.context.trace_id, span_id=uuid4(),
                    parent_span_id=scope.context.span_id, span_kind="inference",
                    workflow_name=scope.context.workflow_name, node_name=scope.context.node_name,
                )
                ref = CallRef(call_id=uuid4(), logical_call_id=logical_call_id or uuid4(), attempt=number)
                attempt = InferenceAttempt(scope, context, ref)
            except Exception:
                self._record_error("preparation")
        token = _current_attempt.set(attempt)
        try:
            yield attempt
        finally:
            _current_attempt.reset(token)

    def _emit(
        self,
        trace: _Trace,
        context: TraceContext,
        event_type: str,
        *,
        payloads: Sequence[Any] = (),
        **fields: object,
    ) -> None:
        if self._sink is None:
            return
        try:
            event = TRACE_EVENT_ADAPTER.validate_python({
                "event_type": event_type, "event_id": uuid4(), "sequence": trace.next_sequence(),
                "occurred_at_utc": datetime.now(UTC), "context": context, **fields,
            })
        except (Exception, asyncio.CancelledError):
            self._record_error("preparation")
            return
        try:
            append_fn = getattr(self._sink, "append", None) if payloads else None
            if callable(append_fn):
                append_fn(event, payloads)
            else:
                self._sink(event)
        except (Exception, asyncio.CancelledError):
            # A sink cannot turn valid inference or persistence into an application failure.
            self._record_error("sink")
            return
        with self._diag_lock:
            self._emitted += 1


def _stage_error_code(error: Exception) -> ErrorCode:
    if isinstance(error, LLMTimeout):
        return "timeout"
    if isinstance(error, LLMSchemaError):
        return "schema_validation"
    if isinstance(error, LLMContextOverflow):
        return "context_limit"
    if isinstance(error, LLMUnsupportedCapability):
        return "model_unavailable"
    return "unknown"


@dataclass
class InferenceAttempt:
    parent: TraceScope
    context: TraceContext
    ref: CallRef
    _identity: Identity | None = None
    _terminal: bool = False
    _pending_payloads: list[Any] = field(default_factory=list)

    def attach_payloads(self, payloads: Sequence[Any]) -> None:
        """Buffer optional trace payload items for the next terminal call event."""
        if not self._terminal and payloads:
            self._pending_payloads.extend(payloads)

    def _drain_payloads(self, payloads: Sequence[Any]) -> tuple[Any, ...]:
        merged = (*self._pending_payloads, *payloads)
        self._pending_payloads.clear()
        return merged

    def start(
        self,
        schema_name: str,
        role: ModelRole,
        model: str,
        *,
        model_digest: str | None = None,
        runtime_version: str | None = None,
        prompt_version: str | None = None,
        template_hash: str | None = None,
        rendered_hash: str | None = None,
        schema_version: str | None = None,
        effective_options: RequestedOptions | Mapping[str, Any] | None = None,
        payloads: Sequence[Any] = (),
        **options: int | float | None,
    ) -> None:
        try:
            schema_id, prompt_id = _SCHEMA_PROMPTS.get(schema_name, ("unregistered", "unregistered"))
            clean_options = {key: value for key, value in options.items() if value is not None}
            self._identity = Identity(
                model_role=role,
                requested_model=safe_model_identifier(model),
                model_digest=model_digest,
                runtime_version=runtime_version,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                template_hash=template_hash,
                rendered_hash=rendered_hash,
                schema_id=schema_id,
                schema_version=schema_version,
                requested_options=RequestedOptions.model_validate(clean_options),
                effective_options=_coerce_options(effective_options),
            )
            self._emit("call.started", payloads=payloads, identity=self._identity)
        except Exception:
            self.parent.publisher._record_error("preparation")

    def complete(
        self,
        model: object,
        metrics: Mapping[str, int | None],
        *,
        model_digest: str | None = None,
        runtime_version: str | None = None,
        effective_options: RequestedOptions | Mapping[str, Any] | None = None,
        verified_digest_match: bool = False,
        payloads: Sequence[Any] = (),
    ) -> None:
        if self._identity is not None and not self._terminal:
            self._terminal = True
            identity = self._identity
            updates: dict[str, Any] = {}
            if model_digest is not None:
                updates["model_digest"] = model_digest
            if runtime_version is not None:
                updates["runtime_version"] = runtime_version
            if effective_options is not None:
                updates["effective_options"] = _coerce_options(effective_options)
            effective_digest = model_digest if model_digest is not None else identity.model_digest
            if (
                type(model) is str
                and _is_valid_model_tag(model)
                and _matches_requested_model(
                    identity.requested_model,
                    model,
                    effective_digest if verified_digest_match else None,
                )
            ):
                updates["returned_model"] = model
            if updates:
                try:
                    identity = Identity.model_validate({**identity.model_dump(), **updates})
                except Exception:
                    self.parent.publisher._record_error("preparation")
            self._emit(
                "call.completed",
                payloads=self._drain_payloads(payloads),
                identity=identity,
                metrics=dict(metrics),
            )

    def fail(
        self,
        code: ErrorCode,
        *,
        elapsed_ns: int,
        payloads: Sequence[Any] = (),
    ) -> None:
        if self._identity is not None and not self._terminal:
            self._terminal = True
            merged_payloads = self._drain_payloads(payloads)
            if code == "cancelled":
                self._emit("call.cancelled", error={"code": code})
            else:
                self._emit(
                    "call.failed",
                    payloads=merged_payloads,
                    identity=self._identity,
                    error={"code": code},
                    metrics={"client_elapsed_ns": elapsed_ns},
                )

    def validation(
        self,
        source: Literal["adapter", "gateway"],
        check: Literal["parse", "schema"],
        *,
        error: ErrorCode | None = None,
        payloads: Sequence[Any] = (),
    ) -> None:
        if self._identity is not None:
            self._emit(
                "call.validation",
                payloads=payloads,
                source=source,
                check=check,
                status="accepted" if error is None else "rejected",
                error={"code": error} if error is not None else None,
            )

    def _emit(self, event_type: str, *, payloads: Sequence[Any] = (), **fields: object) -> None:
        self.parent.publisher._emit(
            self.parent._trace, self.context, event_type, payloads=payloads, **self.ref.model_dump(), **fields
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
