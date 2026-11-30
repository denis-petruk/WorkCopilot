"""Single-run web orchestrator: lifecycle, interrupt tokens, replayable events, artifacts."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from langgraph.types import Command

from application.ports import ResumeLibrary
from domain.tailoring import ApplicationPackage, ResumeQualityReport
from presentation.redaction import redact_secrets
from presentation.web_contracts import (
    CurrentJobView,
    InterruptView,
    MaintenanceResult,
    PreflightView,
    QualityView,
    QueueRowView,
    RunJobSummary,
    RunRequest,
    RunSnapshot,
    UsageView,
    interrupt_payload_to_view,
    parse_run_answer,
)

MAX_EVENTS = 2_000
MAX_EVENT_BYTES = 2 * 1024 * 1024
# Critical frames are pinned until acknowledged; their own size never evicts them.
MAX_CRITICAL_BYTES = 64 * 1024 * 1024
MAX_ARTIFACTS = 50
_CRITICAL_KINDS = frozenset({"interrupt", "error", "done", "quality"})


class _RunLogHandler(logging.Handler):
    def __init__(self, manager: RunManager, run: _Run, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__()
        self.manager, self.run, self.loop = manager, run, loop

    def emit(self, record: logging.LogRecord) -> None:
        message = redact_secrets(record.getMessage())[:1000]
        self.loop.call_soon_threadsafe(self.manager._emit, self.run, "log", {"message": message})


class RunConflict(RuntimeError):
    """A run is already active."""


class StaleInterrupt(RuntimeError):
    """The interrupt token is stale, replayed, or mismatched."""


@dataclass
class _Event:
    seq: int
    kind: str
    payload: dict[str, Any]


@dataclass
class _Pending:
    interrupt_id: str
    stage: str
    view: InterruptView


@dataclass
class _PackageSummary:
    audit_passed: bool | None = None
    page_count: int | None = None
    quality_score: int | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class _Run:
    run_id: str
    request: RunRequest
    status: str = "running"
    stage: str = ""
    queue_total: int = 0
    processed_count: int = 0
    retry_attempt: int = 0
    retry_exhausted: bool = False
    review_blocked: bool = False
    test_lane: bool = False
    current: CurrentJobView | None = None
    queue: list[QueueRowView] = field(default_factory=list)
    ranked_jobs: list[Any] = field(default_factory=list)
    seen_ranked: dict[str, Any] = field(default_factory=dict)
    package_summaries: dict[str, _PackageSummary] = field(default_factory=dict)
    job_summaries: list[RunJobSummary] = field(default_factory=list)
    error_message: str = ""
    quality: QualityView | None = None
    pending: _Pending | None = None
    lost_events: int = 0
    acknowledged: int = 0
    seq: int = 0
    events: list[_Event] = field(default_factory=list)
    artifacts: dict[str, tuple[Path, str]] = field(default_factory=dict)
    registered_paths: set[Path] = field(default_factory=set)
    bundle: dict[str, Any] | None = None
    final_usage: UsageView | None = None
    graph: Any = None
    task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    updated: asyncio.Event = field(default_factory=asyncio.Event)

    def initial_state(self, resume_path: Path, output_dir: Path) -> dict[str, Any]:
        return {
            "resume_path": str(resume_path),
            "query": self.request.query,
            "results_wanted": self.request.results_wanted,
            "quota": self.request.quota,
            "auto_fill": self.request.auto_fill,
            "new_user": self.request.new_user,
            "output_dir": str(output_dir),
        }


class RunManager:
    """Owns one active graph run per process and everything the browser may observe."""

    def __init__(
        self,
        *,
        graph_factory: Callable[[], Any],
        resume_library: ResumeLibrary,
        output_root: Path,
        llm: Any,
        test_lane: bool = False,
        clean_cache_fn: Callable[[], None] | None = None,
        reset_candidate_fn: Callable[[], None] | None = None,
        email_provisioner: Any = None,
    ) -> None:
        self._graph_factory = graph_factory
        self._resume_library = resume_library
        self._output_root = Path(output_root).resolve()
        self._llm = llm
        identity = sha256(str(self._output_root).encode()).hexdigest()[:16]
        self._marker_root = Path(tempfile.gettempdir()) / "job-agent-web-runs" / identity
        self._test_lane_flag = test_lane
        self._clean_cache_fn = clean_cache_fn
        self._reset_candidate_fn = reset_candidate_fn
        self._email_provisioner = email_provisioner
        self._run: _Run | None = None
        self._completed: dict[str, _Run] = {}
        self._capacity_changed = asyncio.Event()
        self._lost: dict[str, _Run] = {}

    @property
    def email_provisioner(self) -> Any:
        return self._email_provisioner

    # --- lifecycle -----------------------------------------------------

    async def start(self, request: RunRequest) -> RunSnapshot:
        if self._run is not None and self._run.status in {"running", "waiting"}:
            raise RunConflict("A run is already active")
        resume_path = self._resume_library.resolve(request.resume_id)
        if resume_path is None:
            raise KeyError(request.resume_id)
        if self._run is not None:
            self._run.final_usage = UsageView(**self._llm.usage_snapshot().__dict__)
            self._run.graph = None
            self._run.task = None
            disposable = [event for event in self._run.events if event.kind not in _CRITICAL_KINDS]
            self._run.lost_events += len(disposable)
            self._run.events[:] = [event for event in self._run.events if event.kind in _CRITICAL_KINDS]
            self._completed[self._run.run_id] = self._run
        self._llm.reset_usage()
        run_id = secrets.token_urlsafe(16)
        run = _Run(run_id=run_id, request=request, test_lane=self._test_lane())
        run.graph = self._graph_factory()
        self._run = run
        self._emit(run, "started", {"query": request.query, "quota": request.quota})
        output_dir = self._output_root / run_id
        self._marker_root.mkdir(parents=True, exist_ok=True)
        (self._marker_root / run_id).touch(exist_ok=False)
        resume_path_local = Path(resume_path)
        run.task = asyncio.create_task(self._drive(run, run.initial_state(resume_path_local, output_dir)))
        await asyncio.sleep(0)
        return self.snapshot(run_id)

    async def wait(self, run_id: str) -> None:
        """Await the run's current task; tests and shutdown use this."""
        run = self._require(run_id)
        if run.task is not None:
            with suppress(asyncio.CancelledError):
                await run.task

    def snapshot(self, run_id: str) -> RunSnapshot:
        run = self._completed.get(run_id) or self._lost.get(run_id)
        if run is None and (self._run is None or self._run.run_id != run_id):
            if re.fullmatch(r"[A-Za-z0-9_-]{22}", run_id) and (self._marker_root / run_id).is_file():
                self.mark_lost(run_id)
                run = self._lost[run_id]
        run = run or self._require(run_id)
        usage = self._llm.usage_snapshot()
        return RunSnapshot(
            run_id=run.run_id,
            status=run.status,  # type: ignore[arg-type]
            stage=run.stage,
            queue_total=run.queue_total,
            processed_count=run.processed_count,
            quota=run.request.quota,
            retry_attempt=min(3, run.retry_attempt),
            retry_exhausted=run.retry_exhausted,
            test_lane=run.test_lane,
            current=run.current,
            queue=run.queue,
            pending=run.pending.view if run.pending is not None else None,
            quality=run.quality,
            usage=run.final_usage or UsageView(**usage.__dict__),
            lost_events=run.lost_events,
            job_summaries=list(run.job_summaries),
            error_message=run.error_message[:300],
        )

    async def answer(self, run_id: str, interrupt_id: str, stage: str, value: Any) -> None:
        run = self._require(run_id)
        async with run.lock:
            pending = run.pending
            if pending is None or pending.interrupt_id != interrupt_id or pending.stage != stage:
                raise StaleInterrupt("Interrupt is stale or already consumed")
            parsed = parse_run_answer(stage, value)
            run.pending = None
            run.status = "running"
            run.stage = stage
            run.updated.set()
            graph = run.graph
        run.task = asyncio.create_task(self._resume(run, graph, parsed))
        await asyncio.sleep(0)

    async def cancel(self, run_id: str) -> None:
        run = self._require(run_id)
        if run.stage == "cancelled":
            return
        run.pending = None
        if run.task is not None:
            run.task.cancel()
            with suppress(asyncio.CancelledError):
                await run.task
        await self._close_browser(run)
        run.stage = "cancelled"
        # Cancellation must finish even when a disconnected client can never acknowledge:
        # the terminal frame is retained without waiting for capacity, at most one per run.
        await self._emit_critical(run, "done", {"status": "cancelled"}, wait_for_capacity=False)
        run.status = "cancelled"
        run.updated.set()

    async def shutdown(self) -> None:
        """Cancel any active run and await browser cleanup cleanly on server exit."""
        run = self._run
        if run is None:
            return
        if run.status in {"running", "waiting"}:
            await self.cancel(run.run_id)
        else:
            await self._close_browser(run)

    def _require_idle(self) -> None:
        if self._run is not None and self._run.status in {"running", "waiting"}:
            raise RunConflict("A run is already active")

    def clean_cache(self) -> MaintenanceResult:
        """Purge ephemeral extraction cache and legacy SQLite files while idle."""
        self._require_idle()
        if self._clean_cache_fn is not None:
            self._clean_cache_fn()
        return MaintenanceResult(cleaned=True, candidate_reset=False)

    def reset_candidate(self) -> MaintenanceResult:
        """Clear reusable candidate profile and purge ephemeral cache while idle."""
        self._require_idle()
        if self._reset_candidate_fn is not None:
            self._reset_candidate_fn()
        if self._clean_cache_fn is not None:
            self._clean_cache_fn()
        return MaintenanceResult(cleaned=True, candidate_reset=True)

    def resumes(self) -> list[Any]:
        """List résumé summaries for the Setup screen."""
        return list(self._resume_library.list_available())

    def preflight(self) -> dict[str, Any]:
        """Report local readiness without touching credentials or request data."""
        import importlib.util
        import os

        health = getattr(self._llm, "check_health", None)
        required_models = _required_models(self._llm)
        if callable(health):
            try:
                ok, detail = health(required_models)
            except TypeError:
                ok, detail = health()
        else:
            ok, detail = False, "LLM adapter unavailable"
        model_name = getattr(self._llm, "model_name", None)
        models_map: dict[str, str] = {}
        for env_key in ("MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM"):
            resolved = ""
            if callable(model_name):
                with suppress(ValueError, KeyError, TypeError):
                    val = model_name(env_key)
                    if isinstance(val, str):
                        resolved = val
            models_map[env_key] = resolved or os.getenv(env_key, "")
        view = PreflightView(
            ollama=bool(ok),
            ollama_detail=redact_secrets(str(detail))[:300],
            playwright=importlib.util.find_spec("playwright") is not None,
            models=models_map,
            num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "8192") or 8192),
            test_lane=self._test_lane(),
        )
        return view.model_dump(mode="json")

    def mark_lost(self, run_id: str) -> None:
        """Record a run that belonged to a previous process."""
        self._lost[run_id] = _Run(
            run_id=run_id,
            request=RunRequest(resume_id="0" * 16),
            status="lost",
            stage="lost",
        )

    # --- driving the graph ---------------------------------------------

    async def _drive(self, run: _Run, initial: dict[str, Any]) -> None:
        try:
            result = await self._invoke(run, initial)
            await self._consume(run, result)
        except asyncio.CancelledError:
            run.status = "cancelled"
            run.updated.set()
            raise
        except Exception as exc:
            await self._fail(run, exc)

    async def _resume(self, run: _Run, graph: Any, value: Any) -> None:
        try:
            result = await self._invoke(run, Command(resume=value))
            await self._consume(run, result)
        except asyncio.CancelledError:
            run.status = "cancelled"
            run.updated.set()
            raise
        except Exception as exc:
            await self._fail(run, exc)

    async def _invoke(self, run: _Run, payload: Any) -> dict[str, Any]:
        handler = _RunLogHandler(self, run, asyncio.get_running_loop())
        loggers = [logging.getLogger(name) for name in ("application", "infrastructure")]
        for logger in loggers:
            logger.addHandler(handler)
        try:
            return await self._stream(run, payload)
        finally:
            for logger in loggers:
                logger.removeHandler(handler)
            handler.close()

    async def _stream(self, run: _Run, payload: Any) -> dict[str, Any]:
        if not hasattr(run.graph, "astream"):
            return await run.graph.ainvoke(payload, self._config(run))
        state: dict[str, Any] = {}
        async for update in run.graph.astream(payload, self._config(run), stream_mode=["values", "custom"]):
            mode, update = update if isinstance(update, tuple) and len(update) == 2 else ("values", update)
            if not isinstance(update, dict):
                continue
            if mode == "custom":
                if "retry_attempt" in update:
                    run.retry_attempt = int(update["retry_attempt"])
            else:
                state.update(update)
                await self._sync(run, state)
            self._emit(run, "progress", {"run": self.snapshot(run.run_id).model_dump(mode="json")})
        return state

    async def _fail(self, run: _Run, exc: Exception) -> None:
        run.stage = "failed"
        message = redact_secrets(str(exc) or type(exc).__name__)[:300]
        run.error_message = message
        await self._close_browser(run)
        await self._emit_critical(run, "error", {"message": message})
        run.status = "failed"
        run.updated.set()

    async def _consume(self, run: _Run, result: Any) -> None:
        if not isinstance(result, dict):
            message = "Graph returned an invalid result"
            run.stage = "failed"
            run.error_message = message
            await self._close_browser(run)
            await self._emit_critical(run, "error", {"message": message})
            run.status = "failed"
            run.updated.set()
            return
        await self._sync(run, result)
        interrupts: Sequence[Any] = result.get("__interrupt__") or []
        if interrupts:
            payload = interrupts[0].value if hasattr(interrupts[0], "value") else interrupts[0]
            payload = dict(payload) if isinstance(payload, dict) else {}
            stage = str(payload.get("stage") or "")
            interrupt_id = secrets.token_urlsafe(18)
            view = interrupt_payload_to_view(
                {**payload, "interrupt_id": interrupt_id, "seq": run.seq + 1, "artifacts": run.bundle}
            )
            run.pending = _Pending(interrupt_id=interrupt_id, stage=stage, view=view)
            run.stage = stage
            await self._emit_critical(run, "interrupt", {"interrupt": view.model_dump(mode="json")})
            run.status = "waiting"
            run.updated.set()
            return
        run.stage = "done"
        await self._close_browser(run)
        await self._emit_critical(
            run,
            "done",
            {
                "counts": {"processed": run.processed_count, "queue": run.queue_total},
                "usage": self._llm.usage_snapshot().__dict__,
                "job_summaries": [summary.model_dump(mode="json") for summary in run.job_summaries],
            },
        )
        run.status = "done"
        run.updated.set()

    async def _sync(self, run: _Run, state: dict[str, Any]) -> None:
        run.processed_count = int(state.get("processed_count") or 0)
        run.retry_attempt = int(state.get("fill_attempt") or 0)
        run.retry_exhausted = bool(state.get("retry_exhausted"))
        run.review_blocked = bool(state.get("review_blocked"))
        jobs = list(state.get("job_results") or [])
        if jobs and not run.ranked_jobs:
            run.ranked_jobs = jobs
        applied = set(state.get("applied_urls") or [])
        skipped = set(state.get("skipped_urls") or [])
        run.queue_total = len(run.ranked_jobs)
        run.queue = [
            QueueRowView(
                rank=index,
                company=str(getattr(getattr(ranked, "job", None), "company", ""))[:200],
                title=str(getattr(getattr(ranked, "job", None), "title", ""))[:200],
                score=int(getattr(ranked, "fit_score", 1) or 1),
                decision=(
                    "applied"
                    if getattr(ranked, "canonical_url", "") in applied
                    else "skipped"
                    if getattr(ranked, "canonical_url", "") in skipped
                    else "queued"
                ),
            )
            for index, ranked in enumerate(run.ranked_jobs[:500], start=1)
        ]
        ranked = state.get("current_ranked")
        previous = run.current.job_url if run.current else None
        current_url = str(getattr(ranked, "canonical_url", "") or "") if ranked is not None else None
        if current_url != previous:
            run.current = None
            run.quality = None
            run.bundle = None
        if ranked is not None:
            job = getattr(ranked, "job", None)
            if job is not None:
                resolved_url = str(getattr(ranked, "canonical_url", "") or getattr(job, "job_url", "") or "")
                run.current = CurrentJobView(
                    company=getattr(job, "company", ""),
                    title=getattr(job, "title", ""),
                    job_url=resolved_url,
                )
                if resolved_url:
                    run.seen_ranked[resolved_url] = ranked
        package = state.get("current_package")
        if isinstance(package, ApplicationPackage):
            self._register_package(run, package)
            if run.current is not None and run.current.job_url:
                run.package_summaries[run.current.job_url] = _PackageSummary(
                    audit_passed=package.audit.passed,
                    page_count=package.audit.page_count,
                    quality_score=package.quality.quality_score if package.quality is not None else None,
                    warnings=[redact_secrets(str(w))[:200] for w in list(package.warnings)[:20]],
                )
            view = _quality_view(package.quality)
            if run.quality != view:
                run.quality = view
                await self._emit_critical(run, "quality", {"quality": view.model_dump(mode="json")})
        else:
            run.quality = None
            run.bundle = None
        run.job_summaries = _build_job_summaries(run, applied=applied, skipped=skipped)

    def _register_package(self, run: _Run, package: ApplicationPackage) -> None:
        refs: dict[str, dict[str, str]] = {}
        for kind, path in (("resume", package.resume_pdf), ("cover_letter", package.cover_letter_pdf)):
            if path is None:
                continue
            try:
                resolved = Path(path).resolve(strict=True)
            except OSError:
                continue
            if not resolved.is_file() or not resolved.is_relative_to(self._output_root) or resolved.is_symlink():
                continue
            if resolved in run.registered_paths:
                existing = next((aid for aid, (p, _) in run.artifacts.items() if p == resolved), None)
                if existing is not None:
                    refs[kind] = {"artifact_id": existing, "filename": resolved.name, "kind": kind}
                continue
            if len(run.artifacts) >= MAX_ARTIFACTS:
                continue
            artifact_id = secrets.token_urlsafe(16)
            run.artifacts[artifact_id] = (resolved, resolved.name)
            run.registered_paths.add(resolved)
            refs[kind] = {"artifact_id": artifact_id, "filename": resolved.name, "kind": kind}
        if "resume" in refs:
            run.bundle = refs

    async def _close_browser(self, run: _Run) -> None:
        browser = getattr(run.graph, "browser", None)
        if browser is not None and hasattr(browser, "close"):
            with suppress(Exception):
                await browser.close()

    @staticmethod
    def _config(run: _Run) -> dict[str, Any]:
        return {"configurable": {"thread_id": run.run_id}}

    def _require(self, run_id: str) -> _Run:
        if self._run is None or self._run.run_id != run_id:
            raise KeyError(run_id)
        return self._run

    def _event_run(self, run_id: str) -> _Run:
        return self._completed.get(run_id) or self._require(run_id)

    # --- events --------------------------------------------------------

    def _emit(self, run: _Run, kind: str, payload: dict[str, Any]) -> None:
        """Publish a noncritical frame, dropping noncritical frames when necessary."""
        if kind in _CRITICAL_KINDS:
            raise ValueError("Critical events require async backpressure")
        run.seq += 1
        event = _Event(seq=run.seq, kind=kind, payload=_redact_payload(payload))
        run.events.append(event)
        self._trim(run)
        run.updated.set()

    async def _emit_critical(
        self, run: _Run, kind: str, payload: dict[str, Any], *, wait_for_capacity: bool = True
    ) -> None:
        """Retain a critical frame; wait for acknowledgement only when the backlog is full.

        A frame's own size never rejects it: `MAX_EVENT_BYTES` bounds the disposable
        backlog, while the pinned critical backlog is bounded by `MAX_EVENTS` frames and
        `MAX_CRITICAL_BYTES`. One event larger than that budget is still admitted while
        nothing else is pinned, so a run always makes progress and no interrupt, quality
        or completion payload is ever dropped. Sequence numbers stay monotonic in
        publication order because the frame is appended and numbered in one step.

        `wait_for_capacity=False` retains the frame without waiting for capacity; only
        cancellation's single terminal frame uses it, because no acknowledgement can
        arrive once the client is gone. Nothing is evicted either way.
        """
        safe = _redact_payload(payload)
        while True:
            runs = [*self._completed.values()] + ([run] if run.run_id not in self._completed else [])
            pinned = [event for item in runs for event in item.events if event.kind in _CRITICAL_KINDS]
            if kind == "interrupt" and run.pending is not None and isinstance(safe.get("interrupt"), dict):
                safe["interrupt"]["seq"] = run.seq + 1
            candidate = _Event(seq=run.seq + 1, kind=kind, payload=safe)
            if wait_for_capacity and pinned and (
                len(pinned) >= MAX_EVENTS or _event_bytes([*pinned, candidate]) > MAX_CRITICAL_BYTES
            ):
                self._capacity_changed.clear()
                await self._capacity_changed.wait()
                continue
            run.seq += 1
            if kind == "interrupt" and run.pending is not None and isinstance(safe.get("interrupt"), dict):
                run.pending.view.seq = run.seq
                safe["interrupt"]["seq"] = run.seq
            run.events.append(_Event(seq=run.seq, kind=kind, payload=safe))
            self._trim(run)
            run.updated.set()
            return

    async def wait_for_update(
        self, run_id: str, timeout: float = 15.0, *, after_seq: int | None = None
    ) -> bool:
        """Await a per-run wakeup event set on emissions, status transitions, or cancel."""
        run = self._lost.get(run_id) or self._event_run(run_id)
        if after_seq is not None and run.seq > after_seq:
            return True
        if run.updated.is_set():
            run.updated.clear()
            return True
        try:
            await asyncio.wait_for(run.updated.wait(), timeout=timeout)
        except TimeoutError:
            return False
        run.updated.clear()
        return True

    def acknowledge(self, run_id: str, seq: int) -> None:
        """Release frames through a processed cursor; repeat acknowledgements are harmless."""
        run = self._event_run(run_id)
        if seq < 0 or seq > run.seq:
            raise ValueError("Invalid event acknowledgement")
        if seq <= run.acknowledged:
            return
        run.acknowledged = seq
        run.events[:] = [event for event in run.events if event.seq > seq]
        self._capacity_changed.set()

    def _trim(self, run: _Run) -> None:
        """Evict disposable frames only; acknowledged-critical retention is the deliverer's job."""
        while len(run.events) > MAX_EVENTS or _event_bytes(run.events) > MAX_EVENT_BYTES:
            victim = next((index for index, event in enumerate(run.events) if event.kind == "log"), None)
            if victim is None:
                victim = next(
                    (index for index, event in enumerate(run.events) if event.kind not in _CRITICAL_KINDS), None
                )
            if victim is None:
                break
            run.events.pop(victim)
            run.lost_events += 1

    def events(self, run_id: str, last_event_id: int | None = None) -> Iterator[tuple[int, dict[str, Any]]]:
        run = self._lost.get(run_id) or self._event_run(run_id)
        cursor = last_event_id or 0
        frames: list[tuple[int, dict[str, Any]]] = []
        if cursor > run.seq:
            return iter([(run.seq, {"kind": "snapshot", "seq": run.seq,
                                    "run": self.snapshot(run_id).model_dump(mode="json")})])
        for event in run.events:
            if event.seq <= cursor:
                continue
            if event.seq > cursor + 1:
                gap_seq = event.seq - 1
                frames.append((gap_seq, {"kind": "snapshot", "seq": gap_seq,
                                         "run": self.snapshot(run_id).model_dump(mode="json")}))
            frames.append((event.seq, {"kind": "progress" if event.kind == "log" else event.kind,
                                       "seq": event.seq, **event.payload}))
            cursor = event.seq
        if cursor < run.seq:
            frames.append((run.seq, {"kind": "snapshot", "seq": run.seq,
                                     "run": self.snapshot(run_id).model_dump(mode="json")}))
        return iter(frames)

    # --- artifacts -----------------------------------------------------

    def artifact(self, artifact_id: str) -> tuple[Path, str]:
        if self._run is None:
            raise KeyError(artifact_id)
        entry = self._run.artifacts.get(artifact_id)
        if entry is None:
            raise KeyError(artifact_id)
        path, filename = entry
        if not path.is_relative_to(self._output_root) or path.is_symlink():
            raise KeyError(artifact_id)
        return path, filename

    def _test_lane(self) -> bool:
        return self._test_lane_flag


