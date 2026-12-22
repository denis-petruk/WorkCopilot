"""Temporary app data, the recording transport and the role router around the app's real NVIDIA adapter."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, SecretStr

from job_automation.candidate.domain.intake import IntakeReviewState
from job_automation.candidate.domain.models import Candidate
from job_automation.entrypoints.config import AppSettings, load_env_files
from job_automation.infrastructure.llm.http_chat import NvidiaLLMAdapter
from job_automation.infrastructure.storage.candidate_repo import SQLiteCandidateRepository
from job_automation.infrastructure.storage.skill_repo import SQLiteSkillRepository
from job_automation.infrastructure.storage.sqlite import SQLiteDatabase
from job_automation.shared.llm import (
    LLMPort,
    LLMRequest,
    LLMResult,
    LLMToolPort,
    LLMToolRequest,
    LLMToolResponse,
    ModelRole,
)
from job_automation.skills.application.service import SkillCatalogService

DATA = Path(__file__).parent / "data"
MAX_429_RETRIES = 4
MAX_429_WAIT_S = 60.0
Responder = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class Call:
    body: str
    status: int | None
    seconds: float
    prompt_tokens: int = 0
    completion_tokens: int = 0


class Recorder(httpx.AsyncBaseTransport, httpx.BaseTransport):
    """Records every outgoing request. Offline it answers from ``responder`` and nothing leaves the process;
    live it forwards, waits out HTTP 429 a bounded number of times and records each attempt."""

    def __init__(self, responder: Responder | None = None) -> None:
        self.responder = responder
        self.calls: list[Call] = []

    def _offline(self, request: httpx.Request) -> httpx.Response:
        assert self.responder is not None
        body = request.content.decode()
        self.calls.append(Call(body, 200, 0.0))
        return httpx.Response(200, json=self.responder(json.loads(body)), request=request)

    def _record(self, request: httpx.Request, response: httpx.Response | None, started: float) -> None:
        call = Call(request.content.decode(), None, time.perf_counter() - started)
        if response is not None:
            call.status = response.status_code
            try:
                usage = response.json().get("usage") or {}
                call.prompt_tokens = int(usage.get("prompt_tokens") or 0)
                call.completion_tokens = int(usage.get("completion_tokens") or 0)
            except (ValueError, TypeError, AttributeError):
                pass
        self.calls.append(call)

    @staticmethod
    def _wait(response: httpx.Response, attempt: int) -> float:
        try:
            asked = float(response.headers.get("retry-after", ""))
        except ValueError:
            asked = 5.0 * 2**attempt
        return min(max(asked, 1.0), MAX_429_WAIT_S)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.responder is not None:
            return self._offline(request)
        for attempt in range(MAX_429_RETRIES + 1):
            started = time.perf_counter()
            response = None
            try:  # a client, not a bare transport, so proxy and CA environment settings apply
                async with httpx.AsyncClient(timeout=None) as client:
                    response = await client.send(request)
            finally:
                self._record(request, response, started)
            if response.status_code != 429 or attempt == MAX_429_RETRIES:
                break
            await asyncio.sleep(self._wait(response, attempt))
        assert response is not None
        return response

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.responder is not None:
            return self._offline(request)
        for attempt in range(MAX_429_RETRIES + 1):
            started = time.perf_counter()
            response = None
            try:
                with httpx.Client(timeout=None) as client:
                    response = client.send(request)
            finally:
                self._record(request, response, started)
            if response.status_code != 429 or attempt == MAX_429_RETRIES:
                break
            time.sleep(self._wait(response, attempt))
        assert response is not None
        return response

    def usage(self, start: int = 0) -> dict[str, float]:
        calls = self.calls[start:]
        return {
            "http_requests": len(calls),
            "failed_requests": sum(c.status is None or c.status >= 400 for c in calls),
            "prompt_tokens": sum(c.prompt_tokens for c in calls),
            "completion_tokens": sum(c.completion_tokens for c in calls),
            "latency_s": round(sum(c.seconds for c in calls), 1),
        }


class Router(LLMPort, LLMToolPort):
    """One port for every role, each served by the app's own ``NvidiaLLMAdapter`` over the recorder."""

    def __init__(self, settings: AppSettings, recorder: Recorder) -> None:
        roles: tuple[ModelRole, ...] = ("MODEL_EXTRACT", "MODEL_WRITER", "MODEL_FORM")
        self.adapters = {
            r: NvidiaLLMAdapter(settings, r, async_transport=recorder, sync_transport=recorder) for r in roles
        }

    async def invoke(self, request: LLMRequest, schema: type[BaseModel]) -> LLMResult:
        return await self.adapters[request.model_role].invoke(request, schema)

    def invoke_tools(self, request: LLMToolRequest) -> LLMToolResponse:
        return self.adapters[request.model_role].invoke_tools(request)


def candidates() -> dict[str, dict[str, Any]]:
    loaded: dict[str, dict[str, Any]] = json.loads((DATA / "candidates.json").read_text(encoding="utf-8"))
    return loaded


@dataclass
class World:
    """A throwaway app data root: seeded skill catalog, optional synthetic candidate."""

    settings: AppSettings
    database: SQLiteDatabase
    recorder: Recorder
    router: Router
    skill_names: tuple[str, ...] = ()
    confirmed: Candidate | None = None  # handed to the services that require a confirmed profile


def settings_for(root: Path, *, live: bool) -> AppSettings:
    values: dict[str, Any] = {"app_data_root": root, "llm_provider": "nvidia", "trace_enabled": False}
    if live:
        load_env_files()
    else:  # never a real key or endpoint offline, whatever the shell exports
        values |= {
            "nvidia_api_key": SecretStr("offline-eval"), "nvidia_base_url": "https://offline.invalid/v1",
            "nvidia_model": "offline-scripted", "nvidia_writer_model": "",
        }  # fmt: skip
    return AppSettings(**values)


@contextmanager
def world(*, live: bool, recorder: Recorder, candidate: str | None = None) -> Iterator[World]:
    with tempfile.TemporaryDirectory(prefix="evals-") as folder:
        settings = settings_for(Path(folder) / "data", live=live)
        database = SQLiteDatabase(settings.app_data_root / "application.db")
        database.apply_migrations()
        catalog = SkillCatalogService(SQLiteSkillRepository(database)).ensure_seeded()
        names = tuple(n for s in catalog.skills for n in (s.canonical_name, *s.aliases))
        confirmed: Candidate | None = None
        if candidate is not None:
            # Stored as a draft: the repository only lets an imported résumé become "ready", and no stage here needs it.
            found = Candidate.model_validate(candidates()[candidate] | {"intake_status": "draft", "confirmed_at": None})
            SQLiteCandidateRepository(database).upsert_upfront_candidate(
                found, IntakeReviewState(base_revision=found.revision), expected_revision=None
            )
            confirmed = Candidate.model_validate(candidates()[candidate])
        yield World(settings, database, recorder, Router(settings, recorder), names, confirmed)


def now() -> datetime:
    return datetime.now(UTC)


def reply(content: object = "", tool_calls: Sequence[tuple[str, Mapping[str, object]]] = ()) -> dict[str, Any]:
    """A chat-completions envelope for the offline responder."""
    message: dict[str, Any] = {
        "role": "assistant", "content": content if isinstance(content, str) else json.dumps(content)
    }  # fmt: skip
    if tool_calls:
        message["tool_calls"] = [
            {"id": f"c{n}-{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            for n, (name, args) in enumerate(tool_calls, 1)
        ]
    return {
        "choices": [{"message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 100},
    }
