"""Metadata-only model traces (never content) with best-effort publication, and the bounded dispatch ledger."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import UUID4, BaseModel, ConfigDict, Field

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
EventType = Literal[
    "stage.started", "stage.completed", "stage.failed", "stage.cancelled",
    "call.started", "call.completed", "call.failed", "call.cancelled",
]

# A traced row names a schema and prompt from this table only, never the caller's text.
_SCHEMA_PROMPTS: dict[str, tuple[str, str]] = {
    "ResumeExtraction": ("ResumeExtraction", "candidate.extract"),
    "ResumeSectionRecovery": ("ResumeSectionRecovery", "candidate.recover"),
    "SkillRelationProposal": ("SkillRelationProposal", "skills.propose_relations"),
    "JobRequirements": ("JobRequirements", "jobs.extract_requirements"),
    "JobModel": ("JobModel", "jobs.extract_requirements"),
}
_MODEL_TAG = re.compile(r"[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?(?::[A-Za-z0-9._-]+)?")

Nonnegative = Annotated[int, Field(ge=0)]


def safe_model_identifier(configured: str) -> str:
    """The configured model tag, or ``unavailable`` when it could carry anything else."""
    valid = len(configured) <= 128 and ".." not in configured and _MODEL_TAG.fullmatch(configured) is not None
    valid = valid and not {".", ".."} & set(configured.split(":", 1)[0].split("/"))
    return configured if valid else "unavailable"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class TraceError(_StrictModel):
    code: ErrorCode


class InferenceMetrics(_StrictModel):
    """The counts a trace keeps; anything else a caller passes is dropped."""

    model_config = ConfigDict(extra="ignore")

    prompt_eval_count: Nonnegative | None = None
    eval_count: Nonnegative | None = None
    client_elapsed_ns: Nonnegative | None = None


class TraceEvent(_StrictModel):
    event_type: EventType
    occurred_at_utc: datetime
    trace_id: UUID4
    workflow_name: WorkflowName
    node_name: NodeName | None
    role: ModelRole | None = None
    model: str | None = None
    prompt_id: str | None = None
    prompt_version: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    schema_id: str | None = None
    error: TraceError | None = None
    metrics: InferenceMetrics | None = None
    validation_loc: tuple[str, ...] | None = None
    validation_type: tuple[str, ...] | None = None


@dataclass(frozen=True)
class _Stage:
    publisher: TracePublisher
    trace_id: UUID4
    workflow_name: WorkflowName
    node_name: NodeName | None

    def emit(self, event_type: EventType, **fields: object) -> None:
        sink = self.publisher.sink
        # A sink cannot turn valid inference or persistence into an application failure.
        with contextlib.suppress(Exception, asyncio.CancelledError):
            if sink is not None:
                sink(TraceEvent.model_validate({
                    "event_type": event_type, "occurred_at_utc": datetime.now(UTC), "trace_id": self.trace_id,
                    "workflow_name": self.workflow_name, "node_name": self.node_name, **fields,
                }))  # fmt: skip


_current_stage: ContextVar[_Stage | None] = ContextVar("llm_trace_stage", default=None)


_STAGE_ERRORS: tuple[tuple[type[Exception], ErrorCode], ...] = (
    (LLMTimeout, "timeout"),
    (LLMSchemaError, "schema_validation"),
    (LLMContextOverflow, "context_limit"),
    (LLMUnsupportedCapability, "model_unavailable"),
)


class TracePublisher:
    """One optional sink; delivery is independent of app state."""

    def __init__(self, sink: Callable[[TraceEvent], None] | None = None) -> None:
        self.sink = sink

    def current_stage(self) -> _Stage | None:
        stage = _current_stage.get()
        return stage if stage is not None and stage.publisher is self else None

    @contextmanager
    def scope(self, workflow_name: WorkflowName, node_name: NodeName | None = None) -> Iterator[None]:
        """Trace a stage; a nested one shares the outer trace id."""
        if self.sink is None:
            yield
            return
        outer = self.current_stage()
        stage = _Stage(self, outer.trace_id if outer else uuid4(), workflow_name, node_name)
        token = _current_stage.set(stage)
        stage.emit("stage.started")
        error: ErrorCode | None = None
        try:
            yield
        except (asyncio.CancelledError, LLMCancelled):
            error = "cancelled"
            raise
        except Exception as exc:
            error = next((code for kind, code in _STAGE_ERRORS if isinstance(exc, kind)), "unknown")
            raise
        finally:
            if error is None:
                stage.emit("stage.completed")
            else:
                stage.emit("stage.cancelled" if error == "cancelled" else "stage.failed", error={"code": error})
            _current_stage.reset(token)


class InferenceAttempt:
    """One model call inside a stage: started once, then completed or failed once."""

    def __init__(self, stage: _Stage) -> None:
        self._stage = stage
        self._identity: dict[str, object] = {}
        self._done = False

    def start(
        self, schema_name: str, role: ModelRole, model: str, *, prompt_version: str | None = None, **_: object
    ) -> None:
        schema_id, prompt_id = _SCHEMA_PROMPTS.get(schema_name, ("unregistered", "unregistered"))
        self._identity = {
            "role": role, "model": safe_model_identifier(model), "prompt_id": prompt_id,
            "prompt_version": prompt_version, "schema_id": schema_id,
        }  # fmt: skip
        self._stage.emit("call.started", **self._identity)

    def _finish(self) -> bool:
        first, self._done = bool(self._identity) and not self._done, True
        return first

    def complete(self, _returned_model: object, metrics: Mapping[str, int | None]) -> None:
        # The server's own model name is never stored: the row names the configured model.
        if self._finish():
            self._stage.emit("call.completed", **self._identity, metrics=dict(metrics))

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
        if not self._finish():
            return
        if code == "cancelled":
            self._stage.emit("call.cancelled", error={"code": code})
            return
        metrics = {"client_elapsed_ns": elapsed_ns, "prompt_eval_count": prompt_eval_count, "eval_count": eval_count}
        self._stage.emit(
            "call.failed",
            **self._identity,
            error={"code": code},
            metrics=metrics,
            validation_loc=validation_loc or None,
            validation_type=validation_type or None,
        )


@contextmanager
def observe_inference(publisher: TracePublisher | None) -> Iterator[InferenceAttempt | None]:
    """Attribute a model call to the current stage, or to a stage of its own for direct adapter use."""
    if publisher is None or publisher.sink is None:
        yield None
        return
    stage = publisher.current_stage()
    with publisher.scope("inference", "invoke") if stage is None else contextlib.nullcontext():
        current = publisher.current_stage()
        assert current is not None
        yield InferenceAttempt(current)