def _required_models(llm: Any) -> tuple[str, ...]:
    model_name = getattr(llm, "model_name", None)
    if not callable(model_name):
        return ()
    models: list[str] = []
    for env_key in ("MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM"):
        try:
            name = model_name(env_key)
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(name, str) and name and name not in models:
            models.append(name)
    return tuple(models)


def _build_job_summaries(run: _Run, *, applied: set[str], skipped: set[str]) -> list[RunJobSummary]:
    summaries: list[RunJobSummary] = []
    added_urls: set[str] = set()
    candidates: list[Any] = list(run.ranked_jobs[:500])
    known_urls = {
        str(getattr(item, "canonical_url", "") or getattr(getattr(item, "job", None), "job_url", "") or "")
        for item in candidates
    }
    for url, seen in run.seen_ranked.items():
        if url and url not in known_urls:
            candidates.append(seen)
            known_urls.add(url)
    for item in candidates:
        job_obj = getattr(item, "job", None)
        url = str(getattr(item, "canonical_url", "") or getattr(job_obj, "job_url", "") or "")
        if not url or url in added_urls:
            continue
        pkg_summary = run.package_summaries.get(url)
        decision: str
        if url in applied:
            decision = "applied"
        elif url in skipped:
            decision = "skipped"
        elif pkg_summary is not None:
            decision = "queued"
        else:
            continue
        added_urls.add(url)
        raw_score = getattr(item, "fit_score", 0)
        fit_score = max(0, min(100, int(raw_score or 0)))
        summaries.append(
            RunJobSummary(
                company=str(getattr(job_obj, "company", ""))[:200],
                title=str(getattr(job_obj, "title", ""))[:200],
                fit_score=fit_score,
                decision=decision,  # type: ignore[arg-type]
                audit_passed=pkg_summary.audit_passed if pkg_summary is not None else None,
                page_count=pkg_summary.page_count if pkg_summary is not None else None,
                quality_score=pkg_summary.quality_score if pkg_summary is not None else None,
                warnings=list(pkg_summary.warnings) if pkg_summary is not None else [],
            )
        )
    return summaries


def _quality_view(report: ResumeQualityReport) -> QualityView:
    return QualityView(
        score=report.quality_score,
        hard_floors_passed=report.hard_floors_passed,
        metrics=[
            {
                "key": metric.key,
                "value": metric.value,
                "floor": metric.floor,
                "passed": metric.passed,
                "hard": metric.hard,
            }
            for metric in report.metrics
        ],
        repair_hints=list(report.repair_hints),
    )


def _event_bytes(events: list[_Event]) -> int:
    return sum(
        len(json.dumps({"kind": event.kind, "seq": event.seq, **event.payload}, ensure_ascii=False).encode("utf-8"))
        for event in events
    )


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


def _redact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: _redact_value(value) for key, value in payload.items()}
